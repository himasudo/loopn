"""Explicit execution profiles. Missing profiles retain the historical sandbox boolean.

This is orchestration metadata, not an isolation or authorization boundary against a process
running as the operator's UID. In particular, legacy sandbox=False is never upgraded to direct.
"""
import os
from pathlib import Path

MODES = ('sandboxed', 'direct')
DIRECT_LABEL = 'UNSANDBOXED / TRUSTED DEVELOPMENT'
DIRECT_CAVEAT = (
    'Agents and tests run directly as the operator, with filesystem, shell and network access. '
    'Same-UID credentials, including the publishing token and subscription logins, are accessible '
    'to agents. Use a short-lived repository-scoped GitHub token. This profile provides no '
    'credential isolation or security certification. Source/tree checks remain detection layers.')


def select(sandbox=None, execution_mode=None):
    if execution_mode is not None and execution_mode not in MODES:
        raise ValueError(f'execution mode must be one of {", ".join(MODES)}')
    expected = execution_mode != 'direct'
    if execution_mode is not None and sandbox is not None and bool(sandbox) != expected:
        raise ValueError('execution mode conflicts with sandbox selection')
    enabled = expected if sandbox is None else bool(sandbox)
    if execution_mode == 'direct':
        require_non_root()
    return enabled


def require_non_root():
    if os.getuid() == 0 or os.geteuid() == 0:
        raise ValueError('direct mode requires a normal non-root login (for example SSH as loopnagent)')


def mode(spec):
    return spec.get('execution_mode') or ('sandboxed' if spec.get('sandbox') else 'legacy-unsandboxed')


def label(spec):
    return DIRECT_LABEL if mode(spec) == 'direct' else mode(spec)


def check(spec, state=None):
    """Detect inconsistent persisted selections; never infer direct from sandbox=False."""
    selected = spec.get('execution_mode')
    if selected is not None:
        select(spec.get('sandbox'), selected)
    if state is not None and state.get('execution_mode') != selected:
        raise ValueError('persisted execution mode differs between spec and state; refusing to change mode')


def claude_bypass_refusal(text):
    """Diagnose a CLI refusal without serializing environment values or ancestor arguments."""
    low = text.lower()
    if not (('bypasspermissions' in low or 'skip-permissions' in low) and
            ('sudo' in low or 'root' in low)):
        return None
    ancestry = []
    pid = os.getpid()
    for _ in range(16):
        try:
            status = (Path('/proc') / str(pid) / 'status').read_text().splitlines()
            fields = dict(line.split(':', 1) for line in status if ':' in line)
            ancestry.append(f'{fields["Name"].strip()}(uid={fields["Uid"].split()[0]})')
            pid = int(fields['PPid'].strip())
            if not pid:
                break
        except (OSError, KeyError, ValueError):
            break
    inherited = ', '.join(f'{k}={"present" if k in os.environ else "absent"}'
                          for k in ('SUDO_UID', 'SUDO_USER', 'SUDO_COMMAND'))
    return (f'Claude refused bypassPermissions under root/sudo detection: uid={os.getuid()}, '
            f'euid={os.geteuid()}; {inherited}; ancestry={" -> ".join(ancestry)}. '
            'Open a fresh normal non-root login (e.g. ssh loopnagent@VM), log in to Claude there, '
            'and resume from that shell without sudo. Direct mode will not fall back to acceptEdits.')
