"""Deterministic scripted agent for tests and demos.

The script maps a task's id to a list of steps, one per attempt (the last step
repeats). A step is {"status": ..., "files": {path: text or None}, "append":
{path: text}, "symlinks": {path: target}}. A file value of None deletes the file;
"append" adds to the end of a file (creating it if needed), after "files" are written.
"""
from __future__ import annotations

from pathlib import Path

from .base import OK, Result


class MockAdapter:
    name = "mock"

    def __init__(self, script):
        self.script = script
        self.calls = []
        self.feedback = []

    def run(self, workspace, *, task_id, attempt, prompt, timeout, feedback=None):
        self.calls.append((task_id, attempt))
        self.feedback.append(feedback)
        steps = self.script.get(task_id)
        if not steps:
            return Result("failed", "no script for task " + task_id)
        step = steps[min(attempt, len(steps)) - 1]
        root = Path(workspace)
        for rel, text in step.get("files", {}).items():
            target = root / rel
            if text is None:
                target.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
        for rel, text in step.get("append", {}).items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "a") as handle:
                handle.write(text)
        for rel, link in step.get("symlinks", {}).items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(link)
        return Result(step.get("status", OK), step.get("detail", ""))
