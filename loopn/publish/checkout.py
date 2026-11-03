"""Exact reviewed workflow contract; no log/artifact/agent attestation authority.

The deliberately narrow first native contract tests same-repository PR heads
in a pinned offline verifier container. Generating bytes installs no workflow,
dispatches no Actions run and approves no quota or spending.
"""
import base64
from dataclasses import dataclass
import re
import shlex

from loopn.store import fingerprint
from loopn.publish.ci import CINotReady
from loopn.publish.collector import CheckoutEvidence
from loopn.engineering.contracts import BoundaryError, object_id, require_native_execution
from loopn.engineering.workspace import git_hash, safe_path


@dataclass(frozen=True)
class CheckoutContract:
    workflow_path: str
    checkout_action_sha: str
    image_ref: str
    image_id: str
    commands: tuple[tuple[str, ...], ...]
    job_name: str = 'tests'

    def __post_init__(self):
        safe_path(self.workflow_path); object_id(self.checkout_action_sha)
        if (not re.fullmatch(r'\.github/workflows/[A-Za-z0-9_-]+\.ya?ml', self.workflow_path)
                or not isinstance(self.image_ref, str)
                or not re.fullmatch(r'[a-z0-9][a-z0-9./_-]{1,180}@sha256:[0-9a-f]{64}', self.image_ref)
                or not isinstance(self.image_id, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', self.image_id)
                or not isinstance(self.job_name, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,60}', self.job_name)
                or not isinstance(self.commands, tuple) or not 1 <= len(self.commands) <= 20):
            raise BoundaryError('reviewed exact-head checkout/image/command contract required')
        for command in self.commands:
            if (not isinstance(command, tuple) or not 1 <= len(command) <= 32
                    or any(not isinstance(arg, str) or not arg or len(arg) > 512 or '${' in arg
                           or any(ord(c) < 32 or ord(c) == 127 for c in arg) for arg in command)
                    or not re.fullmatch(r'/[A-Za-z0-9_./+-]+', command[0]) or '..' in command[0].split('/')):
                raise BoundaryError('bounded literal verifier command required')

    @property
    def steps(self):
        return ('Checkout exact head', 'Bind exact source', 'Prepare pinned image',
                *('Verify command ' + str(i + 1) for i in range(len(self.commands))))

    @property
    def workflow(self):
        # Fully generated literal YAML, not a permissive parser for arbitrary
        # workflow syntax, conditionals, remote scripts or reusable workflows.
        lines = ['name: Loopn verification', 'on:', '  pull_request:',
            '    types: [opened, synchronize, reopened]', 'permissions:', '  contents: read',
            'jobs:', '  verify:', '    name: ' + self.job_name, '    runs-on: ubuntu-24.04',
            '    timeout-minutes: 10', '    steps:', '      - name: Checkout exact head',
            '        uses: actions/checkout@' + self.checkout_action_sha, '        with:',
            '          ref: ${{ github.event.pull_request.head.sha }}',
            '          repository: ${{ github.repository }}', '          persist-credentials: false',
            '          fetch-depth: 1', '          submodules: false', '          lfs: false',
            '      - name: Bind exact source', '        shell: bash --noprofile --norc -e -o pipefail {0}',
            '        env:', '          LOOPN_HEAD: ${{ github.event.pull_request.head.sha }}',
            '        run: |', '          test "$(/usr/bin/git rev-parse HEAD)" = "$LOOPN_HEAD"',
            '          test -z "$(/usr/bin/git status --porcelain --untracked-files=all)"',
            '      - name: Prepare pinned image', '        shell: bash --noprofile --norc -e -o pipefail {0}',
            '        run: |', '          /usr/bin/docker pull ' + shlex.quote(self.image_ref),
            '          test "$(/usr/bin/docker image inspect --format \'{{.Id}}\' ' + shlex.quote(self.image_ref) + ')" = ' + shlex.quote(self.image_id)]
        for index, command in enumerate(self.commands):
            args = ('/usr/bin/docker', 'run', '--rm', '--pull=never', '--network=none', '--read-only',
                '--cap-drop=ALL', '--security-opt=no-new-privileges', '--user=65532:65532',
                '--memory=536870912', '--memory-swap=536870912', '--pids-limit=128', '--cpus=1',
                '--workdir=/work', '--env=HOME=/work', '--env=PATH=/usr/bin:/bin', '--env=TMPDIR=/tmp',
                '--env=LANG=C.UTF-8', '--tmpfs=/work:rw,exec,nosuid,nodev,size=268435456,uid=65532,gid=65532,mode=700',
                '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16777216,uid=65532,gid=65532,mode=700',
                '--entrypoint=' + command[0])
            literal = shlex.join(args)
            # Only the trusted GitHub workspace variable is shell-expanded.
            literal += ' --mount "type=bind,src=$GITHUB_WORKSPACE,dst=/source,readonly" '
            literal += shlex.join((self.image_id, *command[1:]))
            lines.extend(['      - name: Verify command ' + str(index + 1),
                '        shell: bash --noprofile --norc -e -o pipefail {0}', '        run: |', '          ' + literal])
        return ('\n'.join(lines) + '\n').encode()

    @property
    def identity(self):
        return fingerprint({'schema': 'loopn.checkout-contract.v1', **self.__dict__,
                            'workflow_blob': git_hash('blob', self.workflow), 'checkout': 'head'})

    def require_profile(self, profile):
        rules = profile.ci.required
        if (profile.checkout_contract_digest != self.identity or len(rules) != 1
                or rules[0].workflow_path != self.workflow_path
                or rules[0].workflow_blob_sha != git_hash('blob', self.workflow)
                or rules[0].name != self.job_name or rules[0].event != 'pull_request' or rules[0].checkout != 'head'
                or profile.verification.commands != self.commands or profile.verification.image_digest != self.image_id):
            raise CINotReady('checkout contract differs from the exact approved repository policy')


class ReviewedCheckoutObserver:
    def __init__(self, client, contract):
        if not isinstance(contract, CheckoutContract): raise BoundaryError('typed checkout contract required')
        contract.require_profile(client.profile)
        self.client, self.contract = client, contract

    def __call__(self, revision, run, workflow, jobs):
        if not self.client.simulated: require_native_execution()
        profile, contract = self.client.profile, self.contract
        contract.require_profile(profile)
        if (workflow != contract.workflow or revision.repository_id != profile.repository_id
                or run.get('head_sha') != revision.head_sha or run.get('event') != 'pull_request'
                or run.get('workflow_id') != profile.ci.required[0].workflow_id
                or run.get('status') != 'completed' or run.get('conclusion') != 'success'):
            raise CINotReady('reviewed workflow was not the successful current-head run')
        # PR workflow definitions can come from the merge ref. Requiring the
        # exact reviewed file on BOTH parents rules out a different base copy.
        data = self.client.read('/contents/' + contract.workflow_path + '?ref=' + revision.base_sha)
        try:
            if (not isinstance(data, dict) or data.get('type') != 'file' or data.get('path') != contract.workflow_path
                    or data.get('encoding') != 'base64' or data.get('sha') != profile.ci.required[0].workflow_blob_sha
                    or data.get('size') != len(contract.workflow) or not isinstance(data.get('content'), str)
                    or len(data['content']) > 100000): raise ValueError()
            raw = base64.b64decode(data['content'].replace('\n', '').replace('\r', ''), validate=True)
            if raw != contract.workflow: raise ValueError()
        except (ValueError, TypeError, UnicodeError):
            raise CINotReady('base workflow is not the exact reviewed checkout contract') from None
        if len(jobs) != 1 or jobs[0].get('name') != contract.job_name:
            raise CINotReady('native checkout contract requires one complete verifier job')
        steps = jobs[0].get('steps')
        if not isinstance(steps, list) or len(steps) > 30:
            raise CINotReady('trusted job step observations are missing or unbounded')
        # Runner setup/post-action steps may surround this fixed sequence. No
        # other user step exists in the exact workflow bytes. Every required
        # step must have completed successfully with a unique sequence number.
        selected = [s for s in steps if isinstance(s, dict) and s.get('name') in contract.steps]
        if (tuple(s.get('name') for s in selected) != contract.steps
                or any(s.get('status') != 'completed' or s.get('conclusion') != 'success'
                       or type(s.get('number')) is not int or s['number'] <= 0 for s in selected)
                or [s['number'] for s in selected] != sorted({s['number'] for s in selected})):
            raise CINotReady('reviewed checkout/image/test steps did not complete in order')
        return CheckoutEvidence(profile.identity, run['id'], run['run_attempt'],
            profile.ci.required[0].workflow_blob_sha, revision.head_sha, (), self.client.simulated)
