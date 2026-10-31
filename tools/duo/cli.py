"""loopn-duo command line: submit | status | resume | report | list, plus the goal-level pipeline:
goal start | status | resume | report | list, and verify-sandbox-tests.  (`run` / `goal run` are internal.)"""
import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from . import agents as ag
from . import execution as ex
from . import pipeline as pl
from . import sandbox as sb
from . import supervisor as sv

REPO = Path(__file__).resolve().parents[2]


def jobs_root(args):
    return Path(args.jobs_root or os.environ.get('LOOPN_DUO_JOBS') or sv.DEFAULT_JOBS_ROOT)


def add_common(p):
    p.add_argument('--jobs-root', help='default: $LOOPN_DUO_JOBS or ~/loopn-development/duo-jobs')


def add_publish_args(p):
    g = p.add_mutually_exclusive_group()
    g.add_argument('--publish', metavar='OWNER/REPO',
                   help='open a branch + PR on completion; must be covered by the operator publishing policy '
                        '($LOOPN_DUO_PUBLISH_POLICY or ~/.config/loopn-duo/publish-policy.json). Entries with '
                        '"auto": true apply without this flag. Duo never merges.')
    g.add_argument('--no-publish', action='store_true', help='do not publish even if the policy says auto')


def add_execution_args(p):
    p.add_argument('--execution-mode', choices=ex.MODES, default='sandboxed',
                   help='sandboxed (default), or direct: UNSANDBOXED / TRUSTED DEVELOPMENT, '
                        'normal non-root VM user, unrestricted tools, shell, filesystem and network; '
                        'agents can access same-UID credentials. Bound at creation; resume preserves it.')


def add_research_args(p):
    g = p.add_argument_group('web research (default: all off; ordinary local changes need none)')
    g.add_argument('--claude-web-search', action='store_true', help='allow the Claude implementer to use WebSearch')
    g.add_argument('--claude-web-fetch', action='store_true', help='allow the Claude implementer to use WebFetch')
    g.add_argument('--codex-search', choices=ag.CODEX_SEARCH_MODES, default='disabled',
                   help='Codex planner/reviewer web search mode (default: disabled)')


def research_from_args(a):
    return dict(claude_web_search=bool(a.claude_web_search), claude_web_fetch=bool(a.claude_web_fetch),
                codex_search=a.codex_search)


def cmd_research_check(a):
    """Separately invoked availability diagnostic.  Without --probe nothing is sent to a model and the
    result can never be 'available'; --probe makes one real request per agent (explicit, billable)."""
    research = research_from_args(a)
    kinds = [k for k, on in (('claude', a.claude), ('codex', a.codex)) if on] or ['claude', 'codex']
    reports = [ag.research_diagnostic(k, research, probe=a.probe, timeout=a.timeout) for k in kinds]
    if a.json:
        print(json.dumps(reports, indent=2))
    else:
        for r in reports:
            print(f'{r["agent"]}: {r["status"].upper()}  configured={r["configured"]} '
                  f'cli_capable={r["cli_capable"]} used={r["used"] or "not attempted"}')
            print(f'  {r["reason"]}')
    return 0 if all(r['status'] == 'available' for r in reports) else 5


def detach(job):
    with open(job.root / 'supervisor.log', 'ab') as log:
        p = subprocess.Popen([sys.executable, '-I', '-B', str(REPO / 'bin/loopn-duo'), 'run', str(job.root)],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                             cwd=str(job.root))
    print(f'detached pid {p.pid}; follow with: loopn-duo status {job.root.name}')
    return p


