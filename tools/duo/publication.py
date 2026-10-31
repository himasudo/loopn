"""Automatic GitHub branch + PR publication for completed Duo jobs and goals (never merges).

Authority comes ONLY from an operator-owned standing policy file (default
~/.config/loopn-duo/publish-policy.json, or $LOOPN_DUO_PUBLISH_POLICY):

    {"schema": "loopn.duo-publish-policy.v1",
     "repositories": [{"repo": "owner/name", "base": "main", "source": "/abs/checkout",
                       "token_file": "/abs/owner-only-token", "auto": true}]}

Optional per entry: "kind" ("feature" | "milestone"), "allow_scripted_agents" (fixture/test agents
may count as implementer/reviewer; default false), "allow_direct_development" (trusted direct
publishing; default false). Any "merge" setting is rejected: Duo never merges.

A job/goal is bound to an entry when it is CREATED (clean git source), and
the policy digest is recorded.  At publication time the policy must be unchanged, the job/goal must
carry Duo's own passing-test and independent-approval evidence for one exact tree, and the publisher
must reconcile onto the remote base without changing that tree.  Only then is an Authorization minted
for exactly (repo, base, branch, candidate commit) with merge disabled.  Publisher state is durable
and every retry re-reads remote state, so interrupted publication never duplicates branches or PRs.
Direct mode has NO same-UID credential isolation: agents can read/change the policy and token.
The digest and checks detect ordinary drift; they are not a boundary against a malicious same-UID agent.
"""
import datetime as dt
import hashlib
import json
import os
import re
import stat
from pathlib import Path

from . import publisher as pb
from . import execution as ex

POLICY_SCHEMA = 'loopn.duo-publish-policy.v1'
DEFAULT_POLICY = Path.home() / '.config/loopn-duo/publish-policy.json'
ENTRY_KEYS = {'repo', 'base', 'source', 'token_file', 'auto', 'kind', 'allow_scripted_agents',
              'allow_direct_development'}
_REPO = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
_BRANCH = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_./-]*$')

# publication outcomes
PR_OPEN, RETRYABLE, NEEDS_HUMAN, REFUSED = 'PR_OPEN', 'RETRYABLE', 'NEEDS_HUMAN', 'REFUSED'


class PolicyError(Exception):
    """The publishing policy is missing, unsafe, malformed, or does not authorize this request."""


def policy_path():
    return Path(os.environ.get('LOOPN_DUO_PUBLISH_POLICY') or DEFAULT_POLICY)


def _owner_only_chain(path, what, *, secret=False):
    """Regular file, not a symlink, owned by the operator; it and its directories not writable by others."""
    p = Path(path)
    if not p.is_absolute():
        raise PolicyError(f'{what} must be an absolute path')
    try:
        st = p.lstat()
    except OSError:
        raise PolicyError(f'{what} not found: {p}')
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        raise PolicyError(f'{what} must be a regular file owned by the operator (no symlink): {p}')
    if st.st_mode & (0o077 if secret else 0o022):
        raise PolicyError(f'{what} has unsafe permissions {oct(st.st_mode & 0o777)}: {p}')
    for d in p.parents:
        ds = d.lstat()
        if stat.S_ISLNK(ds.st_mode) or ds.st_uid not in (0, os.getuid()) or (
                ds.st_mode & 0o022 and not ds.st_mode & stat.S_ISVTX):
            raise PolicyError(f'{what} directory {d} is replaceable by another account')
    return p


