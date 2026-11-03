"""Mutable detached workspace custody; source returns only after owned cleanup."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import stat
import time

from loopn.store import encode, fingerprint
from .client_boundary import CODE_MODE_WRAPPER
from .codex import REPORT_SCHEMA, strict_json
from .contracts import BoundaryError
from .cgroups import CleanupReceipt
from .runtime import (OUTPUTS, RuntimeManifest, RuntimeStagingReceipt, _binding, _directory,
                      _source, _identity, _elf)
from .workspace import capture


def runtime_receipt(root, manifest, profile, envelope):
    _binding(manifest, profile, envelope)
    fd = _directory(root, private=True)
    deadline = time.monotonic() + 30
    try:
        if set(os.listdir(fd)) != {'codex', 'codex-code-mode-host', 'codex-resources'}:
            raise BoundaryError('runtime has unreviewed resources or installation metadata')
        resources = os.open('codex-resources', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        try:
            if set(os.listdir(resources)) != {'bwrap'}: raise BoundaryError('runtime has unreviewed helper resources')
        finally: os.close(resources)
        for artifact in manifest.artifacts:
            staged = replace(artifact, source_path=OUTPUTS[artifact.role])
            child, before = _source(fd, staged)
            try:
                if 'security.capability' in os.listxattr(child): raise BoundaryError('runtime has unreviewed file capabilities')
                result, size, first = hashlib.sha256(), 0, b''
                while True:
                    if time.monotonic() >= deadline: raise BoundaryError('runtime observation deadline exceeded')
                    block = os.read(child, min(1024 * 1024, artifact.size_bytes + 1 - size))
                    if not block: break
                    if not first: first = block[:64]
                    size += len(block); result.update(block)
                    if size > artifact.size_bytes: raise BoundaryError('runtime size differs')
                if (size != artifact.size_bytes or result.hexdigest() != artifact.sha256
                        or not _elf(first, manifest.architecture) or _identity(before) != _identity(os.fstat(child))):
                    raise BoundaryError('runtime bytes/ABI differ from the approved manifest')
            finally: os.close(child)
        receipt = RuntimeStagingReceipt(manifest.identity, profile.identity, envelope.identity,
            tuple(sorted((x.role, x.sha256, x.size_bytes) for x in manifest.artifacts)))
        receipt.require(manifest, profile, envelope)
        return receipt
    finally: os.close(fd)


class AgentStore:
    def __init__(self, boundary, *, simulated=False):
        if type(simulated) is not bool:raise BoundaryError('explicit source store provenance required')
        self.boundary=boundary
        self.code_mode_init=b'# Recorded supervisor fixture; never native.\n' if simulated else None

    def policy_files(self, plan, client_helper):
        spec = {'schema': 'loopn.client-init.v1', 'argv': list(plan.invocation.argv),
                'env': self.boundary.client.client_environment,
                'relay_name': plan.envelope.attempt_id + '.sock', 'deadline': plan.deadline,'audit_nonce':plan.identity}
        from .acceptance import PROBE
        init=self.code_mode_init
        if not isinstance(init,bytes) or not init or len(init)>65536:raise BoundaryError('verified Code Mode supervisor bytes required')
        return {'code_mode_init.py':init,'m2_probe.py':PROBE,'client.json': encode(spec).encode(), 'report.schema.json': encode(REPORT_SCHEMA).encode(),
                'code-mode-wrapper': CODE_MODE_WRAPPER.encode(), 'client_init.py': client_helper}

    def require_prepared(self, plan, client_helper):
        from .model_artifacts import read_artifact
        paths = self.boundary.paths(plan.envelope)
        if capture(Path(paths['workspace'])).tree_sha != plan.base_tree:
            raise BoundaryError('agent baseline changed before launch')
        fd = _directory(paths['policy'], private=True)
        try:
            files = self.policy_files(plan, client_helper)
            if set(os.listdir(fd)) != set(files): raise BoundaryError('client policy artifacts changed')
            for name, data in files.items():
                if read_artifact(fd, name, 65536, time.monotonic() + 10,
                                 mode=0o500 if name == 'code-mode-wrapper' else 0o400) != data:
                    raise BoundaryError('client launch policy changed')
        finally: os.close(fd)

    def prepare(self, plan, tree, client_helper):
        # No auth content is read/copied. The policy carries argv only; prompt
        # bytes travel on a bounded private input pipe, not a source mount.
        if tree.tree_sha != plan.base_tree: raise BoundaryError('agent baseline differs')
        paths = self.boundary.paths(plan.envelope)
        root_parent = Path(paths['root']).parent
        base = _directory(self.boundary.jobs.jobs_root, private=True)
        try:
            try: os.mkdir('agent-workspaces', 0o700, dir_fd=base)
            except FileExistsError: pass
            attempt = _directory(root_parent, private=True)
            try: os.mkdir(plan.envelope.attempt_id, 0o700, dir_fd=attempt)
            finally: os.close(attempt)
        finally: os.close(base)
        # An interrupted/duplicate prepare never overwrites or adopts a live
        # workspace. The durable PREPARING state must be reconciled instead.
        tree.export(Path(paths['workspace']))
        policy = Path(paths['policy']); policy.mkdir(mode=0o700)
        files = self.policy_files(plan, client_helper)
        fd = _directory(policy, private=True)
        try:
            for name, data in files.items():
                if not isinstance(data, bytes) or len(data) > 65536: raise BoundaryError('bounded trusted client helper required')
                child = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                0o500 if name == 'code-mode-wrapper' else 0o400, dir_fd=fd)
                try:
                    view = memoryview(data)
                    while view:
                        count = os.write(child, view)
                        if count <= 0: raise BoundaryError('client policy write interrupted')
                        view = view[count:]
                    os.fsync(child)
                finally: os.close(child)
            os.fchmod(fd, 0o500); os.fsync(fd)
        finally: os.close(fd)
        return fingerprint({'plan': plan.identity, 'tree': capture(Path(paths['workspace'])).manifest_digest,
                            'policy': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}})

    def frozen(self, plan, cleanup):
        if not isinstance(cleanup, CleanupReceipt): raise BoundaryError('agent export requires owned cgroup cleanup')
        cleanup.require(plan.envelope.attempt_id, plan, self.boundary.cgroup_policy_digest)
        # Called only after the worker journal validates the receipt against its
        # DRAINED scope. Source walks use no-follow descriptors and strict bounds.
        return capture(Path(self.boundary.paths(plan.envelope)['workspace']))