def cmd_submit(a):
    if bool(a.task) == bool(a.task_file):
        raise sv.JobError('give exactly one of --task / --task-file')
    task = a.task or Path(a.task_file).read_text()
    impl = {'kind': 'command', 'argv': shlex.split(a.implementer_cmd)} if a.implementer_cmd else {'kind': 'claude'}
    rev = {'kind': 'command', 'argv': shlex.split(a.reviewer_cmd)} if a.reviewer_cmd else {'kind': 'codex'}
    tests = [shlex.split(t) for t in a.test_cmd]
    # Invalid requests fail identically with or without a login; authentication is still checked
    # below, before any job is created or agent runs.
    sv.validate_submission(task, tests, allow_no_tests=a.allow_no_tests, max_rounds=a.rounds,
                           max_minutes=a.minutes)
    binding = publish_binding(a, a.source, [*a.sandbox_ro, *a.sandbox_rw])
    if impl['kind'] == 'claude':
        ok, msg = ag.preflight_claude()
        if not ok:
            print(f'BLOCKED_AUTH: {msg}', file=sys.stderr)
            return 4
    if rev['kind'] == 'codex':
        ok, msg = ag.preflight_codex()
        if not ok:
            print(f'BLOCKED_AUTH: {msg}', file=sys.stderr)
            return 4
    research = research_from_args(a)
    job = sv.create_job(jobs_root(a), task, a.source, test_commands=tests, max_rounds=a.rounds,
                        max_minutes=a.minutes, implement_minutes=a.implement_minutes,
                        review_minutes=a.review_minutes, test_timeout_s=a.test_timeout,
                        retries=a.retries, retry_backoff_s=a.backoff, allow_no_tests=a.allow_no_tests,
                        protect=a.protect, allow_generated=a.allow_generated, implementer=impl, reviewer=rev,
                        sandbox_ro=a.sandbox_ro, sandbox_rw=a.sandbox_rw,
                        privileged_test_commands=[shlex.split(c) for c in a.privileged_test_cmd],
                        privileged_authorization=a.authorize_privileged, research=research, publish=binding,
                        execution_mode=a.execution_mode)
    print(f'job: {job.root.name}\npath: {job.root}\nreport: {job.report_md}')
    print(f'execution: {ex.label(job.spec)}')
    if binding:
        print(f'publication: bound to {binding["repo"]} (base {binding["base"]}) by the standing policy; '
              'a branch and PR are opened automatically once tests pass and review approves (never merged)')
    if a.detach:
        detach(job)
        return 0
    status = sv.run_job(job, log=lambda m: print(m, flush=True))
    print(f'report: {job.report_md}')
    return job_exit(job, status)


def publish_binding(a, source, grants=()):
    """Standing-policy binding for new work (None when publication is not configured)."""
    from . import publication
    return publication.resolve_binding(Path(source).resolve(), requested=a.publish, disable=a.no_publish,
                                       execution_mode=a.execution_mode,
                                       grants=[str(Path(g).resolve()) for g in grants],
                                       jobs_root=jobs_root(a))


def job_exit(job, status):
    pub = job.load_state().get('publication')
    if status == sv.READY and job.spec.get('publish') and (pub or {}).get('status') != 'PR_OPEN':
        return 4 if (pub or {}).get('status') == 'REFUSED' else 7
    return sv.EXIT_CODES.get(status, 3)


def cmd_publish(a):
    """Recovery: (re)run the idempotent publication of a READY, policy-bound job."""
    job = sv.find_job(jobs_root(a), a.job)
    rec = sv.publish_ready_job(job, log=lambda m: print(m, flush=True))
    print(json.dumps(rec, indent=2))
    return 0 if rec['status'] == 'PR_OPEN' else 4 if rec['status'] == 'REFUSED' else 7


def cmd_reviewer_service(a):
    """check: validate the operator config; selftest: model-free, credential-free Codex sandbox probe
    executed by the dedicated reviewer identity through the real service path."""
    import grp
    from . import reviewer_service as rs
    if a.action == 'render':
        if not a.out:
            raise rs.ServiceError('render requires --out DIR (a fresh directory)')
        info = rs.render_install(a.out, operator_group=a.operator_group or grp.getgrgid(os.getgid()).gr_name)
        print(json.dumps(info, indent=2))
        print('These digests identify the rendered bytes; they are not independent approval.\n'
              'Review source, runtime and units, record approved digests separately, then copy to private\n'
              'root-owned staging and verify the installer before executing it.\n'
              'See docs/DUO_REVIEWER_SERVICE.md for the exact provisioning and verification steps.')
        return 0
    cfg = rs.load_config()
    if cfg is None:
        print(f'reviewer service not configured ({rs.config_path()}); Codex reviews run prompt-only')
        return 1
    print(f'reviewer service: socket {cfg["socket"]}, reviewer uid {cfg["reviewer_uid"]}')
    rs.check_socket(cfg)
    if a.action == 'check':
        print('socket contract: ok (peer identity is verified on connect)')
        return 0
    result = rs.selftest(cfg)
    print(json.dumps(result, indent=2))
    return 0 if result['passed'] else 4