def load_policy(path=None):
    """(policy dict, sha256 of its bytes).  Strict: unknown keys and any merge setting are errors."""
    p = _owner_only_chain(path or policy_path(), 'publishing policy')
    raw = p.read_bytes()
    try:
        data = json.loads(raw)
    except ValueError:
        raise PolicyError(f'publishing policy is not valid JSON: {p}')
    if not isinstance(data, dict) or data.get('schema') != POLICY_SCHEMA or set(data) != {'schema', 'repositories'}:
        raise PolicyError(f'publishing policy must be {{"schema": "{POLICY_SCHEMA}", "repositories": [...]}}')
    entries = data['repositories']
    if not isinstance(entries, list):
        raise PolicyError('policy "repositories" must be a list')
    seen = set()
    for e in entries:
        if not isinstance(e, dict):
            raise PolicyError('policy entries must be objects')
        if any('merge' in str(k).lower() for k in e):
            raise PolicyError('automatic merge is never permitted; remove the merge setting from the policy')
        extra = set(e) - ENTRY_KEYS
        if extra:
            raise PolicyError(f'unknown policy setting {sorted(extra)[0]!r}')
        if not {'repo', 'base', 'source', 'token_file'} <= set(e):
            raise PolicyError('policy entries need repo, base, source and token_file')
        if not isinstance(e['repo'], str) or not _REPO.match(e['repo']) or '..' in e['repo']:
            raise PolicyError(f'invalid repository {e["repo"]!r}')
        if not isinstance(e['base'], str) or not _BRANCH.match(e['base']) or '..' in e['base']:
            raise PolicyError(f'invalid base branch {e["base"]!r}')
        for k in ('source', 'token_file'):
            if not isinstance(e[k], str) or not os.path.isabs(e[k]):
                raise PolicyError(f'policy {k} must be an absolute path')
        for k in ('auto', 'allow_scripted_agents', 'allow_direct_development'):
            if k in e and not isinstance(e[k], bool):
                raise PolicyError(f'policy {k} must be true or false')
        if e.get('kind', 'feature') not in ('feature', 'milestone'):
            raise PolicyError('policy kind must be feature or milestone')
        key = str(Path(e['source']).resolve())
        if key in seen:
            raise PolicyError(f'more than one policy entry for source {key}')
        seen.add(key)
    return data, hashlib.sha256(raw).hexdigest()


def _entry_for(policy, source, repo=None):
    src = str(Path(source).resolve())
    for e in policy['repositories']:
        if str(Path(e['source']).resolve()) == src and (repo is None or e['repo'] == repo):
            return e
    return None


def _outside(path, roots, what):
    p = Path(path).resolve()
    for r in roots:
        r = Path(r).resolve()
        if p == r or p.is_relative_to(r):
            raise PolicyError(f'{what} lies inside {r}, which agents or jobs can reach')


def resolve_binding(source, *, requested=None, disable=False, sandbox=None, grants=(), jobs_root=None,
                    path=None, execution_mode=None):
    """Binding recorded in a job/goal spec at creation, or None (publication not configured).

    requested: explicit repository ("owner/name") that must be covered by the policy; without it an
    entry with "auto": true for this source binds automatically. Direct additionally requires the
    explicit operator allow_direct_development policy opt-in. No policy is ever created here.
    """
    try:
        sandbox = ex.select(sandbox, execution_mode)
    except ValueError as exc:
        raise PolicyError(str(exc)) from exc
    if disable:
        if requested:
            raise PolicyError('--publish and --no-publish are mutually exclusive')
        return None
    pp = Path(path or policy_path())
    if not requested and not os.path.lexists(pp):
        return None
    policy, digest = load_policy(pp)
    entry = _entry_for(policy, source, requested)
    if entry is None:
        if requested:
            raise PolicyError(f'publishing policy {pp} has no entry for {requested} with source {Path(source).resolve()}')
        return None
    if not requested and not entry.get('auto'):
        return None
    if not sandbox:
        if execution_mode != 'direct' or entry.get('allow_direct_development') is not True:
            raise PolicyError('publication requires the OS sandbox or explicit direct mode with '
                              'operator policy allow_direct_development: true')
    _owner_only_chain(entry['token_file'], 'GitHub token file', secret=True)
    reach = [*grants, source] + ([jobs_root] if jobs_root else [])
    _outside(pp, reach, 'publishing policy')
    _outside(entry['token_file'], reach, 'GitHub token file')
    head = pb.run_git(source, 'rev-parse', '--verify', 'HEAD^{commit}', check=False)
    dirty = pb.run_git(source, 'status', '--porcelain', '--untracked-files=all', check=False)
    if head.returncode or dirty.returncode or dirty.stdout.strip():
        raise PolicyError('publication requires a clean git checkout as the source (the reviewed baseline must be '
                          'exactly a committed revision)')
    return {'repo': entry['repo'], 'base': entry['base'], 'kind': entry.get('kind', 'feature'),
            'policy_path': str(pp), 'policy_sha256': digest, 'source': str(Path(source).resolve()),
            'source_head': head.stdout.decode().strip(), 'requested': bool(requested),
            'execution_mode': execution_mode or ('sandboxed' if sandbox else None),
            'allow_direct_development': execution_mode == 'direct' and entry.get('allow_direct_development') is True}


