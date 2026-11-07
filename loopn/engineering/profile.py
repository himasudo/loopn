"""Trusted reusable repository policy, outside candidate source."""
from dataclasses import dataclass
import re

from loopn.store import fingerprint
from loopn.verify.scope import ScopeError, ScopeRules, canonical_scope_rules
from .ci import CIPolicy
from .contracts import BoundaryError, digest, opaque_id
from .verification import VerificationProfile
from .workspace import DEFAULT_SOURCE_POLICY, PathPolicy, SourcePolicy, gate_change, protected_path


def baseline_test_digest(baseline):
    """Digest of the baseline's test/build/security configuration files (path, mode, blob)."""
    return fingerprint([{"path": f.path, "mode": f.mode, "blob": f.blob_sha}
                        for f in sorted(baseline.files, key=lambda f: f.path) if protected_path(f.path)])


def ref_name(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,180}", value)
            or any(part in ("", ".", "..") or part.endswith((".lock", ".")) or part.startswith(".") for part in value.split("/"))
            or ".." in value):
        raise BoundaryError("unsafe or unsupported branch reference")
    return value


def phase_paths(scope):
    if (not isinstance(scope, dict) or set(scope) - {"paths", "network"}
            or scope.get("network", "none") != "none"
            or not isinstance(scope.get("paths"), list) or not 1 <= len(scope["paths"]) <= 100):
        raise BoundaryError("supported phase paths and isolated command network are required")
    paths = []
    for path in scope["paths"]:
        if not isinstance(path, str):
            raise BoundaryError("invalid phase path rule")
        path = path[:-2] if path.endswith("/**") else path
        if any(ch in path for ch in "*?["):
            raise BoundaryError("unsupported phase path pattern")
        paths.append(path)
    return PathPolicy(tuple(paths)).allowed


