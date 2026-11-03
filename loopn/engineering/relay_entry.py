"""Trusted relay child: sealed inherited configuration, no login/auth material."""
import fcntl
import os
import socket
import sys

from .codex import strict_json
from .contracts import BoundaryError, require_native_execution
from .cgroups import CgroupPolicy, KernelCgroups
from .native_policy import WorkerIdentityPolicy
from .relay import RelayPolicy
from .relay_runtime import RelayLease, serve_owned
from .worker import WorkerBinding


def decode(raw):
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= 32768:
        raise BoundaryError('bounded relay startup specification required')
    value = strict_json(raw)
    if not isinstance(value, dict) or set(value) != {'binding', 'identity', 'policy', 'cgroups', 'lease', 'pin'}:
        raise BoundaryError('exact relay startup schema required')
    try:
        binding = WorkerBinding(**value['binding'])
        identity = dict(value['identity']); identity['supplementary_gids'] = tuple(identity['supplementary_gids'])
        identity = WorkerIdentityPolicy(binding, **identity)
        policy = dict(value['policy']); policy['hosts'] = tuple(policy['hosts'])
        policy = RelayPolicy(**policy)
        cgroups, lease = CgroupPolicy(**value['cgroups']), RelayLease(**value['lease'])
        if cgroups.worker_binding != binding.identity or policy.worker_binding_digest != binding.identity:
            raise BoundaryError('relay startup identities differ')
        return identity, policy, cgroups, lease, value['pin']
    except (TypeError, KeyError, AttributeError):
        raise BoundaryError('invalid relay startup fields') from None


def main(argv=None):
    require_native_execution()  # before descriptors, imports of policy data or sockets
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (4,5) or any(not str(a).isdigit() for a in args):
        raise BoundaryError('four inherited private descriptors required')
    config, endpoint, control, ready = map(int, args[:4])
    meter=int(args[4]) if len(args)==5 else None
    if meter is not None and (meter<3 or meter in (config,endpoint,control,ready)): raise BoundaryError('relay observation descriptor aliases denied')
    if min(config, endpoint, control, ready) < 3 or len({config, endpoint, control, ready}) != 4:
        raise BoundaryError('relay descriptor aliases denied')
    seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
    if fcntl.fcntl(config, fcntl.F_GET_SEALS) & seals != seals:
        raise BoundaryError('relay startup configuration is not sealed')
    os.lseek(config, 0, 0)
    try: identity, policy, cgroups, lease, pin = decode(os.read(config, 32769))
    finally: os.close(config)
    for fd in (endpoint, control, ready): os.set_inheritable(fd, False)
    with socket.socket(fileno=endpoint) as listener:
        serve_owned(listener, control, lease, policy, identity, KernelCgroups(cgroups), pin, ready=ready,meter=meter)


if __name__ == '__main__':
    try: main()
    except Exception: raise SystemExit(125) from None  # no startup data/traceback output