def check_execution(binding, spec, entry=None):
    """Creation consent and the current policy must BOTH authorize the persisted execution profile."""
    ex.check(spec)
    direct = spec.get('execution_mode') == 'direct'
    bound_mode = binding.get('execution_mode', 'sandboxed')
    if direct:
        if bound_mode != 'direct' or binding.get('allow_direct_development') is not True:
            raise PolicyError('direct publication consent was not bound at creation')
        if entry is None:
            entry = _current_entry(binding)
        if entry.get('allow_direct_development') is not True:
            raise PolicyError('current operator policy does not allow_direct_development')
    elif not spec.get('sandbox') or bound_mode != 'sandboxed':
        raise PolicyError('publication requires a sandboxed job/goal or explicitly consented direct mode')


def check_creation(binding, source, sandbox, execution_mode):
    check_execution(binding, {'sandbox': sandbox, 'execution_mode': execution_mode}, _current_entry(binding))
    if binding.get('source') != str(Path(source).resolve()):
        raise PolicyError('publication binding was made for a different source')
    head = pb._out(source, 'rev-parse', 'HEAD^{commit}')
    if head != binding['source_head'] or pb._out(source, 'status', '--porcelain', '--untracked-files=all'):
        raise PolicyError('publication requires the clean committed baseline bound at creation')


def _baseline_tree(binding, tree):
    if pb._out(binding['source'], 'rev-parse', f'{binding["source_head"]}^{{tree}}') != tree:
        raise PolicyError('baseline tree differs from the committed source bound at creation')


def _current_entry(binding):
    """Re-validate the standing policy at publication time; it must be byte-identical to the bound one."""
    policy, digest = load_policy(binding['policy_path'])
    if digest != binding['policy_sha256']:
        raise PolicyError('publishing policy changed since this work was created; publication refused '
                          '(create the job/goal again under the current policy)')
    entry = _entry_for(policy, binding['source'], binding['repo'])
    if entry is None or entry['base'] != binding['base'] or entry.get('kind', 'feature') != binding['kind']:
        raise PolicyError('binding is not covered by the publishing policy')
    _owner_only_chain(entry['token_file'], 'GitHub token file', secret=True)
    return entry


def make_transport(entry):
    """Real GitHub transport; the token is read from the owner-only file only inside an operation."""
    from .github_transport import GitHubTransport
    token_file = entry['token_file']

    def token():
        _owner_only_chain(token_file, 'GitHub token file', secret=True)
        return Path(token_file).read_text().strip()
    return GitHubTransport(token)


def _scripted(kind):
    return kind not in ('claude', 'codex')


def _check_agents(spec, entry):
    impl, rev = (spec.get('implementer') or {}).get('kind'), (spec.get('reviewer') or {}).get('kind')
    if (_scripted(impl) or _scripted(rev)) and not entry.get('allow_scripted_agents'):
        raise PolicyError('scripted agents are not accepted as implementer/reviewer by the publishing policy')
    if not _scripted(rev) and rev == impl:
        raise PolicyError('review is not independent: implementer and reviewer are the same agent')
    if not entry.get('allow_scripted_agents'):
        from . import agents as ag
        fixed = {'claude': ag.CLAUDE_BIN, 'codex': ag.CODEX_BIN}
        for role in ('implementer', 'reviewer'):
            agent = spec.get(role) or {}
            if agent.get('binary') and Path(agent['binary']).resolve() != fixed[agent['kind']].resolve():
                raise PolicyError('custom agent executable cannot establish independent model approval; '
                                  'scripted executables require policy allow_scripted_agents: true')
    return rev