@dataclass(frozen=True)
class CommitAuthor:
    name: str
    email: str

    def __post_init__(self):
        if (not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 120
                or any(ord(ch) < 32 or ch in "<>" for ch in self.name)
                or not isinstance(self.email, str) or len(self.email) > 254
                or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+", self.email)):
            raise BoundaryError("reviewed commit author identity required")


@dataclass(frozen=True)
class RepositoryProfile:
    repository_id: int
    full_name: str
    base_ref: str
    paths: PathPolicy
    verification: VerificationProfile
    ci: CIPolicy
    author: CommitAuthor | None = None
    runtime_bundle_digest: str | None = None
    job_policy_digest: str | None = None
    worker_binding_digest: str | None = None
    worker_process_digest: str | None = None
    cgroup_policy_digest: str | None = None
    codex_policy_digest: str | None = None
    checkout_contract_digest: str | None = None
    native_client_digest: str | None = None
    source: SourcePolicy = DEFAULT_SOURCE_POLICY
    verification_policy_digest: str | None = None
    scope_rules_digest: str | None = None
    baseline_tree: str | None = None
    scope_rules: ScopeRules | None = None

    def __post_init__(self):
        if (type(self.repository_id) is not int or self.repository_id <= 0
                or not isinstance(self.full_name, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}/[A-Za-z0-9_.-]{1,100}", self.full_name)
                or self.full_name.split("/")[1] in (".", "..")
                or not isinstance(self.paths, PathPolicy) or not isinstance(self.verification, VerificationProfile)
                or not isinstance(self.ci, CIPolicy)
                or type(self.source) is not SourcePolicy
                or (self.author is not None and not isinstance(self.author, CommitAuthor))):
            raise BoundaryError("invalid trusted repository profile")
        ref_name(self.base_ref)
        if self.verification_policy_digest is not None:
            digest(self.verification_policy_digest)
            digest(self.scope_rules_digest)
            try:
                rules = canonical_scope_rules(self.scope_rules)
            except ScopeError as exc:
                raise BoundaryError("a bound verification policy needs canonical enrolled scope rules") from exc
            if fingerprint(rules.document) != self.scope_rules_digest:
                raise BoundaryError("enrolled scope document differs from the bound rules digest")
            object.__setattr__(self, "scope_rules", rules)
            if not isinstance(self.baseline_tree, str) or not re.fullmatch(r"[0-9a-f]{40}", self.baseline_tree):
                raise BoundaryError("a bound verification policy needs its baseline tree")
            if self.verification.test_config_digest is None:
                raise BoundaryError("a bound verification policy needs immutable baseline checks")
        elif self.scope_rules_digest is not None or self.baseline_tree is not None or self.scope_rules is not None:
            raise BoundaryError("scope rules and baseline require a bound verification policy")
        if self.runtime_bundle_digest is not None:
            digest(self.runtime_bundle_digest)
        if self.job_policy_digest is not None:
            digest(self.job_policy_digest)
        if self.worker_binding_digest is not None:
            digest(self.worker_binding_digest)
        if self.worker_process_digest is not None:
            digest(self.worker_process_digest)
        for value in (self.cgroup_policy_digest, self.codex_policy_digest, self.checkout_contract_digest, self.native_client_digest):
            if value is not None: digest(value)

    @property
    def document(self):
        document = {"schema": "loopn.repository-policy.v1", "repository_id": self.repository_id,
                "full_name": self.full_name, "base_ref": self.base_ref,
                "paths": self.paths.__dict__, "verification": self.verification.document,
                "ci": self.ci.document,
                "additional_spend": 0, "agent_network": "isolated", "verification_network": "none",
                "automatic_merge": False, "commit_author": self.author.__dict__ if isinstance(self.author, CommitAuthor) else None}
        # Existing fake/unenrolled policy identities remain unchanged. Adding
        # or changing a reviewed runtime invalidates the prior phase grant.
        if self.runtime_bundle_digest is not None:
            document["runtime_bundle_digest"] = self.runtime_bundle_digest
        if self.job_policy_digest is not None:
            document["job_policy_digest"] = self.job_policy_digest
        if self.worker_binding_digest is not None:
            document["worker_binding_digest"] = self.worker_binding_digest
        if self.worker_process_digest is not None:
            document["worker_process_digest"] = self.worker_process_digest
        for key in ('cgroup_policy_digest', 'codex_policy_digest', 'checkout_contract_digest', 'native_client_digest'):
            value = getattr(self, key)
            if value is not None: document[key] = value
        # Only an explicit non-default source policy changes the identity.
        if not self.source.is_default:
            document["source_policy"] = self.source.identity
        # Binding a revised verification policy changes the identity; absent keeps the legacy one.
        if self.verification_policy_digest is not None:
            document["verification_policy_digest"] = self.verification_policy_digest
            document["scope_rules_digest"] = self.scope_rules_digest
            document["baseline_tree"] = self.baseline_tree
            # The enrolled repository identity binds these canonical bytes to the policy digest.
            document["scope_rules"] = self.scope_rules.document
        return document

    @property
    def identity(self):
        return fingerprint(self.document)

    def gate(self, candidate):
        """The one gate every caller applies: legacy gates without a bound policy; otherwise the trusted
        scope rules, baseline tree and baseline test configuration must match the candidate's."""
        base, frozen = candidate.baseline, candidate.frozen
        if self.verification_policy_digest is None:
            if getattr(candidate, 'rules', None) is not None:
                raise BoundaryError("candidate carries scope rules the repository policy does not bind")
            return gate_change(base, frozen, candidate.policy)
        try:
            supplied = canonical_scope_rules(getattr(candidate, 'rules', None))
        except ScopeError as exc:
            raise BoundaryError("candidate requires canonical bound scope rules") from exc
        # Recompute the document digest and compare the enrolled document too. Candidate methods,
        # identity properties and cached matching state are never the gate's authority.
        if (fingerprint(supplied.document) != self.scope_rules_digest
                or supplied.document != self.scope_rules.document):
            raise BoundaryError("candidate scope rules differ from the bound verification policy")
        if base.tree_sha != self.baseline_tree:
            raise BoundaryError("candidate baseline differs from the bound verification policy")
        expected = self.verification.test_config_digest
        if expected is None or baseline_test_digest(base) != expected:
            raise BoundaryError("baseline test configuration differs from the bound verification policy")
        return gate_change(base, frozen, candidate.policy, self.scope_rules)

    def branch(self, task_id):
        # Task revision lineage survives code-repair attempts. Titles, attempt
        # IDs, display names and search indexes do not determine publication.
        return ref_name("loopn/task-" + opaque_id(task_id))

    def task_paths(self, approved):
        paths = PathPolicy(approved, self.paths.max_changed_files, self.paths.max_changed_bytes)
        if any(not any(rule.startswith(parent) if parent.endswith("/") else rule == parent
                       for parent in self.paths.allowed) for rule in paths.allowed):
            raise BoundaryError("approved phase path exceeds the trusted project policy")
        return paths
