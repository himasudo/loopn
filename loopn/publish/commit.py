"""Source-bound publishing protocol with durable dispatch and read-back.

This increment drives fixture transports. Native publication is refused until
the execution/verification/publisher boundaries have been enrolled and reviewed.
"""
import json
import unicodedata

from loopn.publish.ci import CINotReady
from loopn.engineering.codex import Redactor
from loopn.engineering.contracts import BoundaryError, require_native_execution
from loopn.publish.github import RemoteError
from loopn.engineering.profile import CommitAuthor
from loopn.engineering.workspace import gate_change


class OutcomeUnknown(BoundaryError):
    pass


MAX_TITLE = 200


def generic_title(task_id):
    return "Engineering task " + task_id[:12]


def derive_title(redacted_summary, task_id):
    """Deterministic bounded PR title from the first usable line of an already redacted summary."""
    for line in redacted_summary.splitlines():
        kept = "".join(" " if ch.isspace() else ch for ch in line
                       if ch.isspace() or unicodedata.category(ch) not in ("Cc", "Cf", "Cs"))
        # Dropping format characters can reassemble a credential, so redact the normalized line again before truncating.
        title = Redactor().text(" ".join(kept.split()))[:MAX_TITLE].rstrip()
        if title:
            return title
    return generic_title(task_id)