def job_material(job):
    """(private_repo, Accepted, reviewed tree, test commands, title) from a READY job's own state."""
    from . import agents as ag
    from . import supervisor as sv
    st, spec = job.load_state(), job.spec
    ex.check(spec, st)
    if spec.get('publish'):
        _baseline_tree(spec['publish'], st['baseline_tree'])
    if st['status'] != sv.READY:
        raise PolicyError(f'job is {st["status"]}, not {sv.READY}')
    rd = st['rounds'][-1]
    tree = rd['implement']['tree']
    review_file = Path(rd['review']['file'])
    commands = rd['tests'].get('commands') or []
    if (rd.get('outcome') != 'approved' or not rd['tests'].get('passed') or not commands
            or any(c.get('exit') != 0 or c.get('timed_out') for c in commands)
            or rd['tests'].get('tree') != tree
            or rd['review'].get('reviewed_tree') != tree or sv.sha256_file(review_file) != rd['review']['sha256']
            or not ag.is_approved(json.loads(review_file.read_text()))):
        raise PolicyError('job has no passing-tests + independent-approval evidence for its final tree')
    private = job.root / 'impl.git'
    head = rd['implement']['end_head']
    if pb._out(private, 'rev-parse', f'{head}^{{tree}}') != tree:
        raise PolicyError(f'recorded final commit {head} does not carry the reviewed tree {tree}')
    acc = pb.Accepted(st['baseline_commit'], head, pb.source_changes(private, st['baseline_commit'], head),
                      summary=spec['task'].strip()[:1500],
                      notes=[f'Duo job {job.root.name}: {len(st["rounds"])} round(s); tests and independent '
                             'review passed on this exact tree; human review still required'])
    commands = [' '.join(c) for c in spec['test_commands']]
    return private, acc, tree, commands, _title(spec['task'])


def goal_material(goal, st):
    """(private_repo, Accepted, tree, commands, title) from a goal whose tasks are all integrated."""
    from . import pipeline as pl
    spec = goal.spec
    ex.check(spec, st)
    _baseline_tree(spec['publish'], spec['baseline_tree'])
    tasks = st['tasks']
    if not tasks or any(t['status'] != pl.DONE for t in tasks):
        raise PolicyError('goal tasks are not all integrated')
    for t in tasks:
        integ = t.get('integration') or {}
        if integ.get('mode') != 'exact' or not (integ.get('validated') or {}).get('tree'):
            raise PolicyError(f'task {t["id"]} was not integrated exactly as reviewed (mode {integ.get("mode")})')
        # Re-read each child's actual approval and test evidence, including on publication recovery.
        from . import supervisor as sv
        child = sv.Job(t['job']['path'])
        child_spec = child.spec
        if ex.mode(child_spec) != ex.mode(spec) or child_spec.get('sandbox') != spec.get('sandbox'):
            raise PolicyError('child job execution mode differs from the goal')
        _check_agents(child_spec, _current_entry(spec['publish']))
        _, _, reviewed, _, _ = job_material(child)
        if reviewed != integ['validated']['tree']:
            raise PolicyError(f'task {t["id"]} integration differs from its independently reviewed tree')
    repo = goal.repo.gd
    head = st['branch_head']
    tree = goal.repo.text('rev-parse', f'{head}^{{tree}}')
    if tasks[-1]['integration']['validated']['tree'] != tree or tasks[-1].get('commit') != head:
        raise PolicyError('integration branch head is not the last validated, reviewed tree')
    acc = pb.Accepted(spec['baseline_commit'], head, pb.source_changes(repo, spec['baseline_commit'], head),
                      summary=spec['goal'][:1500],
                      notes=[f'Duo goal {goal.root.name}: {len(tasks)} task(s), each independently reviewed and '
                             'integrated exactly; combined regression tests passed; human review still required'])
    commands = [' '.join(c) for c in spec.get('regression_commands') or []]
    for t in tasks:
        commands += [' '.join(c) for c in t['acceptance_tests'] if ' '.join(c) not in commands]
    return repo, acc, tree, commands, _title(spec['goal'])


def _title(text):
    first = next((l.strip() for l in text.strip().splitlines() if l.strip()), 'Duo change')
    return first[:72].rstrip()


