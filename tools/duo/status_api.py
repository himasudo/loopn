"""Read-only, allowlisted status projections of durable duo-* jobs and goal-* goals.

Standard library only.  Nothing here writes, repairs, locks or appends: goal checkpoints are
validated with the same checksum convention as pipeline.Goal but a valid state.prev.json is only
*read*.  Only explicitly allowlisted, type-checked and bounded fields are ever emitted; raw
specs, state, prompts, errors, paths and free text are never serialized.
"""
import json
import os
import re
import stat

from . import pipeline as _pl
from . import publication as _pub
from . import supervisor as _sv
from .pipeline import SCHEMA as GOAL_SCHEMA, goal_state_sha
from .supervisor import SCHEMA as JOB_SCHEMA

MAX_RECORD_BYTES = 4 * 1024 * 1024
MAX_LIST = 1000
MAX_COUNT = 10 ** 9

JOB_ID = re.compile(r'^duo-[A-Za-z0-9][A-Za-z0-9_-]{0,80}$')
GOAL_ID = re.compile(r'^goal-[A-Za-z0-9][A-Za-z0-9_-]{0,80}$')
TIMESTAMP = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+Z-]{1,32}$')

OK = 'ok'
INVALID_ID = 'invalid_identifier'
NOT_FOUND = 'not_found'
MISSING = 'missing_record'
UNSAFE = 'unsafe_record'
TOO_LARGE = 'record_too_large'
BAD_ENCODING = 'invalid_encoding'
BAD_JSON = 'malformed_json'
BAD_SHAPE = 'invalid_shape'
BAD_CHECKSUM = 'checksum_mismatch'
UNREADABLE = 'unreadable'


class RecordError(Exception):
    def __init__(self, outcome):
        super().__init__(outcome)
        self.outcome = outcome


# ---------------------------------------------------------------- safe file access