def cmd_serve(a):
    """Read-only JSON status service; runs until SIGINT/SIGTERM."""
    import signal
    import threading
    from . import status_api
    if not 0 <= a.port <= 65535:
        print('loopn-duo serve: --port must be 0-65535', file=sys.stderr)
        return 2
    try:
        server = status_api.make_server(jobs_root(a), a.host, a.port)
    except OSError as exc:
        print(f'loopn-duo serve: cannot bind {a.host}:{a.port}: {exc.strerror or "error"}', file=sys.stderr)
        return 1
    host, port = server.server_address[:2]
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    t = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
    t.start()
    if host not in ('127.0.0.1', '::1'):
        print('warning: listening on a non-loopback address; the API is unauthenticated', file=sys.stderr)
    print(f'serving read-only status on http://{host}:{port}/ (jobs root {jobs_root(a)})', flush=True)
    try:
        stop.wait()
    finally:
        server.shutdown()
        server.server_close()
        t.join()
    return 0


def cmd_publish_policy(a):
    from . import publication
    policy, digest = publication.load_policy(a.policy)
    print(f'policy: {a.policy or publication.policy_path()}  sha256 {digest}')
    for e in policy['repositories']:
        try:
            publication._owner_only_chain(e['token_file'], 'GitHub token file', secret=True)
            token = 'token file ok'
        except publication.PolicyError as exc:
            token = f'TOKEN FILE PROBLEM: {exc}'
        print(f'  {e["repo"]} <- {e["source"]}  base {e["base"]}  kind {e.get("kind", "feature")}  '
              f'{"automatic" if e.get("auto") else "on --publish only"}  merge: never  ({token})  '
              f'direct development: {"allowed" if e.get("allow_direct_development") else "denied (default)"}')
    return 0


def cmd_run(a):
    job = sv.find_job(jobs_root(a), a.job)
    return sv.EXIT_CODES.get(sv.run_job(job), 3)


def cmd_status(a):
    job = sv.find_job(jobs_root(a), a.job)
    s = sv.job_status(job)
    if a.json:
        print(json.dumps(s, indent=2))
        return 0
    print(f'{s["job"]}  {s["status"]}' + ('  [live]' if s['live'] else ''))
    if s['stop_reason']:
        print(f'  reason: {s["stop_reason"]}')
    pub = s.get('publication')
    if pub:
        print(f'  publication: {pub.get("status")} {pub.get("repo")} {pub.get("branch") or ""}'
              + (f' PR #{pub["pr_number"]}' if pub.get('pr_number') else '')
              + (f' ({pub["error"]})' if pub.get('error') else ''))
    print(f'  next: round {s["next"]["round"]} step {s["next"]["step"]}   '
          f'budget: {len(s["rounds"])}/{s["budget"]["max_rounds"]} rounds, '
          f'{s["active_minutes"]}/{s["budget"]["max_minutes"]} min')
    for r in s['rounds']:
        print(f'  round {r["round"]}: tests={r["tests"]} review={r["review"]} '
              f'findings={r["findings"]} outcome={r["outcome"]}')
    print(f'  execution: {s["execution_label"]}')
    print(f'  sandbox: {"OS sandbox (bwrap+landlock) for implementer and tests" if s.get("sandbox") else "OFF"}')
    if s['block_kind']:
        print(f'  block kind: {s["block_kind"]}')
    if s.get('guard_drift'):
        print(f'  guard drift: {s["guard_drift"]}  (recovery: loopn-duo accept-guard-drift {s["job"]})')
    if s['resume_blocked_by_agent'] and not s['live']:
        print(f'  RESUME BLOCKED: {s["resume_blocked_by_agent"]}')
    if s['guard_acceptances']:
        print(f'  integrity evidence downgraded: {s["guard_acceptances"]} guard-drift acceptance(s)')
    print(f'  report: {s["report"] or "(not yet written)"}')
    return 0


