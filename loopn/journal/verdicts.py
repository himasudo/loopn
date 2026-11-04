"""Durable exact-revision verifier verdicts on the exclusive journal (LLD section 6.5).

Requires the explicitly activated ``m2_verdicts`` schema extension (``Controller.activate_verdicts``); constructing the
journal never creates or repairs schema. The verdict row and its event commit in one transaction. Identical writes are
idempotent, conflicting evidence for the same attempt rolls back. Records are data only: reading one never restores
authority, and a record from an earlier generation is reported as historical.
"""
import sqlite3

from loopn.engineering.contracts import BoundaryError
from loopn.engineering.journal import decode_envelope
from loopn.migrations import MigrationError, ensure_verdict_schema
from loopn.store.base import Conflict
from loopn.verify import evidence as ev

_COLUMNS = ("attempt_id", "generation", "candidate_id", "base_sha", "tree_hash", "command_hash", "repetitions",
            "profile_id", "policy_id", "advisory_hash", "simulated", "verdict", "reasons", "evidence_hash")


class VerdictConflict(BoundaryError):
    """Conflicting or mismatched verdict evidence."""


def _decode_reasons(raw):
    if type(raw) is not str or not raw.isascii():
        raise ev.EvidenceError("invalid reasons")
    return tuple(raw.split(",")) if raw else ()


class VerdictJournal:
    def __init__(self, controller):
        self.controller = controller
        if getattr(controller, "db", None) is None:
            raise BoundaryError("open exclusive controller required")
        try:
            if not controller.verdicts_active():
                raise BoundaryError("verdict schema is not activated")
            ensure_verdict_schema(controller.db)  # revalidates exactly; never creates (marker present)
        except (MigrationError, Conflict) as exc:
            raise BoundaryError(f"verdict schema rejected: {exc}") from exc

    def _run(self, cursor, attempt_id):
        row = cursor.execute("""SELECT a.generation,r.envelope,r.simulated FROM attempts a
            JOIN m2_runs r ON r.attempt_id=a.id WHERE a.id=?""", (attempt_id,)).fetchone()
        if row is None:
            raise BoundaryError("unknown M2 attempt")
        return row["generation"], decode_envelope(row["envelope"]), bool(row["simulated"])

    def record(self, spec, evidence, *, attempt_id, lease=None):
        """Recompute and persist the verdict for the current-generation attempt; returns the stored record.

        Attempts claimed under a revised lease accept a verdict only with ``lease=(worker_id, fence)`` that is
        current lease authority inside the writing transaction; the credentials are rejected for other attempts.
        """
        c = self.controller
        with c.tx() as cursor:
            leased = c.attempt_leased(cursor, attempt_id)
        if leased and c.lifecycle_active():
            try:
                c.expire_leases(attempt_id)  # fail-stop a due lease durably before judging this write
            except Conflict as exc:
                raise BoundaryError(f"lease lifecycle unavailable: {exc}") from exc
        try:
            with c.tx() as cursor:
                if leased != (lease is not None):
                    raise BoundaryError("lease credentials are required exactly for leased attempts")
                if leased:
                    try:
                        c.authorize_lease(cursor, attempt_id, *lease)
                    except (Conflict, ValueError) as exc:
                        raise BoundaryError(f"lease authority rejected: {exc}") from exc
                generation, envelope, simulated = self._run(cursor, attempt_id)
                if generation != c.generation:
                    raise BoundaryError("verdicts can only be recorded for the current generation")
                try:
                    candidate = ev.build_record(spec, evidence, attempt_id=attempt_id, generation=generation,
                                                base_sha=envelope.base_sha, simulated=simulated)
                except ev.EvidenceError as exc:
                    raise BoundaryError(f"verdict evidence rejected: {exc}") from exc
                if candidate.policy_id != envelope.policy_digest:
                    raise VerdictConflict("verdict policy differs from the admitted subject")
                existing = cursor.execute("SELECT * FROM m2_verdicts WHERE attempt_id=?", (attempt_id,)).fetchone()
                if existing is not None:
                    if self._row(existing) != candidate:
                        raise VerdictConflict("conflicting verdict evidence for attempt")
                    return candidate
                cursor.execute("INSERT INTO m2_verdicts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (candidate.attempt_id, candidate.generation, candidate.candidate_id,
                                candidate.base_sha, candidate.tree_hash, candidate.command_hash,
                                candidate.repetitions, candidate.profile_id, candidate.policy_id,
                                candidate.advisory_hash,
                                int(candidate.simulated), candidate.verdict, ",".join(candidate.reasons),
                                candidate.evidence_hash))
                c.event(cursor, "attempt", attempt_id, "m2_verdict_recorded",
                        {"verdict": candidate.verdict, "reasons": len(candidate.reasons),
                         "evidence": candidate.evidence_hash, "commands": candidate.command_hash})
                return candidate
        except sqlite3.Error as exc:
            raise BoundaryError("verdict storage failed") from exc

    @staticmethod
    def _row(row):
        try:
            values = {k: row[k] for k in _COLUMNS}
            if values["simulated"] not in (0, 1):
                raise ev.EvidenceError("invalid simulated")
            values["simulated"] = bool(values["simulated"])
            values["reasons"] = _decode_reasons(values["reasons"])
            return ev.VerdictRecord(**values)
        except ev.EvidenceError as exc:
            raise BoundaryError(f"stored verdict is malformed: {exc}") from exc

    def lookup(self, spec, *, attempt_id, generation, base_sha, simulated):
        """Exact-match read: None if no record; ``VerdictConflict`` if any bound field differs."""
        row = self.controller.db.execute("SELECT * FROM m2_verdicts WHERE attempt_id=?", (attempt_id,)).fetchone()
        if row is None:
            return None
        stored = self._row(row)
        try:
            expected = ev.binding(spec, attempt_id=attempt_id, generation=generation,
                                  base_sha=base_sha, simulated=simulated)
        except ev.EvidenceError as exc:
            raise BoundaryError(f"verdict lookup rejected: {exc}") from exc
        if ev.record_binding(stored) != expected:
            raise VerdictConflict("stored verdict does not match the requested exact revision")
        return stored

    def is_current(self, record):
        """True only for a record of the running generation; never implies execution or publication authority."""
        return record.generation == self.controller.generation
