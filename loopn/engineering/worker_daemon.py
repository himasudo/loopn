"""Socket-activated separate worker entry point. Native admission stays closed.

Only locally staged, private policy is accepted. No installation, socket bind,
account creation, credential loading or policy repair is performed here.
"""
import argparse
import os
from pathlib import Path
import socket
import sys
import time

from loopn.store import encode
from loopn.verify.scope import decode_scope_rules
from .ci import decode_ci_policy
from .codex import strict_json
from .contracts import BoundaryError, require_native_execution
from .cgroups import CgroupPolicy, CgroupRegistry, KernelCgroups
from .handoff import _read
from .native_policy import WorkerIdentityPolicy
from .podman import OfflineJobPolicy, PodmanBackend
from .profile import CommitAuthor, RepositoryProfile
from .runtime import _directory
from .verification import VerificationProfile
from .worker import WorkerBinding, WorkerLedger, WorkerService
from .worker_process import PodmanProcessPolicy, WorkerPodmanTransport
from .workspace import DEFAULT_SOURCE_POLICY, PathPolicy, SourcePolicy


def decode_client_setup(raw, binding, jobs, cgroups, process, profiles):
    """Optional private native client enrollment; no report/flag grants launch."""
    from .client_boundary import ClientBoundary
    from .native_policy import CodexClientPolicy
    from .relay import RelayPolicy
    from .runtime import RuntimeArtifact, RuntimeManifest
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= 32768: raise BoundaryError('bounded private client policy required')
    value = strict_json(raw)
    if (not isinstance(value, dict) or set(value) != {'schema','client','relay','paths','helper_digest','runtime_manifest'}
            or value['schema'] != 'loopn.native-client.v1'):
        raise BoundaryError('exact private native client policy required')
    try:
        relay = dict(value['relay']); relay['hosts'] = tuple(relay['hosts'])
        relay, client = RelayPolicy(**relay), CodexClientPolicy(**value['client'])
        document = value['runtime_manifest']
        manifest = RuntimeManifest(document['cli_version'], document['architecture'], tuple(
            RuntimeArtifact(**{k:v for k,v in item.items() if k != 'output_path'}) for item in document['artifacts']))
        if encode(manifest.document) != encode(document): raise BoundaryError('native runtime manifest has changed fields')
        boundary = ClientBoundary(binding, client, relay, jobs, cgroups.identity, process.identity,
                                  **value['paths'], helper_digest=value['helper_digest'])
        if manifest.identity != client.runtime_digest or any(p.native_client_digest != boundary.identity
                or p.codex_policy_digest != client.identity or p.runtime_bundle_digest != manifest.identity for p in profiles):
            raise BoundaryError('client/runtime differs from enrolled repository policies')
        return boundary, manifest
    except (TypeError, KeyError, AttributeError): raise BoundaryError('invalid private native client policy fields') from None


def decode_profile(raw, source=None):
    """``source`` is the trusted SourcePolicy; a non-default profile must be given the one it names."""
    if not isinstance(raw, dict): raise BoundaryError('typed local repository policy required')
    try:
        paths = raw['paths']
        verification, ci = raw['verification'], raw['ci']
        if source is None:
            source = DEFAULT_SOURCE_POLICY
        if type(source) is not SourcePolicy or (None if source.is_default else source.identity) != raw.get('source_policy'):
            raise BoundaryError('trusted source policy differs from the local repository policy')
        profile = RepositoryProfile(raw['repository_id'], raw['full_name'], raw['base_ref'],
            PathPolicy(tuple(paths['allowed']), paths['max_changed_files'], paths['max_changed_bytes']),
            VerificationProfile(tuple(tuple(c) for c in verification['commands']), verification['image_digest'], verification['runtime_seconds'],
                *(verification.get(k, d) for k, d in (('repetitions', 1), ('test_config_digest', None)))),
            decode_ci_policy(ci),
            CommitAuthor(**raw['commit_author']) if raw['commit_author'] is not None else None,
            **{key: raw[key] for key in ('runtime_bundle_digest', 'job_policy_digest', 'worker_binding_digest',
                'worker_process_digest', 'cgroup_policy_digest', 'codex_policy_digest', 'checkout_contract_digest', 'native_client_digest', 'verification_policy_digest', 'scope_rules_digest', 'baseline_tree') if key in raw},
            source=source, scope_rules=decode_scope_rules(raw['scope_rules']) if 'scope_rules' in raw else None)
        if encode(profile.document) != encode(raw): raise BoundaryError('local repository policy has unsupported/changed fields')
        return profile
    except (TypeError, KeyError, ValueError):
        raise BoundaryError('invalid local repository policy') from None