def _open_dir(root, name=None):
    """Open a directory without following symlinks (root itself may be a configured path)."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    try:
        if name is None:
            return os.open(root, flags)
        return os.open(name, flags | os.O_NOFOLLOW, dir_fd=root)
    except FileNotFoundError:
        raise RecordError(NOT_FOUND)
    except OSError:
        raise RecordError(UNSAFE)


def _read_record(dirfd, filename):
    """Bounded read of a fixed regular file directly inside dirfd; never follows symlinks."""
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dirfd)
    except FileNotFoundError:
        raise RecordError(MISSING)
    except OSError:
        raise RecordError(UNSAFE)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise RecordError(UNSAFE)
        if st.st_size > MAX_RECORD_BYTES:
            raise RecordError(TOO_LARGE)
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_RECORD_BYTES:
                raise RecordError(TOO_LARGE)
            chunks.append(chunk)
    except OSError:
        raise RecordError(UNREADABLE)
    finally:
        os.close(fd)
    return b''.join(chunks)


def _parse(raw):
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise RecordError(BAD_ENCODING)
    try:
        obj = json.loads(text)
    except (ValueError, RecursionError):
        raise RecordError(BAD_JSON)
    if not isinstance(obj, dict):
        raise RecordError(BAD_SHAPE)
    return obj


# ---------------------------------------------------------------- field validators

OTHER = 'other'     # fixed sentinel for an optional value outside its allowlist

JOB_STATUSES = frozenset({_sv.READY, _sv.BUDGET, _sv.NO_PROGRESS, _sv.B_AUTH, _sv.B_RESOURCE, _sv.B_SECURITY,
                          _sv.FAILED, _sv.INTERRUPTED, _sv.RUNNING, _sv.QUEUED})
GOAL_STATUSES = frozenset({_pl.RUNNING, _pl.COMPLETE, _pl.PAUSED_QUOTA, _pl.BLOCKED_HUMAN, _pl.BLOCKED_AUTH,
                           _pl.BLOCKED_SECURITY, _pl.BLOCKED_RESOURCE, _pl.INTERRUPTED, _pl.FAILED,
                           _pl.CREATED, _pl.PUBLISH_BLOCKED})
TASK_STATUSES = frozenset({_pl.PENDING, _pl.IN_PROGRESS, _pl.DONE, _pl.BLOCKED})
PUBLICATION_STATUSES = frozenset({_pub.PR_OPEN, _pub.RETRYABLE, _pub.NEEDS_HUMAN, _pub.REFUSED, 'IN_PROGRESS'})
BLOCK_KINDS = frozenset({'guard_drift', 'guard_unverifiable', 'containment', 'sandbox_unavailable', 'integrity'})
ROUND_OUTCOMES = frozenset({'approved', 'changes_needed'})
NEXT_STEPS = frozenset({'implement', 'test', 'review', 'done'})


def _enum(v, allowed):
    """None when absent/non-string, the value when allowlisted, else the fixed OTHER sentinel."""
    if not isinstance(v, str):
        return None
    return v if v in allowed else OTHER


def _ts(v):
    return v if isinstance(v, str) and TIMESTAMP.match(v) else None


def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_COUNT else None


def _bool(v):
    return v if isinstance(v, bool) else None


def _num(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and 0 <= v <= 1e12:
        return v
    return None


def _len(v):
    return min(len(v), MAX_COUNT) if isinstance(v, list) else None


def _require(cond):
    if not cond:
        raise RecordError(BAD_SHAPE)


# ---------------------------------------------------------------- projections

def project_job(ident, st):
    _require(st.get('schema') == JOB_SCHEMA and st.get('job_id') == ident)
    status = st.get('status')
    _require(isinstance(status, str) and status in JOB_STATUSES)
    rounds, budget, nxt = st.get('rounds'), st.get('budget'), st.get('next')
    _require(isinstance(rounds, list))
    _require(budget is None or isinstance(budget, dict))
    _require(nxt is None or isinstance(nxt, dict))
    budget, nxt = budget or {}, nxt or {}
    outcomes = {}
    for r in rounds:
        o = _enum(r.get('outcome'), ROUND_OUTCOMES) if isinstance(r, dict) else None
        if o and (o in outcomes or len(outcomes) < 16):
            outcomes[o] = min(outcomes.get(o, 0) + 1, MAX_COUNT)
    return {'kind': 'job', 'id': ident, 'status': status,
            'stop_reason_kind': _enum(st.get('block_kind'), BLOCK_KINDS),
            'created_at': _ts(st.get('created_at')), 'updated_at': _ts(st.get('updated_at')),
            'active_seconds': _num(st.get('active_seconds')),
            'rounds_recorded': min(len(rounds), MAX_COUNT),
            'round_outcomes': dict(sorted(outcomes.items())),
            'max_rounds': _count(budget.get('max_rounds')), 'max_minutes': _num(budget.get('max_minutes')),
            'next_round': _count(nxt.get('round')), 'next_step': _enum(nxt.get('step'), NEXT_STEPS)}


def project_goal(ident, st, source):
    _require(st.get('goal_id') == ident)
    status = st.get('status')
    tasks, plans = st.get('tasks'), st.get('plans')
    _require(isinstance(status, str) and status in GOAL_STATUSES and isinstance(tasks, list) and isinstance(plans, list))
    by_status = {}
    for t in tasks:
        s = _enum(t.get('status'), TASK_STATUSES) if isinstance(t, dict) else None
        if s and (s in by_status or len(by_status) < 16):
            by_status[s] = min(by_status.get(s, 0) + 1, MAX_COUNT)
    pub = st.get('publication')
    return {'kind': 'goal', 'id': ident, 'status': status, 'checkpoint': source,
            'stop_reason_kind': None,
            'created_at': _ts(st.get('created_at')), 'updated_at': _ts(st.get('updated_at')),
            'tasks_total': min(len(tasks), MAX_COUNT), 'tasks_by_status': dict(sorted(by_status.items())),
            'plans_recorded': min(len(plans), MAX_COUNT),
            'max_plans': _count(st.get('max_plans')), 'max_tasks': _count(st.get('max_tasks')),
            'planner_says_complete': _bool(st.get('planner_says_complete')),
            'resumes': _count(st.get('resumes')), 'pauses': _len(st.get('pauses')),
            'publication_status': _enum(pub.get('status'), PUBLICATION_STATUSES) if isinstance(pub, dict) else None}


def _check_goal_state(st):
    if st.get('schema') != GOAL_SCHEMA:
        raise RecordError(BAD_SHAPE)
    sha = st.get('_sha256')
    if not isinstance(sha, str):
        raise RecordError(BAD_CHECKSUM)
    try:
        ok = sha == goal_state_sha(st)
    except (TypeError, ValueError, RecursionError):
        raise RecordError(BAD_SHAPE)
    if not ok:
        raise RecordError(BAD_CHECKSUM)


# ---------------------------------------------------------------- reader

class StatusReader:
    def __init__(self, jobs_root):
        self.jobs_root = os.fspath(jobs_root)

    def _entry_dir(self, rootfd, ident, pattern):
        if not isinstance(ident, str) or not pattern.match(ident):
            raise RecordError(INVALID_ID)
        return _open_dir(rootfd, ident)

    def _job(self, rootfd, ident):
        dfd = self._entry_dir(rootfd, ident, JOB_ID)
        try:
            return project_job(ident, _parse(_read_record(dfd, 'state.json')))
        finally:
            os.close(dfd)

    def _goal(self, rootfd, ident):
        dfd = self._entry_dir(rootfd, ident, GOAL_ID)
        try:
            first = None
            for name, source in (('state.json', 'current'), ('state.prev.json', 'previous')):
                try:
                    st = _parse(_read_record(dfd, name))
                    _check_goal_state(st)
                    return project_goal(ident, st, source)
                except RecordError as exc:
                    if first is None:
                        first = exc
            raise first
        finally:
            os.close(dfd)

    def _get(self, fn, ident):
        try:
            rootfd = _open_dir(self.jobs_root)
        except RecordError as exc:
            return {'outcome': NOT_FOUND if exc.outcome == NOT_FOUND else exc.outcome}
        try:
            return {'outcome': OK, 'record': fn(rootfd, ident)}
        except RecordError as exc:
            return {'outcome': exc.outcome}
        except Exception:
            return {'outcome': UNREADABLE}
        finally:
            os.close(rootfd)

    def get_job(self, ident):
        return self._get(self._job, ident)

    def get_goal(self, ident):
        return self._get(self._goal, ident)

    def _list(self, prefix, pattern, fn):
        try:
            rootfd = _open_dir(self.jobs_root)
        except RecordError as exc:
            return {'outcome': exc.outcome, 'entries': [], 'truncated': False}
        try:
            try:
                names = sorted(n for n in os.listdir(rootfd) if n.startswith(prefix) and pattern.match(n))
            except OSError:
                return {'outcome': UNREADABLE, 'entries': [], 'truncated': False}
            entries = []
            for n in names[:MAX_LIST]:
                try:
                    entries.append({'id': n, 'outcome': OK, 'record': fn(rootfd, n)})
                except RecordError as exc:
                    entries.append({'id': n, 'outcome': exc.outcome})
                except Exception:       # one unexpectedly bad entry must not fail the whole list
                    entries.append({'id': n, 'outcome': UNREADABLE})
            return {'outcome': OK, 'entries': entries, 'truncated': len(names) > MAX_LIST}
        finally:
            os.close(rootfd)

    def list_jobs(self):
        return self._list('duo-', JOB_ID, self._job)

    def list_goals(self):
        return self._list('goal-', GOAL_ID, self._goal)


# ---------------------------------------------------------------- HTTP service

DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 8765
ALLOWED_METHODS = ('GET', 'HEAD')
MAX_TARGET = 512

_STATUS = {OK: 200, INVALID_ID: 400, NOT_FOUND: 404}   # every other outcome is a corrupt/unreadable record
_MESSAGES = {
    INVALID_ID: 'identifier is not a valid job or goal id',
    NOT_FOUND: 'no such record',
    'invalid_route': 'malformed request path',
    'route_not_found': 'no such route',
    'method_not_allowed': 'method not allowed; this service is read-only (GET, HEAD)',
    'root_unavailable': 'jobs root is unavailable',
    'corrupt_record': 'record exists but is missing, unsafe, oversized or corrupt',
    'bad_request': 'bad request',
    'internal_error': 'internal error',
}
_ROUTE_SEGMENT = re.compile(r'^[A-Za-z0-9_-]{1,100}$')


def _error_body(code, detail=None):
    err = {'code': code, 'message': _MESSAGES.get(code, 'error')}
    if detail:
        err['record_outcome'] = detail
    return {'ok': False, 'error': err}


def route(target, reader):
    """Map a raw request target to (http_status, body).  Pure and read-only."""
    if len(target) > MAX_TARGET or not target.isascii() or not target.isprintable():
        return 400, _error_body('invalid_route')
    path = target.split('?', 1)[0].split('#', 1)[0]
    if not path.startswith('/') or '%' in path or '\\' in path or '//' in path:
        return 400, _error_body('invalid_route')
    segments = path[1:].split('/')
    if any(s in ('.', '..') for s in segments) or not all(_ROUTE_SEGMENT.match(s) for s in segments):
        return 400, _error_body('invalid_route')
    table = {'jobs': (reader.list_jobs, reader.get_job, 'job'),
             'goals': (reader.list_goals, reader.get_goal, 'goal')}
    if segments[0] not in table or len(segments) > 2:
        return 404, _error_body('route_not_found')
    lister, getter, kind = table[segments[0]]
    if len(segments) == 1:
        res = lister()
        if res['outcome'] != OK:
            return 503, _error_body('root_unavailable')
        return 200, {'ok': True, 'data': {'kind': kind + '_list', 'count': len(res['entries']),
                                           'truncated': res['truncated'], 'entries': res['entries']}}
    res = getter(segments[1])
    outcome = res['outcome']
    if outcome == OK:
        return 200, {'ok': True, 'data': res['record']}
    if outcome in (INVALID_ID, NOT_FOUND):
        return _STATUS[outcome], _error_body(outcome)
    return 500, _error_body('corrupt_record', outcome)


def _make_handler(reader):
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        server_version = 'loopn-duo-status'
        sys_version = ''
        protocol_version = 'HTTP/1.0'
        timeout = 10

        def log_message(self, *args):
            pass    # request lines may carry attacker-chosen text; the service logs nothing

        def _send(self, status, body, head=False, extra=None):
            data = json.dumps(body, indent=2, sort_keys=True).encode('utf-8') + b'\n'
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Connection', 'close')
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if not head:
                self.wfile.write(data)
            self.close_connection = True

        def send_error(self, code, message=None, explain=None):
            known = {405: 'method_not_allowed', 404: 'route_not_found'}
            self._send(code if 400 <= code < 600 else 400, _error_body(known.get(code, 'bad_request')),
                       head=getattr(self, 'command', None) == 'HEAD')

        def _serve(self, head):
            try:
                parts = self.requestline.split()    # raw target: http.server rewrites a leading '//' in self.path
                status, body = route(parts[1] if len(parts) == 3 else self.path, reader)
            except Exception:
                status, body = 500, _error_body('internal_error')
            self._send(status, body, head=head)

        def do_GET(self):
            self._serve(False)

        def do_HEAD(self):
            self._serve(True)

        def _reject(self):
            self._send(405, _error_body('method_not_allowed'), extra={'Allow': ', '.join(ALLOWED_METHODS)})

        def __getattr__(self, name):
            if name.startswith('do_'):
                return self._reject      # any other verb: never read the body, never act
            raise AttributeError(name)

    return Handler


def make_server(jobs_root, host=DEFAULT_HOST, port=DEFAULT_PORT):
    """Bound but not yet serving; port 0 picks an ephemeral port (see server.server_address)."""
    from http.server import ThreadingHTTPServer

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

        def handle_error(self, request, client_address):
            pass    # the default prints a traceback (peer address, exception text) to stderr

    return Server((host, port), _make_handler(StatusReader(jobs_root)))