def cmd_resume(a):
    job = sv.find_job(jobs_root(a), a.job)
    if a.detach:
        st = job.load_state()
        if job.is_live():
            raise sv.JobError('already running')
        if a.add_rounds or a.add_minutes:
            st['budget']['max_rounds'] += a.add_rounds
            st['budget']['max_minutes'] += a.add_minutes
            job.save_state(st)
            job.event('budget_extended', add_rounds=a.add_rounds, add_minutes=a.add_minutes)
        detach(job)
        return 0
    status = sv.resume_job(job, add_rounds=a.add_rounds, add_minutes=a.add_minutes,
                           log=lambda m: print(m, flush=True))
    print(f'report: {job.report_md}')
    return sv.EXIT_CODES.get(status, 3)


def cmd_accept(a):
    job = sv.find_job(jobs_root(a), a.job)
    res = sv.accept_guard_drift(job, reason=a.reason, confirm=a.confirm)
    for path, d in res['drift'].items():
        print(f'  drift: {path}\n    baseline {d["baseline"]}\n    current  {d["current"]}')
    if res.get('accepted'):
        print('drift accepted and recorded; the report now flags downgraded integrity evidence. '
              f'Resume with: loopn-duo resume {job.root.name}')
    else:
        print(f'NOT accepted. Review the drift above, then re-run with --confirm {res["token"]} --reason "<why this is safe>"')
    return 0


def cmd_report(a):
    job = sv.find_job(jobs_root(a), a.job)
    if not job.report_md.exists():
        sv.write_report(job, job.load_state(), job.spec)
    print(job.report_md)
    if a.print:
        print(job.report_md.read_text())
    return 0


def cmd_list(a):
    for p in sorted(jobs_root(a).glob('duo-*')):
        if (p / 'job.json').is_file():
            print(f'{p.name}  {sv.job_status(sv.Job(p))["status"]}')
    return 0


def detach_goal(goal, add_plans=0, add_tasks=0):
    argv = [sys.executable, '-I', '-B', str(REPO / 'bin/loopn-duo'), 'goal', 'run', str(goal.root)]
    if add_plans:
        argv += ['--add-plans', str(add_plans)]
    if add_tasks:
        argv += ['--add-tasks', str(add_tasks)]
    with open(goal.root / 'pipeline.log', 'ab') as log:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                             cwd=str(goal.root))
    print(f'detached pid {p.pid}; follow with: loopn-duo goal status {goal.root.name}')
    return p


def agent_spec(cmd, kind):
    return {'kind': 'command', 'argv': shlex.split(cmd)} if cmd else {'kind': kind}


def cmd_goal_start(a):
    if bool(a.goal) == bool(a.goal_file):
        raise pl.GoalError('give exactly one of --goal / --goal-file')
    text = a.goal or Path(a.goal_file).read_text()
    impl = agent_spec(a.implementer_cmd, 'claude')
    rev = agent_spec(a.reviewer_cmd, 'codex')
    pln = agent_spec(a.planner_cmd, 'codex')
    for spec, pre in ((impl, ag.preflight_claude), (rev, ag.preflight_codex), (pln, ag.preflight_codex)):
        if spec['kind'] != 'command':
            ok, msg = pre()
            if not ok:
                print(f'BLOCKED_AUTH: {msg}', file=sys.stderr)
                return 4
    binding = publish_binding(a, a.source, [*a.sandbox_ro, *a.sandbox_rw])
    goal = pl.create_goal(jobs_root(a), text, a.source, baseline_ref=a.baseline_ref,
                          expect_baseline_tree=a.expect_baseline_tree, regression_commands=a.regression_cmd,
                          imports=a.import_job, max_plans=a.max_plans, max_tasks=a.max_tasks, retries=a.retries,
                          retry_backoff_s=a.backoff, implementer=impl, reviewer=rev, planner=pln,
                          allow_clean_apply=a.allow_clean_apply, task_max_rounds=a.task_max_rounds,
                          task_max_minutes=a.task_max_minutes, research=research_from_args(a), publish=binding,
                          sandbox_ro=a.sandbox_ro, sandbox_rw=a.sandbox_rw, execution_mode=a.execution_mode)
    print(f'goal: {goal.root.name}\npath: {goal.root}\nbranch: {goal.load_state()["branch"]}')
    print(f'execution: {ex.label(goal.spec)}')
    if binding:
        print(f'publication: bound to {binding["repo"]} (base {binding["base"]}); a PR is opened automatically '
              'when the goal completes (never merged)')
    if a.detach:
        detach_goal(goal)
        return 0
    status = pl.run_goal(goal, log=lambda m: print(m, flush=True))
    print(f'report: {goal.report_md}')
    return pl.EXIT_CODES.get(status, 3)


