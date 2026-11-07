"""Immutable verification policy built from approved configuration (LLD section 18.2).

Inputs are a validated ``ProjectConfig``, the approved manifest scope and explicit trusted inputs
(image digest, runtime, the baseline tree, optional CI app ids, admission thresholds, permissions
and supplied original commit/tree claims). Existing converters are reused. Construction is
passive: no credential access, process launch, candidate command execution, filesystem or network
access (the baseline is an in-memory ``FrozenTree``). Any missing or unsupported input raises
``VerificationPolicyError``. Commands and test configuration come from the policy and the baseline,
never from a candidate or an adapter report.
"""
from collections.abc import Mapping
from dataclasses import dataclass
import re

from loopn.config import ProjectConfig
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.profile import baseline_test_digest
from loopn.engineering.verification import VerificationProfile
from loopn.publish.config import simple_ci_policy_from_config
from loopn.sandbox.admission import AdmissionError, policy_from_config as admission_from_config
from loopn.sandbox.config import source_policy_from_config
from loopn.sandbox.workspace import FrozenTree
from loopn.store import fingerprint
from loopn.verify.advisory_policy import PolicyError, policy_from_project as advisory_from_project
from loopn.verify.scope import ScopeError, ScopeRules, scope_rules

SCHEMA = "loopn.verification-policy.v1"
_SHA1 = re.compile(r"[0-9a-f]{40}\Z")
_COMMAND_KEYS = ("command", "commands", "test_command", "test_commands", "argv", "repetitions", "test_repeats")


class VerificationPolicyError(ValueError):
    """Missing, unsupported or inconsistent trusted verification input."""


@dataclass(frozen=True)
class TrustedVerificationInputs:
    """Explicit controller-owned inputs; nothing here is read from a candidate or adapter report."""
    image_digest: str
    runtime_seconds: int
    baseline: FrozenTree
    trusted_app_ids: Mapping | None = None
    ci_max_age_seconds: int | None = None
    admission: tuple | None = None  # (AdmissionConfig, reserve_bytes, max_request_bytes)
    allow_test_edits: bool = False
    allow_mode_changes: bool = False
    original_commit: str | None = None  # unverified claims; recorded, never replace the computed export
    original_tree: str | None = None


@dataclass(frozen=True)
class VerificationPolicy:
    project: str
    repository_id: int
    commands: tuple
    repetitions: int
    image_digest: str
    runtime_seconds: int
    rules: ScopeRules
    source: object
    advisory: object
    ci: object
    admission: object
    baseline_tree: str
    baseline_manifest: str
    test_config_digest: str
    original_commit: str | None
    original_tree: str | None

    @property
    def document(self):
        return {"schema": SCHEMA, "project": self.project, "repository_id": self.repository_id,
                "commands": [list(c) for c in self.commands], "repetitions": self.repetitions,
                "image_digest": self.image_digest, "runtime_seconds": self.runtime_seconds,
                "scope": self.rules.document, "source_policy": self.source.identity,
                "advisory": {"action": self.advisory.action, "repair_threshold": self.advisory.repair_threshold},
                "ci": None if self.ci is None else self.ci.document,
                "admission": None if self.admission is None else dict(self.admission.__dict__),
                "baseline_tree": self.baseline_tree, "baseline_manifest": self.baseline_manifest,
                "test_config_digest": self.test_config_digest,
                "original_commit": self.original_commit, "original_tree": self.original_tree}

    @property
    def identity(self):
        return fingerprint(self.document)

    def profile(self):
        """The ``VerificationProfile`` carrying this policy's commands, repetitions and test-config binding."""
        return VerificationProfile(self.commands, self.image_digest, self.runtime_seconds, self.repetitions,
                                   self.test_config_digest)

    def binding(self):
        """``RepositoryProfile`` keyword arguments binding this policy; ``profile.gate`` enforces them."""
        return {"verification_policy_digest": self.identity, "scope_rules_digest": self.rules.identity,
                "baseline_tree": self.baseline_tree, "scope_rules": self.rules}

    def select_commands(self, report=None):
        """Commands always come from the policy. A report that names commands or repetitions is refused
        unless it matches exactly (it can never choose or alter them)."""
        if report is not None:
            if not isinstance(report, Mapping):
                raise VerificationPolicyError("adapter report must be a mapping")
            for key in _COMMAND_KEYS:
                if key in report:
                    raise VerificationPolicyError("adapter report must not select commands or repetitions")
        return self.commands


def _fail(message):
    raise VerificationPolicyError(message)


def verification_policy_from_project(project, scope, inputs):
    if type(project) is not ProjectConfig:
        _fail("ProjectConfig required")
    if type(inputs) is not TrustedVerificationInputs:
        _fail("explicit trusted verification inputs required")
    if type(inputs.baseline) is not FrozenTree:
        _fail("trusted baseline tree required")
    if (type(inputs.allow_test_edits) is not bool or type(inputs.allow_mode_changes) is not bool):
        _fail("explicit boolean mode permissions required")
    for value in (inputs.original_commit, inputs.original_tree):
        if value is not None and (type(value) is not str or not _SHA1.match(value)):
            _fail("original commit/tree claims must be 40-hex object ids")
    if not project.test_command:
        _fail("a required test command is missing")
    if type(project.test_repeats) is not int or not 1 <= project.test_repeats <= 10:
        _fail("invalid repetition count")
    try:
        source = source_policy_from_config(project.source)
        if inputs.baseline.policy != source:
            _fail("baseline source policy differs from the configured source policy")
        rules = scope_rules(scope, project.protected_paths, allow_test_edits=inputs.allow_test_edits,
                            allow_mode_changes=inputs.allow_mode_changes)
        advisory = advisory_from_project(project)
        if project.required_checks:
            if inputs.trusted_app_ids is None or inputs.ci_max_age_seconds is None:
                _fail("trusted CI app ids and age are required for required checks")
            ci = simple_ci_policy_from_config(project, inputs.trusted_app_ids, inputs.ci_max_age_seconds)
        elif inputs.trusted_app_ids or inputs.ci_max_age_seconds is not None:
            _fail("CI inputs supplied without required checks")
        else:
            ci = None
        admission = None
        if inputs.admission is not None:
            if type(inputs.admission) is not tuple or len(inputs.admission) != 3:
                _fail("admission input must be (config, reserve_bytes, max_request_bytes)")
            admission = admission_from_config(*inputs.admission)
        profile = VerificationProfile((tuple(project.test_command),), inputs.image_digest, inputs.runtime_seconds,
                                      project.test_repeats)
    except (BoundaryError, ScopeError, PolicyError, AdmissionError) as exc:
        raise VerificationPolicyError(str(exc) or type(exc).__name__) from exc
    return VerificationPolicy(project.name, project.repository_id, profile.commands, profile.repetitions,
                              profile.image_digest, profile.runtime_seconds, rules, source, advisory, ci, admission,
                              inputs.baseline.tree_sha, inputs.baseline.manifest_digest,
                              baseline_test_digest(inputs.baseline), inputs.original_commit, inputs.original_tree)
