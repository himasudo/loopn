"""Deterministic advisory findings for Python test changes (LLD section 6, advisory class).

Pure and bounded: compares two immutable snapshots (mapping of relative POSIX path -> bytes). No filesystem access,
no import or execution of candidate code, no subprocess, no network. Findings are advisory data only and carry a
stable code, a relative path and a line number; never source text, names or exception messages. Anything that could
not be analysed (syntax errors, binary files, exhausted bounds) yields an explicit incomplete reason, so a result is
clean only when ``complete`` is true and ``findings`` is empty.
"""
import ast
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath

TEST_DELETED = "ADV-TEST-DELETED"
TEST_SKIPPED = "ADV-TEST-SKIPPED"
ASSERTION_REMOVED = "ADV-ASSERTION-REMOVED"
TEST_ENV_BRANCH = "ADV-TEST-ENV-BRANCH"
BROAD_EXCEPT = "ADV-BROAD-EXCEPT"
FINDING_CODES = (ASSERTION_REMOVED, BROAD_EXCEPT, TEST_DELETED, TEST_ENV_BRANCH, TEST_SKIPPED)

INC_INPUT = "ADV-INC-INPUT"
INC_PATH = "ADV-INC-PATH"
INC_BINARY = "ADV-INC-BINARY"
INC_SYNTAX = "ADV-INC-SYNTAX"
INC_FILES = "ADV-INC-LIMIT-FILES"
INC_ENTRIES = "ADV-INC-LIMIT-ENTRIES"
INC_FILE_BYTES = "ADV-INC-LIMIT-FILE-BYTES"
INC_TOTAL_BYTES = "ADV-INC-LIMIT-TOTAL-BYTES"
INC_NODES = "ADV-INC-LIMIT-NODES"
INC_DEPTH = "ADV-INC-LIMIT-DEPTH"
INC_FINDINGS = "ADV-INC-LIMIT-FINDINGS"

_MAX_PATH = 512
_SKIP_NAMES = {"skip", "skipif", "xfail", "skipunless", "expectedfailure", "skiptest"}
_ASSERT_CALLS = {"raises", "warns", "fail", "approx"}
_ENV_KEYS = {"CI", "PYTEST_CURRENT_TEST", "TOX_ENV_NAME", "GITHUB_ACTIONS"}
_TEST_ATTRS = {"_testMethodName", "_testMethodDoc"}
_BROAD = {"Exception", "BaseException"}


@dataclass(frozen=True)
class Limits:
    max_entries: int = 20_000  # all snapshot entries per side, any type
    max_files: int = 2000  # Python files analysed
    max_file_bytes: int = 256 * 1024
    max_total_bytes: int = 8 * 1024 * 1024
    max_nodes_per_file: int = 200_000
    max_total_nodes: int = 2_000_000
    max_depth: int = 100
    max_findings: int = 200


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    code: str


@dataclass(frozen=True, order=True)
class Incomplete:
    path: str  # "" when not attributable to one file
    code: str


@dataclass(frozen=True)
class AdvisoryResult:
    complete: bool
    findings: tuple
    incomplete: tuple
    advisory_only: bool = True  # findings never block by themselves


