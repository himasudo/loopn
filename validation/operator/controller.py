"""Operator candidate: offline pinning/preflight only; no execution backend approved.

Copy and independently review outside the candidate before trusting this program.
Never imports candidate modules, executes commands, or changes VM/host policy.
"""
import argparse
import hashlib
import json
from pathlib import Path
import stat

GATES = (
    'independent-controller-runtime-policy-review',
    'hypervisor-no-nics-no-shares-no-sockets-no-agents',
    'nonroot-worker-cgroup-watchdog-and-kill-canaries',
    'outer-loopback-bind-connect-ipv4-ipv6',
    'actual-context-implementer-tests-readiness',
    'inner-tests-network-denial-tcp-udp-ipv4-ipv6',
    'host-secret-socket-mount-symlink-write-negative-canaries',
    'capabilities-no-new-privs-setuid-negative-canaries',
    'dummy-secret-argv-wrapper-log-report-state-canaries',
    'normal-timeout-sigkill-descendant-cleanup-cgroup-empty',
)
TEST_MODULES = (
    'tests.test_duo_supervisor', 'tests.test_duo_sandbox',
    'tests.test_duo_hardening', 'tests.test_duo_pipeline',
    'tests.test_duo_github_transport', 'tests.test_duo_publisher',
)


def manifest(root):
    """Pin bytes, paths, types, modes and symlink targets without following links."""
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError('source must be a real directory')
    rows = []
    def visit(path):
        info = path.lstat()
        row = {'path': path.relative_to(root).as_posix(), 'mode': stat.S_IMODE(info.st_mode)}
        if stat.S_ISLNK(info.st_mode):
            row.update(type='symlink', target=str(path.readlink()))
        elif stat.S_ISREG(info.st_mode):
            row.update(type='file', sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        elif stat.S_ISDIR(info.st_mode):
            row.update(type='directory')
        else:
            raise ValueError('special source entry refused')
        rows.append(row)
        if row['type'] == 'directory':
            for child in sorted(path.iterdir()):
                visit(child)
    visit(root)
    return rows


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def plan(source, inventory):
    """Inventory is operator input to review, never proof of actual isolation."""
    required = {'independent_review_digest', 'vm_image_digest', 'kernel_digest',
                'runtime_digest', 'policy_digest', 'controller_digest', 'test_oracle_digest'}
    if any(not isinstance(inventory.get(k), str) or len(inventory[k]) != 64 or
           any(c not in '0123456789abcdef' for c in inventory[k]) for k in required):
        raise ValueError('exact reviewed digests required')
    if inventory.get('nics') != [] or inventory.get('host_shares') != [] or inventory.get('forwarded_sockets') != [] or inventory.get('guest_agents') != []:
        raise ValueError('credential-free VM must have zero NICs, shares, forwarded sockets and guest agents')
    if inventory.get('credential_free') is not True or inventory.get('hypervisor_network_disabled_before_candidate') is not True:
        raise ValueError('credential-free hypervisor isolation must precede candidate entry')
    rows = manifest(source)
    return {'status': 'NOT_READY', 'acceptance': False,
            'blocker': 'No independently approved VM execution/evidence/watchdog backend supplied',
            'source_manifest': rows, 'source_digest': digest(rows),
            'operator_inventory': inventory, 'required_gates': GATES,
            'commands': [['python3', '-m', 'unittest', '-v', *TEST_MODULES],
                         ['python3', '-m', 'unittest', 'discover', '-v']],
            'environment': {'LOOPN_DUO_REQUIRE_SANDBOX': '1'},
            'allowed_skips': 0, 'allowed_failures': 0,
            'external_logs_required': True, 'candidate_python_as_root': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    if args.execute:
        parser.error('execution unavailable: independent approval and trusted backend required')
    try:
        result = plan(args.source, json.loads(args.inventory.read_text()))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))
    return 2  # A generated plan is deliberately never a release success.


if __name__ == '__main__':
    raise SystemExit(main())