def decode_setup(raw, sources=()):
    """``sources``: trusted SourcePolicy objects; each non-default repository profile must name one of them."""
    if (not isinstance(raw, bytes) or not 1 <= len(raw) <= 65536):
        raise BoundaryError('bounded local worker policy required')
    data = strict_json(raw)
    if (not isinstance(data, dict) or set(data) != {'schema', 'binding', 'identity', 'job_policy', 'cgroup_root', 'process', 'generation', 'repositories'}
            or data['schema'] != 'loopn.native-worker.v1' or type(data['generation']) is not int or data['generation'] < 1
            or not isinstance(data['repositories'], list) or not 1 <= len(data['repositories']) <= 10):
        raise BoundaryError('exact native worker policy schema required; reports/enable flags are not policy')
    try:
        binding = WorkerBinding(**data['binding'])
        identity_data = data['identity']
        if not isinstance(identity_data.get('supplementary_gids'), list):
            raise BoundaryError('explicit worker group policy required')
        identity = WorkerIdentityPolicy(binding, **{**identity_data, 'supplementary_gids': tuple(identity_data['supplementary_gids'])})
        jobs = OfflineJobPolicy(**data['job_policy'])
        cgroups = CgroupPolicy(data['cgroup_root'], binding.identity)
        process_data = dict(data['process'])
        if not isinstance(process_data.get('helper_pins'), list): raise BoundaryError('explicit native helper pins required')
        process_data['helper_pins'] = tuple(tuple(pin) for pin in process_data['helper_pins'])
        process = PodmanProcessPolicy(binding, **process_data)
        if (process.identity_policy_digest != identity.identity or process.cgroup_policy_digest != cgroups.identity
                or process.python_sha256 is None or not process.helper_pins):
            raise BoundaryError('native process/identity/cgroup policy binding mismatch')
        trusted = {s_.identity: s_ for s_ in sources if type(s_) is SourcePolicy and not s_.is_default}
        profiles = tuple(decode_profile(p, trusted.get(p.get('source_policy')) if isinstance(p, dict) else None) for p in data['repositories'])
        if (len({p.identity for p in profiles}) != len(profiles)
                or any(p.worker_binding_digest != binding.identity or p.job_policy_digest != jobs.identity
                       or p.worker_process_digest != process.identity or p.cgroup_policy_digest != cgroups.identity for p in profiles)):
            raise BoundaryError('native repository policy enrollment mismatch')
        return binding, identity, jobs, cgroups, process, profiles, data['generation']
    except (TypeError, KeyError, ValueError, AttributeError):
        raise BoundaryError('invalid native worker policy fields') from None


def load_setup(path, sources=()):
    target = Path(path)
    parent = _directory(target.parent, private=True)
    try: return decode_setup(_read(parent, target.name, 65536, time.monotonic() + 10), sources)
    finally: os.close(parent)


def inherited_listener(binding):
    require_native_execution()
    if os.environ.get('LISTEN_PID') != str(os.getpid()) or os.environ.get('LISTEN_FDS') != '1':
        raise BoundaryError('one supervised socket-activation descriptor required')
    listener = socket.socket(fileno=os.dup(3))
    if (listener.family != socket.AF_UNIX or listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
            or listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) != 1
            or listener.getsockname() != binding.socket_path):
        listener.close(); raise BoundaryError('worker listener does not match its reviewed binding')
    return listener


def serve(service, listener):
    require_native_execution()
    listener.settimeout(1)
    try:
        while True:
            try: connection, _ = listener.accept()
            except socket.timeout: continue
            with connection:
                try: service.serve_connected(connection, service.binding)
                except (BoundaryError, OSError):
                    # The caller retains UNKNOWN after an interrupted effect.
                    # Never log private protocol/inspection/auth/error data.
                    continue
    finally:
        for ident in tuple(service.backend.transport.guards):
            # Closing without the clean D byte is a parent-death/cancel signal
            # to the independent owned-cgroup watchdog.
            process, control = service.backend.transport.guards.pop(ident)
            os.close(control)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Loopn separate worker; no native execution enrollment is available.')
    parser.add_argument('--config', required=True)
    parser.add_argument('--client-config')
    parser.add_argument('--supervised-acceptance', action='store_true', help='Bind a live root-approved finite acceptance session, never a scheduler')
    args = parser.parse_args(argv)
    ledger = listener = None
    try:
        if args.supervised_acceptance:
            from .supervision import bind_supervised
            bind_supervised('worker')
        require_native_execution()  # before config, listener, database or kernel I/O
        if args.supervised_acceptance:
            import hashlib
            from .supervisor import root_read,PLAN
            from .acceptance import decode_run_plan
            reviewed=decode_run_plan(root_read(PLAN,2*1024*1024))
            for path,key in ((args.config,'worker_config_sha256'),(args.client_config,'client_config_sha256')):
                if path is None: raise BoundaryError('supervised client policy required')
                target=Path(path);parent=_directory(target.parent,private=True)
                try: observed=_read(parent,target.name,65536,time.monotonic()+10)
                finally: os.close(parent)
                if hashlib.sha256(observed).hexdigest()!=reviewed[key]: raise BoundaryError('installed private policy differs from root-approved plan')
        binding, identity, jobs, cgroups, process, profiles, generation = load_setup(args.config)
        identity.require_current(); process.require_configuration()
        ledger = WorkerLedger(Path(process.home) / 'ledger/worker.sqlite')
        kernel = KernelCgroups(cgroups)
        kernel.prepare()
        scopes = CgroupRegistry(ledger, kernel)
        transport = WorkerPodmanTransport(process, scopes=scopes, identity=identity)
        service = WorkerService(ledger, profiles, jobs, PodmanBackend(transport), binding=binding, generation=generation, scopes=scopes)
        if args.client_config is not None:
            from .agent import WorkerAgent
            from .agent_process import NativeAgentProcess
            from .agent_rpc import AgentService, WorkerRouter
            target = Path(args.client_config)
            parent = _directory(target.parent, private=True)
            try: raw = _read(parent, target.name, 32768, time.monotonic() + 10)
            finally: os.close(parent)
            boundary, manifest = decode_client_setup(raw, binding, jobs, cgroups, process, profiles)
            native = NativeAgentProcess(transport, boundary, manifest, source_root=Path(__file__).resolve().parent)
            agent = WorkerAgent(ledger, boundary, profiles, scopes, native, b'')
            service = WorkerRouter(service, AgentService(agent))
        listener = inherited_listener(binding)
        serve(service, listener)
        return 0
    except (BoundaryError, OSError, ValueError):
        print('Native worker unavailable: reviewed local containment/enrollment is required.', file=sys.stderr)
        return 2
    finally:
        if listener is not None: listener.close()
        if ledger is not None: ledger.close()


if __name__ == '__main__': raise SystemExit(main())