def publish(root, binding, spec, material, record, save, event, *, transport=None):
    """Run (or resume) the publication transaction.  Returns the updated record (never raises for
    expected outcomes).  `record`/`save` persist the summary in the job/goal state first."""
    record.update(status='IN_PROGRESS', at=pb_now(), error=None)
    save()
    try:
        entry = _current_entry(binding)
        reviewer = _check_agents(spec, entry)
        check_execution(binding, spec, entry)
        check_creation(binding, binding['source'], spec.get('sandbox'), spec.get('execution_mode'))
        private, acc, tree, commands, title = material()
        if spec.get('execution_mode') == 'direct':
            acc.notes += [ex.DIRECT_LABEL, ex.DIRECT_CAVEAT]
        ev = pb.Evidence({'revision': tree, 'passed': True, 'commands': commands},
                         {'revision': tree, 'approved': True, 'independent': True, 'reviewer': reviewer})
        t = transport or make_transport(entry)
        pdir = Path(root) / 'publish'
        pdir.mkdir(mode=0o700, exist_ok=True)
        work = pdir / 'work.git'
        if not (work / 'HEAD').exists():
            pb.run_git(pdir, 'init', '-q', '--bare', str(work))
        pub = pb.Publisher(t, pdir / 'state.json', binding['repo'], binding['base'], kind=binding['kind'])
        prior = pub.state.load()
        if prior and prior['phase'] == 'pr_open':
            if prior['tree'] != tree:
                raise pb.CandidateChanged('publication recovery tree differs from current approved tree')
            pr = pub._find_pr(prior['branch'], prior['candidate'])     # already open: verify, never redo
            if pr is not None:
                record.update(status=PR_OPEN, phase='pr_open', branch=prior['branch'], candidate=prior['candidate'],
                              pr_number=pr['number'], tree=prior['tree'], base_sha=prior['base_sha'])
                save()
                return record
        commit, ctree, base_sha = pub.prepare(private, work, acc, ev, title)   # evidence checked on exact tree
        branch = f'duo/{binding["kind"]}/{pb.slug(title)}-{ctree[:12]}'
        pub.auth = pb.Authorization(True, binding['repo'], binding['base'], branch, commit,
                                    allow_push=True, allow_pr=True, allow_merge=False)
        event('publication_authorized', repo=binding['repo'], base=binding['base'], branch=branch, commit=commit,
              tree=ctree, policy_sha256=binding['policy_sha256'], merge=False,
              execution_mode=ex.mode(spec), execution_label=ex.label(spec))
        state = pub.publish(private, work, acc, ev, title, merge=False)
        record.update(status=PR_OPEN if state['phase'] == 'pr_open' else RETRYABLE, phase=state['phase'],
                      branch=state['branch'], candidate=state['candidate'], tree=state['tree'],
                      base_sha=state['base_sha'], pr_number=state.get('pr_number'))
    except (PolicyError, ValueError, pb.NotAuthorized, pb.StateError, pb.CandidateChanged) as exc:
        record.update(status=REFUSED, error=f'{type(exc).__name__}: {exc}')
    except (pb.MissingEvidence, pb.ConflictError, pb.UnexpectedChange) as exc:
        record.update(status=NEEDS_HUMAN, error=f'{type(exc).__name__}: {exc}')
    except (pb.Blocked, pb.StaleBaseline) as exc:
        record.update(status=RETRYABLE, error=f'{type(exc).__name__}: {exc}')
    except pb.PublishError as exc:
        record.update(status=RETRYABLE, error=f'{type(exc).__name__}: {exc}')
    record['at'] = pb_now()
    save()
    event('publication', **{k: record.get(k) for k in ('status', 'branch', 'candidate', 'pr_number', 'error')})
    return record


def pb_now():
    return dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


# ---------------------------------------------------------------- lifecycle entry points

def publish_job(job, *, transport=None):
    """Publish a READY job if (and only if) it was bound to the standing policy at creation."""
    st, spec = job.load_state(), job.spec
    binding = spec.get('publish')
    if not binding:
        return None
    rec = dict(st.get('publication') or {}, repo=binding['repo'], base=binding['base'])

    def save():
        cur = job.load_state()
        cur['publication'] = rec
        job.save_state(cur)
    return publish(job.root, binding, spec, lambda: job_material(job), rec, save, job.event, transport=transport)


def publish_goal(goal, st, save_state, *, transport=None):
    """Publish a completed goal's integration branch if it was bound to the policy at creation."""
    spec = goal.spec
    binding = spec.get('publish')
    if not binding:
        return None
    rec = st.setdefault('publication', {})
    rec.update(repo=binding['repo'], base=binding['base'])
    return publish(goal.root, binding, spec, lambda: goal_material(goal, st), rec, save_state, goal.event,
                   transport=transport)
