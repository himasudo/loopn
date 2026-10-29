#!/usr/bin/env python3
"""Scriptable stand-in for Claude/Codex used by the duo supervisor tests.

Reads $DUO_MOCK_PLAN (JSON: {"implementer": [step...], "reviewer": [step...]}); the Nth call of a
role runs step N (the last step repeats).  Step keys: write {relpath: text}, write_abs {abs: text},
shell_pre [argv...] (run first), symlink {rel: target}, rm [rel], copy {cwd-relative src: abs dst}, sleep, spawn_child (path to record a background pid), stdout,
stderr, last (text for $DUO_LAST_MESSAGE), review (dict printed as the reviewer answer), exit.
The prompt received on stdin is saved next to the plan for assertions.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

role = os.environ['DUO_ROLE']
plan_path = Path(os.environ['DUO_MOCK_PLAN'])
plan = json.loads(plan_path.read_text())[role]
counter = plan_path.with_name(f'{plan_path.name}.{role}.count')
n = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(n))
step = plan[min(n, len(plan)) - 1]
plan_path.with_name(f'{plan_path.name}.{role}.{n}.prompt').write_text(sys.stdin.read())
marker = step.get('marker')
if marker:
    Path(marker).write_text(str(os.getpid()))
for argv in step.get('shell_pre', []):
    subprocess.run(argv, check=False, capture_output=True)
for rel, text in step.get('write', {}).items():
    p = Path(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
for ab, text in step.get('write_abs', {}).items():
    Path(ab).write_text(text)
for rel, target in step.get('symlink', {}).items():
    os.symlink(target, rel)
for src, dst in step.get('copy', {}).items():
    shutil.copy(src, dst)
for rel in step.get('rm', []):
    os.remove(rel)
if step.get('spawn_child'):
    c = subprocess.Popen(['sleep', '120'], start_new_session=False)
    Path(step['spawn_child']).write_text(str(c.pid))
if step.get('sleep'):
    time.sleep(step['sleep'])
if 'review' in step or 'json' in step:
    out = json.dumps(step['review'] if 'review' in step else step['json'])
    print(out)
    Path(os.environ['DUO_LAST_MESSAGE']).write_text(out)
if 'raw' in step:
    print(step['raw'])
    Path(os.environ['DUO_LAST_MESSAGE']).write_text(step['raw'])
if 'last' in step:
    Path(os.environ['DUO_LAST_MESSAGE']).write_text(step['last'])
if 'stdout' in step:
    print(step['stdout'])
if 'stderr' in step:
    print(step['stderr'], file=sys.stderr)
sys.exit(step.get('exit', 0))