def cmd_goal_run(a):
    return pl.EXIT_CODES.get(pl.run_goal(pl.find_goal(jobs_root(a), a.goal), add_plans=a.add_plans,
                                         add_tasks=a.add_tasks), 3)


def cmd_goal_resume(a):
    goal = pl.find_goal(jobs_root(a), a.goal)
    if goal.is_live():
        raise pl.GoalError(f'{goal.root.name} is already running')
    st = goal.load_state()
    if st['status'] not in pl.RESUMABLE:
        raise pl.GoalError(f'goal status {st["status"]} is not resumable')
    if a.add_plans < 0 or a.add_tasks < 0:
        raise pl.GoalError('--add-plans/--add-tasks must not be negative')
    if a.detach:
        detach_goal(goal, a.add_plans, a.add_tasks)
        return 0
    status = pl.run_goal(goal, log=lambda m: print(m, flush=True), add_plans=a.add_plans, add_tasks=a.add_tasks)
    print(f'report: {goal.report_md}')
    return pl.EXIT_CODES.get(status, 3)


def cmd_goal_status(a):
    s = pl.goal_status(pl.find_goal(jobs_root(a), a.goal))
    if a.json:
        print(json.dumps(s, indent=2))
        return 0
    print(f'{s["goal"]}  {s["status"]}' + ('  [live]' if s['live'] else ''))
    print(f'  execution: {s["execution_label"]}')
    if s['stop_reason']:
        print(f'  reason: {s["stop_reason"]}')
    if s['paused_provider']:
        print(f'  PAUSED_QUOTA: {s["paused_provider"]} subscription exhausted')
    pub = s.get('publication')
    if pub:
        print(f'  publication: {pub.get("status")} {pub.get("repo")} {pub.get("branch") or ""}'
              + (f' PR #{pub["pr_number"]}' if pub.get('pr_number') else '')
              + (f' ({pub["error"]})' if pub.get('error') else ''))
    print(f'  branch: {s["branch"]} @ {s["branch_head"][:12]}   plans {s["plans"]}/{s["max_plans"]}   '
          f'tasks {len(s["tasks"])}/{s["max_tasks"]}   per-task cap {s["task_limits"]["max_rounds"]} rounds, '
          f'{s["task_limits"]["max_minutes"]} min')
    for t in s['tasks']:
        extra = f' waiting on {",".join(t["waiting_on"])}' if t['waiting_on'] and t['status'] == 'PENDING' else ''
        extra += f' commit {t["commit"][:12]}' if t['commit'] else ''
        extra += f' BLOCKED({t["block"]["kind"]})' if t['block'] else ''
        print(f'  task {t["id"]}: {t["status"]}{extra}')
    return 0


def cmd_goal_report(a):
    goal = pl.find_goal(jobs_root(a), a.goal)
    pl.write_goal_report(goal)
    print(goal.report_md)
    if a.print:
        print(goal.report_md.read_text())
    return 0


def cmd_goal_list(a):
    for name, status in pl.list_goals(jobs_root(a)):
        print(f'{name}  {status}')
    return 0