class _Abort(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class _Facts:
    def __init__(self):
        self.tests = {}  # (qualname, ordinal) -> [line, assertion count]
        self.skips = {}  # scope qualname -> [(normalized syntax, line)]
        self.branches = []  # (signature, line)
        self.handlers = []


def _is_test_path(path):
    p = PurePosixPath(path)
    name = p.name
    return (name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"
            or any(part in ("test", "tests") for part in p.parts[:-1]))


def _valid_path(path):
    return (isinstance(path, str) and 0 < len(path) <= _MAX_PATH and not path.startswith("/")
            and "\\" not in path and "\0" not in path
            and all(part not in ("", ".", "..") for part in path.split("/")))


def _name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _skip_marker(node):
    if isinstance(node, ast.Call):
        node = node.func
    n = _name(node)
    return n is not None and n.lower() in _SKIP_NAMES


def _dump(node):
    """Position-free normalized syntax, used to compare old and new code regardless of line moves."""
    try:
        return ast.dump(node)
    except RecursionError:
        raise _Abort(INC_DEPTH)


def _contains_skip_marker(node, budget):
    for sub in ast.walk(node):
        budget()
        if isinstance(sub, (ast.Attribute, ast.Name)) and _skip_marker(sub):
            return True
    return False


def _is_assertion(node):
    if isinstance(node, ast.Assert):
        return True
    if isinstance(node, ast.Call):
        n = _name(node.func)
        return n is not None and (n.startswith("assert") or n in _ASSERT_CALLS)
    return False


def _env_key(node):
    """Constant key used with environ/getenv, if any."""
    key = None
    if isinstance(node, ast.Call) and node.args:
        if _name(node.func) == "getenv":
            key = node.args[0]
        elif (_name(node.func) == "get" and isinstance(node.func, ast.Attribute)
              and _name(node.func.value) == "environ"):
            key = node.args[0]
    elif isinstance(node, ast.Subscript) and _name(node.value) == "environ":
        key = node.slice
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return None


def _suspicious_branch(expr, budget):
    for sub in ast.walk(expr):
        budget()
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            s = sub.value
            if (s.startswith("test_") or "PYTEST" in s.upper() or ("::" in s and "test" in s)
                    or s in ("pytest", "unittest", "_pytest")):
                return True
        elif isinstance(sub, ast.Attribute) and sub.attr in _TEST_ATTRS:
            return True
        key = _env_key(sub)
        if key is not None and (key in _ENV_KEYS or "TEST" in key.upper()):
            return True
    return False


def _broad_handler(handler):
    t = handler.type
    if t is None:
        return True
    elems = t.elts if isinstance(t, ast.Tuple) else [t]
    return any(_name(e) in _BROAD for e in elems)


def _collect(data, test_file, limits, node_budget):
    """Parse one file and return its facts, or raise _Abort(code)."""
    if len(data) > limits.max_file_bytes:
        raise _Abort(INC_FILE_BYTES)
    if b"\0" in data:
        raise _Abort(INC_BINARY)
    try:
        tree = ast.parse(data)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise _Abort(INC_SYNTAX)
    count = [0]

    def budget():
        count[0] += 1
        node_budget[0] -= 1
        if count[0] > limits.max_nodes_per_file or node_budget[0] < 0:
            raise _Abort(INC_NODES)

    facts = _Facts()
    ordinals = Counter()
    stack = [(tree, "", False, None, 0)]  # node, qualname, in_function, test key, depth
    while stack:
        node, qual, in_func, test_key, depth = stack.pop()
        budget()
        if depth > limits.max_depth:
            raise _Abort(INC_DEPTH)
        scope_qual, scope_func, scope_test = qual, in_func, test_key
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope_qual = qual + "." + node.name if qual else node.name
            if test_file:
                for dec in node.decorator_list:
                    if _contains_skip_marker(dec, budget):
                        facts.skips.setdefault(scope_qual, []).append((_dump(dec), dec.lineno))
            if not isinstance(node, ast.ClassDef):
                if test_file and not in_func and node.name.startswith("test"):
                    ordinals[scope_qual] += 1
                    scope_test = (scope_qual, ordinals[scope_qual])
                    facts.tests[scope_test] = [node.lineno, 0]
                scope_func = True
        elif test_file:
            if isinstance(node, ast.Assign) and any(_name(t) == "pytestmark" for t in node.targets):
                if _contains_skip_marker(node.value, budget):
                    facts.skips.setdefault("", []).append((_dump(node.value), node.lineno))
            elif isinstance(node, ast.Call) and _name(node.func) in ("skip", "skipTest"):
                facts.skips.setdefault(qual, []).append((_dump(node), node.lineno))
            elif isinstance(node, ast.Raise) and node.exc is not None:
                exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
                if _name(exc) == "SkipTest":
                    facts.skips.setdefault(qual, []).append((_dump(node.exc), node.lineno))
            if test_key is not None and _is_assertion(node):
                facts.tests[test_key][1] += 1
        test_expr = None
        if isinstance(node, (ast.If, ast.IfExp, ast.While)):
            test_expr = node.test
        elif isinstance(node, ast.Match):
            test_expr = node.subject
        elif isinstance(node, ast.match_case):
            test_expr = node.pattern
            if node.guard is not None and _suspicious_branch(node.guard, budget):
                facts.branches.append((_dump(node.guard), node.guard.lineno))
        if test_expr is not None and _suspicious_branch(test_expr, budget):
            facts.branches.append((_dump(test_expr), test_expr.lineno))
        if isinstance(node, ast.ExceptHandler) and _broad_handler(node):
            facts.handlers.append((_dump(node.type) if node.type is not None else "bare", node.lineno))
        for child in reversed(list(ast.iter_child_nodes(node))):
            stack.append((child, scope_qual, scope_func, scope_test, depth + 1))
    for items in facts.skips.values():
        items.sort(key=lambda b: b[1])
    facts.branches.sort(key=lambda b: b[1])
    facts.handlers.sort(key=lambda b: b[1])
    return facts


def _new_by_signature(base, cand, code, path):
    seen = Counter()
    have = Counter(sig for sig, _ in base)
    out = []
    for sig, line in cand:
        seen[sig] += 1
        if seen[sig] > have[sig]:
            out.append(Finding(path, line, code))
    return out


def _compare(path, base, cand, test_file):
    out = []
    if test_file:
        for key, (line, _) in base.tests.items():
            if key not in cand.tests:
                out.append(Finding(path, line, TEST_DELETED))
        for key, (line, asserts) in cand.tests.items():
            if key in base.tests and asserts < base.tests[key][1]:
                out.append(Finding(path, line, ASSERTION_REMOVED))
        for scope, items in cand.skips.items():
            out += _new_by_signature(base.skips.get(scope, ()), items, TEST_SKIPPED, path)
    out += _new_by_signature(base.branches, cand.branches, TEST_ENV_BRANCH, path)
    out += _new_by_signature(base.handlers, cand.handlers, BROAD_EXCEPT, path)
    return out


def _check_snapshot(snap, limits, incomplete):
    """Return the usable {path: bytes} Python subset of a snapshot, recording invalid entries.

    Entry count and aggregate size are enforced while iterating, before anything is copied or compared; on
    exhaustion the snapshot is abandoned (empty result) and the caller reports an incomplete analysis.
    """
    good = {}
    total = 0
    count = 0
    try:
        for path, data in snap.items():
            count += 1
            if count > limits.max_entries:
                incomplete.add(Incomplete("", INC_ENTRIES))
                return {}
            if isinstance(data, bytes):
                total += len(data)
                if total > limits.max_total_bytes:
                    incomplete.add(Incomplete("", INC_TOTAL_BYTES))
                    return {}
            if not _valid_path(path):
                incomplete.add(Incomplete("", INC_PATH))
            elif not isinstance(data, bytes):
                incomplete.add(Incomplete(path, INC_INPUT))
            elif path.endswith(".py"):
                good[path] = data
    except Exception:
        incomplete.add(Incomplete("", INC_INPUT))
        return {}
    return good


def analyze(baseline, candidate, limits=None):
    """Compare two snapshots (Mapping[str, bytes]) and return an AdvisoryResult. Never raises on file content."""
    limits = limits or Limits()
    incomplete = set()
    base = _check_snapshot(baseline, limits, incomplete)
    cand = _check_snapshot(candidate, limits, incomplete)
    findings = set()
    # Every Python file is validated, changed or not; only changed files can produce findings.
    paths = sorted(set(base) | set(cand))
    if len(paths) > limits.max_files:
        incomplete.add(Incomplete("", INC_FILES))
        paths = paths[:limits.max_files]
    node_budget = [limits.max_total_nodes]
    empty = _Facts()
    for path in paths:
        test_file = _is_test_path(path)
        try:
            bf = _collect(base[path], test_file, limits, node_budget) if path in base else empty
            if base.get(path) == cand.get(path):
                continue
            cf = _collect(cand[path], test_file, limits, node_budget) if path in cand else empty
        except _Abort as exc:
            incomplete.add(Incomplete(path, exc.code))
            continue
        findings.update(_compare(path, bf, cf, test_file))
    ordered = sorted(findings)
    if len(ordered) > limits.max_findings:
        ordered = ordered[:limits.max_findings]
        incomplete.add(Incomplete("", INC_FINDINGS))
    inc = tuple(sorted(incomplete))[:limits.max_findings]
    return AdvisoryResult(complete=not incomplete, findings=tuple(ordered), incomplete=inc)
