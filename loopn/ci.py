"""Decide whether the required checks have passed on one exact commit."""
from __future__ import annotations

SUCCESS, PENDING, FAILURE = "success", "pending", "failure"


def evaluate(check_runs, required):
    """check_runs: [{"name", "status", "conclusion"}] for a single head SHA.

    Returns (state, detail). With no required checks the result is success. A
    required check that is missing or still running is pending. Anything other
    than a completed `success` conclusion, including `skipped`, is a failure.
    """
    by_name = {}
    for run in check_runs:
        by_name.setdefault(run["name"], []).append(run)
    pending = None
    for name in required:
        runs = by_name.get(name)
        if not runs:
            pending = pending or "waiting for check: " + name
            continue
        for run in runs:
            if run.get("status") != "completed":
                pending = pending or "check still running: " + name
            elif run.get("conclusion") != "success":
                return FAILURE, "check %s concluded %s" % (name, run.get("conclusion"))
    return (PENDING, pending) if pending else (SUCCESS, "")