def cmd_verify_sandbox_tests(a):
    """Run the supervisor's own bubblewrap tests DIRECTLY on the host (they cannot run nested inside a duo
    test sandbox, where they would all be skipped).  Strict: any skip, failure or missing sandbox fails."""
    src = Path(a.source).resolve()
    rec = {'schema': 'loopn.duo-sandbox-verification.v1', 'at': sv.now(), 'source': str(src),
           'command': ['python3', '-m', 'unittest', '-v', 'tests.test_duo_sandbox'], 'passed': False,
           'independent_validation': False}
    files = sorted(p for d in ('tools/duo', 'tests') for p in (src / d).rglob('*.py') if '__pycache__' not in p.parts)
    rec['files_sha256'] = hashlib.sha256(b''.join(
        str(p.relative_to(src)).encode() + b'\0' + hashlib.sha256(p.read_bytes()).digest() for p in files)).hexdigest()
    if os.environ.get('LOOPN_DUO_SANDBOX'):
        rec['problem'] = 'running inside a duo sandbox; nested bubblewrap is unavailable - run this on the host'
    else:
        ok, why = sb.available()
        if not ok:
            rec['problem'] = f'OS sandbox unavailable: {why}'
    if 'problem' not in rec:
        env = {**os.environ, 'LOOPN_DUO_REQUIRE_SANDBOX': '1', 'PYTHONDONTWRITEBYTECODE': '1'}
        r = subprocess.run([sys.executable, '-m', 'unittest', '-v', 'tests.test_duo_sandbox'], cwd=src, env=env,
                           capture_output=True, text=True, timeout=a.timeout)
        rec.update(exit=r.returncode, **pl.unittest_counts(r.stderr),
                   output_sha256=hashlib.sha256((r.stdout + r.stderr).encode()).hexdigest())
        if a.log:
            Path(a.log).write_text(r.stdout + r.stderr)
            rec['log'] = str(Path(a.log).resolve())
        if r.returncode != 0:
            rec['problem'] = f'test run failed (exit {r.returncode})'
        elif not rec['tests_run']:
            rec['problem'] = 'no tests ran'
        elif rec['tests_skipped']:
            rec['problem'] = f'{rec["tests_skipped"]} test(s) skipped; skipped tests are not verification'
        else:
            rec['passed'] = True
    out = json.dumps(rec, indent=2) + '\n'
    if a.evidence:
        sv.atomic_write(Path(a.evidence), out)
    print(out, end='')
    return 0 if rec['passed'] else 4