class Publisher:
    def __init__(self, journal, profile, client):
        if client.profile.identity != profile.identity:
            raise BoundaryError("publisher client/profile mismatch")
        self.journal, self.profile, self.client = journal, profile, client

    def _marker(self, envelope):
        return "<!-- loopn:repository=" + str(envelope.repository_id) + ":task=" + envelope.task_id + " -->"

    def _commit_matches(self, sha, request):
        value = self.client.commit(sha)
        return (value["tree"]["sha"] == request["tree"]
                and isinstance(value.get("parents"), list) and len(value["parents"]) == 1
                and isinstance(value["parents"][0], dict)
                and value["parents"][0].get("sha") == request["parent"])

    def _observe(self, envelope, operation):
        request = json.loads(operation["request"])
        kind = operation["kind"]
        if kind == "CREATE_COMMIT":
            # A commit with a lost response is not reachable yet. Do not create
            # another timestamped commit or pretend a search can find it.
            value = operation["external_ref"]
            return value if value is not None and self._commit_matches(value, request) else None
        if kind in ("CREATE_REF", "UPDATE_REF"):
            observed = self.client.ref(request["branch"])
            if observed == request["sha"]:
                return observed
            if observed not in (None, request.get("expected_head")):
                raise BoundaryError("remote task branch conflicts with the publication intent")
            return None
        if kind == "CREATE_PR":
            rows = self.client.pull_requests(request["branch"])
            if not rows:
                return None
            number = rows[0].get("number")
            value = self.client.pr(number, request["branch"], expected_head=request["sha"])
            if not isinstance(value.get("body"), str) or self._marker(envelope) not in value["body"]:
                raise BoundaryError("matching branch PR lacks the recorded task marker")
            return str(number)
        raise BoundaryError("unsupported reconciliation kind")

    def _effect(self, envelope, kind, request, send):
        operation_id = self.journal.intent(envelope, self.profile, kind, request)
        operation = self.journal.operation(operation_id)
        if operation["state"] == "CONFIRMED":
            observed = self._observe(envelope, operation)
            if observed != operation["external_ref"]:
                raise OutcomeUnknown("confirmed publication is no longer current")
            return observed
        if operation["state"] == "UNKNOWN" or operation["dispatch_generation"] is not None:
            observed = self._observe(envelope, operation)
            if observed is None:
                raise OutcomeUnknown("prior write remains unknown; no repeated dispatch")
            self.journal.confirm(operation_id, observed)
            return observed
        self.journal.begin_dispatch(operation_id)
        try:
            sent = send()
            operation = {**operation, "external_ref": sent}
            observed = self._observe(envelope, operation)
            if observed is None or observed != sent:
                raise OutcomeUnknown("write was not confirmed by exact-resource read-back")
            self.journal.confirm(operation_id, observed)
            return observed
        except BaseException:
            # KeyboardInterrupt and other process-level interruptions after
            # durable dispatch are also ambiguous; do not classify as not sent.
            self.journal.unknown(operation_id)
            raise

    def publish(self, candidate, verification, *, public_summary):
        envelope = candidate.envelope
        if (candidate.simulated is not True or verification.simulated is not True
                or self.client.simulated is not True):
            require_native_execution()
        if candidate.frozen.policy != self.profile.source or candidate.baseline.policy != self.profile.source:
            raise BoundaryError("candidate source policy differs from the authorized repository policy")
        if envelope.kind != "code" or candidate.policy.identity != self.profile.task_paths(envelope.allowed_paths).identity:
            raise BoundaryError("only an authorized code task/path profile can publish")
        if not isinstance(self.profile.author, CommitAuthor):
            raise BoundaryError("publishing needs a reviewed configured commit author")
        verification.require(candidate, self.profile.verification)
        if self.profile.worker_binding_digest is not None or candidate.simulated is not True:
            from loopn.engineering.verifier import require_worker_verification
            require_worker_verification(self.journal, candidate, self.profile, verification)
        legacy = self.profile.verification_policy_digest is None and getattr(candidate, "rules", None) is None
        gated = (gate_change(candidate.baseline, candidate.frozen, candidate.policy) if legacy
                 else self.profile.gate(candidate))
        if gated != candidate.changed_paths:
            raise BoundaryError("candidate change manifest mismatch")
        if not isinstance(public_summary, str) or not public_summary.strip() or len(public_summary) > 2000:
            raise BoundaryError("bounded explicitly public summary required")
        summary = Redactor().text(public_summary)
        # Control/format characters may be stripped downstream and reassemble a credential: redact that view too.
        bare = "".join(ch for ch in summary if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf"))
        if Redactor().text(bare) != bare:
            summary = Redactor().text(bare)
        branch = self.journal.bind_publication(envelope, self.profile)
        try:
            self.client.repository()
            if self.client.ref(self.profile.base_ref) != envelope.base_sha:
                raise BoundaryError("base advanced; preserve lineage and obtain fresh compatibility evidence")
            if self.client.commit(envelope.base_sha)["tree"]["sha"] != candidate.baseline.tree_sha:
                raise BoundaryError("candidate baseline is not the recorded base commit tree")
            initial = self.client.ref(branch)
            plan = self.journal.plan(envelope, self.profile, candidate, summary, observed_head=initial)
            parent = plan["parent_sha"]
            commit_request = {"tree": candidate.frozen.tree_sha, "parent": parent,
                              "candidate": candidate.identity, "summary": summary}
            commit = self._effect(envelope, "CREATE_COMMIT", commit_request,
                                  lambda: self.client.create_commit(candidate, parent, summary,
                                      authorize=lambda: self.journal.require_authority(envelope, self.profile)))
            # Reuse the journaled parent even after this exact ref was already
            # advanced. A replay must not create a fresh commit on top of itself.
            creating = parent == envelope.base_sha
            kind = "CREATE_REF" if creating else "UPDATE_REF"
            ref_request = {"branch": branch, "sha": commit, "expected_head": None if creating else parent}
            def send_ref():
                if self.client.ref(branch) != ref_request["expected_head"]:
                    raise BoundaryError("task branch moved before dispatch")
                self.journal.require_authority(envelope, self.profile)
                if creating:
                    self.client.write("POST", "/git/refs", {"ref": "refs/heads/" + branch, "sha": commit})
                else:
                    self.client.write("PATCH", "/git/refs/heads/" + branch, {"sha": commit, "force": False})
                return commit
            self._effect(envelope, kind, ref_request, send_ref)
            self.journal.remember(envelope, head_sha=commit)
            acceptance_tree = getattr(verification, "verification_tree", None)
            validation = ("Validation: recorded simulation only; no native tests or agent execution.\n"
                          if verification.simulated else
                          "Validation: independent offline worker commands completed for candidate code with immutable baseline checks.\n"
                          if acceptance_tree is not None else
                          "Validation: independent offline worker commands completed for this exact frozen tree.\n")
            acceptance = "\nAcceptance source: `" + acceptance_tree + "`." if acceptance_tree is not None else ""
            body = (summary + "\n\n" + validation
                    + "Frozen tree: `" + candidate.frozen.tree_sha + "`.\nVerification receipt: `" + verification.identity
                    + "`." + acceptance + "\n\nHuman review and merge remain separate.\n\n" + self._marker(envelope))
            request = {"branch": branch, "sha": commit, "base": self.profile.base_ref,
                       "body": body, "title": derive_title(summary, envelope.task_id)}
            # A journaled CREATE_PR keeps its recorded title (legacy generic or
            # derived) so the request identity and idempotency key never change.
            for recorded in self.journal.pending(envelope):
                if recorded["kind"] == "CREATE_PR":
                    old = json.loads(recorded["request"])
                    if isinstance(old, dict) and {k: v for k, v in old.items() if k != "title"} == {
                            k: v for k, v in request.items() if k != "title"} and isinstance(old.get("title"), str):
                        request["title"] = old["title"]
            def send_pr():
                rows = self.client.pull_requests(branch)
                if rows:
                    existing = self.client.pr(rows[0].get("number"), branch, expected_head=commit)
                    if not isinstance(existing.get("body"), str) or self._marker(envelope) not in existing["body"]:
                        raise BoundaryError("untracked PR requires a decision")
                    return str(existing["number"])
                self.journal.require_authority(envelope, self.profile)
                result = self.client.write("POST", "/pulls", {"head": branch, "base": self.profile.base_ref,
                    "title": request["title"], "body": body, "draft": False})
                if not isinstance(result, dict) or type(result.get("number")) is not int or result["number"] <= 0:
                    raise BoundaryError("invalid PR creation result")
                return str(result["number"])
            number = int(self._effect(envelope, "CREATE_PR", request, send_pr))
            self.journal.remember(envelope, head_sha=commit, pr_number=number)
            observed = self.client.pr(number, branch, expected_head=commit)
            if observed["base"].get("sha") != envelope.base_sha or self.client.ref(self.profile.base_ref) != envelope.base_sha:
                raise BoundaryError("publication exists but base evidence became stale")
            return number, commit
        except BaseException:
            self.journal.block(envelope)
            raise

    def reconcile(self, envelope):
        """Read only, including after cancellation, expiry, restart or restore.

        Confirms known exact effects, never resumes a job, dispatches a write,
        releases dependencies or revives a phase grant.
        """
        self.client.repository()
        observations = []
        for operation in self.journal.pending(envelope):
            if operation["state"] == "NOT_SENT":
                continue
            observed = self._observe(envelope, operation)
            if observed is None:
                observations.append((operation["id"], "UNKNOWN"))
                continue
            self.journal.confirm(operation["id"], observed)
            if operation["kind"] in ("CREATE_REF", "UPDATE_REF"):
                self.journal.remember(envelope, head_sha=observed)
            elif operation["kind"] == "CREATE_PR":
                request = json.loads(operation["request"])
                self.journal.remember(envelope, head_sha=request["sha"], pr_number=int(observed))
            observations.append((operation["id"], "CONFIRMED"))
        return tuple(observations)

    def review_ready(self, envelope, snapshot):
        """Reread remote identities before evaluating the complete CI snapshot."""
        try:
            self.client.repository()
            branch = self.profile.branch(envelope.task_id)
            if (snapshot.revision.repository_id != envelope.repository_id
                    or snapshot.revision.head_sha != self.client.ref(branch)
                    or snapshot.revision.base_sha != self.client.ref(self.profile.base_ref)):
                raise BoundaryError("current branch/base moved; CI readiness is invalid")
            row = self.client.pr(snapshot.revision.pr_number, branch, expected_head=snapshot.revision.head_sha)
            if row["base"].get("sha") != snapshot.revision.base_sha:
                raise BoundaryError("PR integration base changed")
            return self.journal.review_ready(envelope, self.profile, snapshot)
        except (CINotReady, RemoteError):
            self.journal.wait_ci(envelope)
            raise
        except BaseException:
            self.journal.block(envelope)
            raise
