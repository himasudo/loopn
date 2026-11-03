"""Read-only observation of an owner's PR merge (LLD 3.2, 7.5).

Loopn never merges. This path only reads the PR and merge commit, then records
the result through the journal. A remote failure or ambiguous observation never
completes a task.
"""
from dataclasses import dataclass

from loopn.engineering.contracts import BoundaryError, require_native_execution
from loopn.publish.github import RemoteError
from loopn.engineering.journal import UnresolvedWork


@dataclass(frozen=True)
class MergeProgress:
    state: str  # AWAITING_MERGE, COMPLETED, BLOCKED, UNAVAILABLE or RECONCILIATION_REQUIRED
    pr_number: int | None = None
    head_sha: str | None = None
    merge_sha: str | None = None
    merged_with_drift: bool | None = None


class MergeObserver:
    def __init__(self, journal, profile, client):
        if client.profile.identity != profile.identity:
            raise BoundaryError("merge observer client/profile mismatch")
        self.journal, self.profile, self.client = journal, profile, client

    @staticmethod
    def _done(row):
        return MergeProgress("COMPLETED", row["pr_number"], row["head_sha"], row["merge_sha"], bool(row["merged_with_drift"]))

    def observe(self, envelope):
        simulated = self.client.simulated
        if type(simulated) is not bool:
            raise BoundaryError("merge observer client lacks explicit provenance")
        if simulated is not True:
            require_native_execution()
        subject = self.journal.merge_subject(envelope, self.profile, simulated=simulated)
        if "recorded" in subject:
            return self._done(subject["recorded"])  # repeat: no remote read, no second event
        number, head = subject["pr_number"], subject["head_sha"]
        try:
            self.client.repository()
            observed = self.client.observe_pr(number, subject["branch"], expected_head=head)
        except RemoteError:
            return MergeProgress("UNAVAILABLE", number, head)
        if observed.state == "open":
            return MergeProgress("AWAITING_MERGE", number, head)
        if observed.state == "closed_unmerged":
            self.journal.block_unmerged(envelope, self.profile, observed, simulated=simulated)
            return MergeProgress("BLOCKED", number, head)
        try:
            row = self.journal.complete_merge(envelope, self.profile, observed, simulated=simulated)
        except UnresolvedWork:
            return MergeProgress("RECONCILIATION_REQUIRED", number, head)
        return self._done(row)
