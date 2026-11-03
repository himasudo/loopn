"""Passive translation of configured required checks into a simple CI policy.

Pure: no file, environment, database, subprocess or network access, and the
inputs are never mutated. App IDs are never discovered from observations; the
caller supplies the trusted mapping explicitly.
"""
from collections.abc import Mapping

from loopn.config import ProjectConfig
from loopn.engineering.contracts import BoundaryError
from loopn.publish.ci import CIPolicy, RequiredCheck

MAX_CHECKS = 20


def simple_ci_policy_from_config(project, trusted_app_ids, max_age_seconds):
    """Build `CIPolicy.simple` from `project.required_checks`, in configured order.

    `trusted_app_ids` maps every required check name to a positive integer
    GitHub app ID; its keys must equal the configured checks exactly (no
    missing, extra or defaulted entries). `max_age_seconds` is explicit and is
    not clamped (1..300, enforced by `CIPolicy`). Any violation, including an
    empty, duplicated or oversized check list, raises `BoundaryError`; checks
    are never dropped, renamed or defaulted."""
    if not isinstance(project, ProjectConfig):
        raise BoundaryError("ProjectConfig required for CI policy")
    checks = project.required_checks
    if not isinstance(checks, (tuple, list)) or not 1 <= len(checks) <= MAX_CHECKS:
        raise BoundaryError("between 1 and 20 required checks needed for CI policy")
    if not all(isinstance(name, str) for name in checks) or len(set(checks)) != len(checks):
        raise BoundaryError("required check names must be unique strings")
    if not isinstance(trusted_app_ids, Mapping):
        raise BoundaryError("explicit trusted app ID mapping required")
    names = set(checks)
    if (len(trusted_app_ids) != len(checks) or any(not isinstance(key, str) for key in trusted_app_ids)
            or set(trusted_app_ids) != names):
        raise BoundaryError("trusted app IDs must match required checks exactly")
    if type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 300:
        raise BoundaryError("invalid CI observation age")
    return CIPolicy.simple((RequiredCheck(name, trusted_app_ids[name]) for name in checks), max_age_seconds)