def add_goal_commands(sub):
    gp = sub.add_parser('goal', help='Codex-planned multi-task pipeline: start | status | resume | report | list')
    gs = gp.add_subparsers(dest='goal_cmd', required=True)
    s = gs.add_parser('start', help='create a goal and run plan -> implement -> review -> integrate')
    add_common(s)
    add_execution_args(s)
    s.add_argument('--goal'), s.add_argument('--goal-file')
    s.add_argument('--source', default=str(REPO), help='baseline directory/repo (only read)')
    s.add_argument('--baseline-ref', help='use this git ref of --source instead of its working tree')
    s.add_argument('--expect-baseline-tree', help='refuse to start unless the baseline has this git tree id')
    s.add_argument('--regression-cmd', action='append', default=[], help='`python3 -m unittest ...`; repeatable')
    s.add_argument('--import-job', action='append', default=[], metavar='JOBDIR',
                   help='queue an existing READY job patch (exact baseline verified at integration); repeatable')
    s.add_argument('--allow-clean-apply', action='store_true',
                   help='let an IMPORTED patch whose baseline differs integrate if it applies cleanly and tests pass')
    s.add_argument('--max-plans', type=int, default=8, help='Codex planning requests for the whole goal')
    s.add_argument('--max-tasks', type=int, default=12, help='tasks the whole goal may queue (resume --add-tasks)')
    s.add_argument('--task-max-rounds', type=int, default=pl.DEFAULT_TASK_LIMITS['max_rounds'],
                   help=f'cap on one task\'s rounds: 1 implementation + up to {pl.MAX_CORRECTION_ROUNDS} corrections '
                        f'(max {pl.MAX_TASK_ROUNDS})')
    s.add_argument('--task-max-minutes', type=int, default=pl.DEFAULT_TASK_LIMITS['max_minutes'],
                   help=f'cap on one task\'s active minutes (max {pl.MAX_TASK_MINUTES})')
    s.add_argument('--retries', type=int, default=1), s.add_argument('--backoff', type=float, default=5)
    s.add_argument('--implementer-cmd', help='test hook'), s.add_argument('--reviewer-cmd', help='test hook')
    s.add_argument('--planner-cmd', help='test hook')
    s.add_argument('--sandbox-ro', action='append', default=[], metavar='PATH',
                   help='extra host path visible READ-ONLY to every sandboxed goal agent and test')
    s.add_argument('--sandbox-rw', action='append', default=[], metavar='PATH',
                   help='extra host path WRITABLE in every sandboxed goal agent (recorded; avoid)')
    s.add_argument('--detach', action='store_true')
    add_publish_args(s)
    add_research_args(s)
    s.set_defaults(fn=cmd_goal_start)
    r = gs.add_parser('run', help=argparse.SUPPRESS)
    add_common(r), r.add_argument('goal'), r.add_argument('--add-plans', type=int, default=0)
    r.add_argument('--add-tasks', type=int, default=0)
    r.set_defaults(fn=cmd_goal_run)
    t = gs.add_parser('status')
    add_common(t), t.add_argument('goal', nargs='?', default='latest'), t.add_argument('--json', action='store_true')
    t.set_defaults(fn=cmd_goal_status)
    u = gs.add_parser('resume', help='resume the SAME goal (after a quota pause, interruption or crash)')
    add_common(u), u.add_argument('goal', nargs='?', default='latest')
    u.add_argument('--add-plans', type=int, default=0, help='extend the planning budget; progress is kept')
    u.add_argument('--add-tasks', type=int, default=0, help='extend the goal task budget; progress is kept')
    u.add_argument('--detach', action='store_true')
    u.set_defaults(fn=cmd_goal_resume)
    q = gs.add_parser('report')
    add_common(q), q.add_argument('goal', nargs='?', default='latest'), q.add_argument('--print', action='store_true')
    q.set_defaults(fn=cmd_goal_report)
    ls = gs.add_parser('list')
    add_common(ls)
    ls.set_defaults(fn=cmd_goal_list)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='loopn-duo', description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)
    add_goal_commands(sub)
    s = sub.add_parser('submit', help='create a job and run it (foreground, or --detach)')
    add_common(s)
    add_execution_args(s)
    s.add_argument('--task'), s.add_argument('--task-file')
    s.add_argument('--source', default=str(REPO), help='working copy to snapshot (read-only)')
    s.add_argument('--test-cmd', action='append', default=[], help='repeatable; run without a shell')
    s.add_argument('--allow-no-tests', action='store_true')
    s.add_argument('--rounds', type=int, default=3)
    s.add_argument('--minutes', type=int, default=45)
    s.add_argument('--implement-minutes', type=int, default=20)
    s.add_argument('--review-minutes', type=int, default=10)
    s.add_argument('--test-timeout', type=int, default=600, help='seconds per test command')
    s.add_argument('--retries', type=int, default=1)
    s.add_argument('--backoff', type=float, default=5)
    s.add_argument('--protect', action='append', default=[], metavar='GLOB',
                   help='additional protected path glob, repeatable; ADDED to the mandatory rules '
                        '(AGENTS.md, .git, evidence/receipt paths, ...), which can never be removed')
    s.add_argument('--allow-generated', action='append', default=[], metavar='GLOB',
                   help='extra file glob a test run may create in its throwaway workspace '
                        '(cache dirs and repo-ignored files are always tolerated; protected paths never)')
    s.add_argument('--sandbox-ro', action='append', default=[], metavar='PATH',
                   help='extra host path made visible READ-ONLY inside the OS sandbox (e.g. a test fixture)')
    s.add_argument('--sandbox-rw', action='append', default=[], metavar='PATH',
                   help='extra host path made WRITABLE inside the sandbox (recorded in the report; avoid)')
    s.add_argument('--privileged-test-cmd', action='append', default=[], metavar='CMD',
                   help='test command that needs sudo; runs OUTSIDE the OS sandbox on agent-written code. '
                        'Requires --authorize-privileged')
    s.add_argument('--authorize-privileged', metavar='REASON',
                   help='explicit operator authorization (recorded) for --privileged-test-cmd')
    s.add_argument('--implementer-cmd', help='test hook: replace Claude with this command')
    s.add_argument('--reviewer-cmd', help='test hook: replace Codex with this command')
    s.add_argument('--detach', action='store_true')
    add_publish_args(s)
    add_research_args(s)
    s.set_defaults(fn=cmd_submit)
    pj = sub.add_parser('publish', help='retry/recover the automatic branch+PR publication of a READY, '
                                        'policy-bound job (idempotent; never merges). Goals: `goal resume`.')
    add_common(pj), pj.add_argument('job', nargs='?', default='latest')
    pj.set_defaults(fn=cmd_publish)
    pp = sub.add_parser('publish-policy', help='validate the operator publishing policy (prints no secrets)')
    pp.add_argument('--policy', help='default: $LOOPN_DUO_PUBLISH_POLICY or ~/.config/loopn-duo/publish-policy.json')
    pp.set_defaults(fn=cmd_publish_policy)
    rv = sub.add_parser('reviewer-service', help='dedicated Codex reviewer identity: check config | selftest '
                                                 '(model-free; see docs/DUO_REVIEWER_SERVICE.md)')
    rv.add_argument('action', choices=('render', 'check', 'selftest'))
    rv.add_argument('--out', help='render: fresh directory for the digest-pinned install bundle')
    rv.add_argument('--operator-group', help='render: group allowed to connect (default: your primary group)')
    rv.set_defaults(fn=cmd_reviewer_service)
    sv_ = sub.add_parser('serve', help='read-only JSON status HTTP service (docs/DUO_STATUS_API.md)')
    add_common(sv_)
    sv_.add_argument('--host', default='127.0.0.1', help='bind address (default: 127.0.0.1; loopback only)')
    sv_.add_argument('--port', type=int, default=8765, help='TCP port (default: 8765; 0 = ephemeral)')
    sv_.set_defaults(fn=cmd_serve)
    r = sub.add_parser('run', help=argparse.SUPPRESS)
    add_common(r), r.add_argument('job')
    r.set_defaults(fn=cmd_run)
    t = sub.add_parser('status')
    add_common(t), t.add_argument('job', nargs='?', default='latest'), t.add_argument('--json', action='store_true')
    t.set_defaults(fn=cmd_status)
    g = sub.add_parser('accept-guard-drift', help='explicit recovery after BLOCKED_SECURITY by protected-location '
                                                  'drift: shows the drift and token; add --confirm TOKEN --reason TEXT to accept')
    add_common(g), g.add_argument('job')
    g.add_argument('--confirm'), g.add_argument('--reason')
    g.set_defaults(fn=cmd_accept)
    u = sub.add_parser('resume')
    add_common(u), u.add_argument('job', nargs='?', default='latest')
    u.add_argument('--add-rounds', type=int, default=0), u.add_argument('--add-minutes', type=int, default=0)
    u.add_argument('--detach', action='store_true')
    u.set_defaults(fn=cmd_resume)
    q = sub.add_parser('report')
    add_common(q), q.add_argument('job', nargs='?', default='latest'), q.add_argument('--print', action='store_true')
    q.set_defaults(fn=cmd_report)
    l = sub.add_parser('list')
    add_common(l)
    l.set_defaults(fn=cmd_list)
    v = sub.add_parser('verify-sandbox-tests', help='run the bubblewrap test suite directly on the host '
                                                    '(never nested); fails on any skip')
    v.add_argument('--source', default=str(REPO), help='checkout whose tests.test_duo_sandbox is run')
    v.add_argument('--evidence', help='write the JSON verification record here')
    v.add_argument('--log', help='write the full unittest output here')
    v.add_argument('--timeout', type=int, default=1800)
    v.set_defaults(fn=cmd_verify_sandbox_tests)
    rc = sub.add_parser('research-check', help='separate diagnostic: is web research configured, supported by the '
                                               'CLI, and actually usable (--probe)?')
    rc.add_argument('--claude', action='store_true'), rc.add_argument('--codex', action='store_true')
    rc.add_argument('--probe', action='store_true', help='make one real web-tool request per agent (billable)')
    rc.add_argument('--timeout', type=int, default=180), rc.add_argument('--json', action='store_true')
    add_research_args(rc)
    rc.set_defaults(fn=cmd_research_check)
    a = ap.parse_args(argv)
    from . import publication
    from . import reviewer_service
    except_types = (sv.JobError, pl.GoalError, ag.ResearchError, publication.PolicyError,
                    reviewer_service.ServiceError)
    try:
        return a.fn(a)
    except except_types as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1
    except OSError as exc:                      # e.g. unreadable --task-file
        print(f'error: {exc.strerror}: {exc.filename}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
