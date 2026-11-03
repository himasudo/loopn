"""Passive ``loopn.toml`` loader (LLD section 11).

Parsing returns deeply immutable values. It never resolves paths or environment
variables, reads credentials, opens databases, starts adapters or processes,
enables networking or exporters, or changes approvals. Importing performs no I/O.
"""
import math
import os
import re
import stat
import tomllib
from dataclasses import dataclass, field
from types import MappingProxyType

MAX_CONFIG_BYTES = 262144
MAX_STRING = 4096
MAX_LIST = 64
MAX_ADAPTERS = 32
MAX_ROUTES = 128
MAX_PROJECTS = 64

ADAPTER_KINDS = ("claude_cli", "codex_cli")
AUTH_MODES = ("subscription", "api_key")
DATA_CLASSES = ("private_ok", "public_only")
AGENT_CONFIGS = ("strip",)
ADVISORY_ACTIONS = ("annotate", "review", "block")
LEVELS = ("supervised", "assisted", "autonomous")
AUTO_RECOVER = ("off", "safe")

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_HOST = re.compile(r"(?=.{1,253}\Z)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*\Z")
_IDENT = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\Z")
_HTTPS = re.compile(r"https://[^\s/@?#]+(/[^\s?#]*)?\Z")
_HTTP = re.compile(r"https?://[^\s/@?#]+(/[^\s?#]*)?\Z")


DEFAULT_DB_PATH = "~/.local/share/loopn/loopn.db"


class ConfigError(ValueError):
    """Raised for any malformed, oversized, unknown or invalid configuration."""


@dataclass(frozen=True, slots=True)
class ControllerConfig:
    db_path: str = DEFAULT_DB_PATH  # reference only; never expanded or opened
    lease_ttl_seconds: int = 60


@dataclass(frozen=True, slots=True)
class AdmissionConfig:
    min_free_memory_mb: int = 2048
    max_memory_pressure_avg10: float = 20.0


@dataclass(frozen=True, slots=True)
class AdapterConfig:
    name: str
    kind: str
    auth: str
    model: str = ""
    home: str = ""
    api_key_env: str = ""  # variable name only; the value is never read
    base_url: str = ""
    egress: tuple = ()
    data_class: str = "public_only"
    daily_budget_usd: float | None = None


@dataclass(frozen=True, slots=True)
class RouteConfig:
    kind: str | None
    label: str | None
    adapters: tuple


@dataclass(frozen=True, slots=True)
class AutonomyConfig:
    level: str = "supervised"
    auto_recover: str = "off"
    repair: bool = True
    max_interruptions: int = 2


@dataclass(frozen=True, slots=True)
class AutoMergeConfig:
    enabled: bool = False
    kinds: tuple = ()
    paths: tuple = ()
    merge_credential_env: str = ""  # variable name only; the value is never read
    author_name: str = ""
    author_email: str = ""
    public: bool = False


@dataclass(frozen=True, slots=True)
class SourceConfig:
    """Source-freezing bounds as configured; mirrors ``SourcePolicy`` fields (see LLD 18.1)."""
    max_files: int
    max_file_bytes: int
    max_total_bytes: int
    max_directory_entries: int
    max_directories: int
    allow_binary: bool


SOURCE_FIELDS = ("max_files", "max_file_bytes", "max_total_bytes", "max_directory_entries",
                 "max_directories", "allow_binary")


def _source_defaults():
    # Lazy import: the limits live in one place (SourcePolicy); importing performs no I/O.
    from loopn.sandbox.workspace import DEFAULT_SOURCE_POLICY as d
    return SourceConfig(*(getattr(d, k) for k in SOURCE_FIELDS))


@dataclass(frozen=True, slots=True)
class ProjectConfig:
    name: str
    repository_id: int
    base_branch: str = "main"
    required_checks: tuple = ()
    test_command: tuple = ()
    test_repeats: int = 1
    protected_paths: tuple = ()
    agent_config: str = "strip"
    advisory_action: str = "annotate"
    repair_threshold: int = 3
    autonomy: AutonomyConfig = field(default_factory=AutonomyConfig)
    auto_merge: AutoMergeConfig = field(default_factory=AutoMergeConfig)
    source: SourceConfig = field(default_factory=_source_defaults)


@dataclass(frozen=True, slots=True)
class ObservabilityConfig:
    prometheus: bool = False
    otlp_endpoint: str = ""  # reference only; no exporter is started


@dataclass(frozen=True, slots=True)
class LoopnConfig:
    controller: ControllerConfig
    admission: AdmissionConfig
    adapters: MappingProxyType
    routing: tuple
    projects: MappingProxyType
    observability: ObservabilityConfig


def _table(value, path, allowed):
    if not isinstance(value, dict):
        raise ConfigError(f"{path}: expected a table")
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise ConfigError(f"{path}: unknown key(s) {unknown!r}")
    return value


def _int(table, key, path, default, low, high):
    value = table.get(key, default)
    if type(value) is not int:
        raise ConfigError(f"{path}.{key}: expected an integer")
    if not low <= value <= high:
        raise ConfigError(f"{path}.{key}: must be between {low} and {high}")
    return value


def _float(table, key, path, default, low, high):
    value = table.get(key, default)
    if type(value) not in (int, float):
        raise ConfigError(f"{path}.{key}: expected a number")
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high:
        raise ConfigError(f"{path}.{key}: must be a finite number between {low} and {high}")
    return value


def _bool(table, key, path, default):
    value = table.get(key, default)
    if type(value) is not bool:
        raise ConfigError(f"{path}.{key}: expected a boolean")
    return value


def _str(table, key, path, default, pattern=None, empty=True, limit=MAX_STRING):
    value = table.get(key, default)
    if type(value) is not str:
        raise ConfigError(f"{path}.{key}: expected a string")
    if len(value) > limit or "\x00" in value:
        raise ConfigError(f"{path}.{key}: string too long or contains NUL")
    if not value:
        if not empty:
            raise ConfigError(f"{path}.{key}: must not be empty")
        return value
    if pattern is not None and not pattern.match(value):
        raise ConfigError(f"{path}.{key}: invalid format")
    return value


def _enum(table, key, path, default, choices):
    value = table.get(key, default)
    if type(value) is not str or value not in choices:
        raise ConfigError(f"{path}.{key}: must be one of {list(choices)!r}")
    return value


def _strings(table, key, path, pattern=None, nonempty=False, glob=False):
    value = table.get(key, [])
    if type(value) is not list:
        raise ConfigError(f"{path}.{key}: expected an array of strings")
    if len(value) > MAX_LIST or (nonempty and not value):
        raise ConfigError(f"{path}.{key}: expected {1 if nonempty else 0}..{MAX_LIST} entries")
    for item in value:
        if type(item) is not str or not item or len(item) > MAX_STRING or "\x00" in item:
            raise ConfigError(f"{path}.{key}: entries must be non-empty bounded strings")
        if pattern is not None and not pattern.match(item):
            raise ConfigError(f"{path}.{key}: invalid entry {item!r}")
        if glob and (item.startswith("/") or ".." in item.split("/")):
            raise ConfigError(f"{path}.{key}: globs must be relative and contain no '..'")
    return tuple(value)


def _name(name, path):
    if type(name) is not str or not _NAME.match(name):
        raise ConfigError(f"{path}: invalid name {name!r}")


def _controller(raw):
    t = _table(raw, "controller", ("db_path", "lease_ttl_seconds"))
    return ControllerConfig(
        _str(t, "db_path", "controller", DEFAULT_DB_PATH, empty=False),
        _int(t, "lease_ttl_seconds", "controller", 60, 3, 3600))


def _admission(raw):
    t = _table(raw, "admission", ("min_free_memory_mb", "max_memory_pressure_avg10"))
    return AdmissionConfig(
        _int(t, "min_free_memory_mb", "admission", 2048, 0, 1 << 30),
        _float(t, "max_memory_pressure_avg10", "admission", 20.0, 0.0, 100.0))


def _adapter(name, raw):
    path = f"adapters.{name}"
    _name(name, path)
    t = _table(raw, path, ("kind", "auth", "model", "home", "api_key_env", "base_url", "egress", "data_class", "daily_budget_usd"))
    if "kind" not in t or "auth" not in t:
        raise ConfigError(f"{path}: 'kind' and 'auth' are required")
    kind = _enum(t, "kind", path, None, ADAPTER_KINDS)
    auth = _enum(t, "auth", path, None, AUTH_MODES)
    env = _str(t, "api_key_env", path, "", _ENV)
    base_url = _str(t, "base_url", path, "", _HTTPS)
    if auth == "api_key":
        if not env:
            raise ConfigError(f"{path}: auth 'api_key' requires api_key_env")
    elif env or base_url or "daily_budget_usd" in t:
        raise ConfigError(f"{path}: api_key_env, base_url and daily_budget_usd require auth 'api_key'")
    budget = _float(t, "daily_budget_usd", path, None, 0.0, 1e6) if "daily_budget_usd" in t else None
    return AdapterConfig(
        name, kind, auth, _str(t, "model", path, "", limit=128), _str(t, "home", path, ""), env, base_url,
        _strings(t, "egress", path, _HOST), _enum(t, "data_class", path, "public_only", DATA_CLASSES), budget)


def _route(index, raw, adapters):
    path = f"routing[{index}]"
    t = _table(raw, path, ("match", "adapters"))
    match = _table(t.get("match", {}), f"{path}.match", ("kind", "label"))
    kind = _str(match, "kind", f"{path}.match", None, _IDENT, empty=False) if "kind" in match else None
    label = _str(match, "label", f"{path}.match", None, _IDENT, empty=False) if "label" in match else None
    names = _strings(t, "adapters", path, nonempty=True)
    if len(set(names)) != len(names):
        raise ConfigError(f"{path}.adapters: duplicate adapter")
    for n in names:
        if n not in adapters:
            raise ConfigError(f"{path}.adapters: unknown adapter {n!r}")
    return RouteConfig(kind, label, names)


def _source(raw, path):
    from loopn.sandbox.workspace import POLICY_CEILINGS
    t = _table(raw, path, SOURCE_FIELDS)
    d = _source_defaults()
    values = {k: _int(t, k, path, getattr(d, k), 1, POLICY_CEILINGS[k]) for k in SOURCE_FIELDS[:5]}
    values["allow_binary"] = _bool(t, "allow_binary", path, d.allow_binary)
    if values["max_file_bytes"] > values["max_total_bytes"]:
        raise ConfigError(f"{path}.max_file_bytes: must not exceed max_total_bytes")
    return SourceConfig(**values)


def _project(name, raw):
    path = f"projects.{name}"
    _name(name, path)
    t = _table(raw, path, ("repository_id", "base_branch", "required_checks", "test_command", "test_repeats",
                           "protected_paths", "agent_config", "advisory_action", "repair_threshold", "autonomy", "auto_merge",
                           "source"))
    if "repository_id" not in t:
        raise ConfigError(f"{path}: 'repository_id' is required")
    ap = f"{path}.autonomy"
    a = _table(t.get("autonomy", {}), ap, ("level", "auto_recover", "repair", "max_interruptions"))
    autonomy = AutonomyConfig(_enum(a, "level", ap, "supervised", LEVELS), _enum(a, "auto_recover", ap, "off", AUTO_RECOVER),
                              _bool(a, "repair", ap, True), _int(a, "max_interruptions", ap, 2, 0, 100))
    mp = f"{path}.auto_merge"
    m = _table(t.get("auto_merge", {}), mp,
               ("enabled", "kinds", "paths", "merge_credential_env", "author_name", "author_email", "public"))
    merge = AutoMergeConfig(
        _bool(m, "enabled", mp, False), _strings(m, "kinds", mp, _IDENT), _strings(m, "paths", mp, glob=True),
        _str(m, "merge_credential_env", mp, "", _ENV), _str(m, "author_name", mp, "", limit=256),
        _str(m, "author_email", mp, "", _EMAIL, limit=256), _bool(m, "public", mp, False))
    if merge.enabled:
        if autonomy.level != "autonomous":
            raise ConfigError(f"{mp}.enabled: requires autonomy.level 'autonomous'")
        if not (merge.kinds and merge.paths and merge.merge_credential_env and merge.author_name and merge.author_email):
            raise ConfigError(f"{mp}: enabled auto-merge requires kinds, paths, merge_credential_env, author_name and author_email")
    return ProjectConfig(
        name, _int(t, "repository_id", path, None, 1, (1 << 63) - 1),
        _str(t, "base_branch", path, "main", empty=False, limit=255), _strings(t, "required_checks", path),
        _strings(t, "test_command", path), _int(t, "test_repeats", path, 1, 1, 10), _strings(t, "protected_paths", path, glob=True),
        _enum(t, "agent_config", path, "strip", AGENT_CONFIGS), _enum(t, "advisory_action", path, "annotate", ADVISORY_ACTIONS),
        _int(t, "repair_threshold", path, 3, 1, 100), autonomy, merge,
        _source(t.get("source", {}), f"{path}.source"))


def _observability(raw):
    t = _table(raw, "observability", ("prometheus", "otlp_endpoint"))
    return ObservabilityConfig(_bool(t, "prometheus", "observability", False),
                               _str(t, "otlp_endpoint", "observability", "", _HTTP))


def _mapping(raw, path, limit):
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a table")
    if len(raw) > limit:
        raise ConfigError(f"{path}: at most {limit} entries")
    return raw


def parse_config(content):
    """Parse and validate TOML ``content`` (str or bytes) into a frozen LoopnConfig."""
    if isinstance(content, (bytes, bytearray)):
        data = bytes(content)
        if len(data) > MAX_CONFIG_BYTES:
            raise ConfigError(f"configuration exceeds {MAX_CONFIG_BYTES} bytes")
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfigError("configuration is not valid UTF-8") from exc
    elif isinstance(content, str):
        if len(content) > MAX_CONFIG_BYTES or len(content.encode("utf-8", "surrogatepass")) > MAX_CONFIG_BYTES:
            raise ConfigError(f"configuration exceeds {MAX_CONFIG_BYTES} bytes")
    else:
        raise ConfigError("configuration must be str or bytes")
    try:
        raw = tomllib.loads(content)
    except (tomllib.TOMLDecodeError, RecursionError, ValueError) as exc:
        raise ConfigError(f"invalid TOML: {exc}") from exc
    _table(raw, "config", ("controller", "admission", "adapters", "routing", "projects", "observability"))
    adapters = {n: _adapter(n, v) for n, v in _mapping(raw.get("adapters", {}), "adapters", MAX_ADAPTERS).items()}
    routes = raw.get("routing", [])
    if type(routes) is not list or len(routes) > MAX_ROUTES:
        raise ConfigError(f"routing: expected an array of at most {MAX_ROUTES} tables")
    routing = tuple(_route(i, r, adapters) for i, r in enumerate(routes))
    projects = {n: _project(n, v) for n, v in _mapping(raw.get("projects", {}), "projects", MAX_PROJECTS).items()}
    return LoopnConfig(_controller(raw.get("controller", {})), _admission(raw.get("admission", {})),
                       MappingProxyType(adapters), routing, MappingProxyType(projects),
                       _observability(raw.get("observability", {})))


def load_config(path):
    """Read the regular file at the explicit ``path`` (no expansion, no symlink follow) and parse it."""
    try:
        path = os.fspath(path)
        if not path or (isinstance(path, str) and "\x00" in path):
            raise ConfigError("invalid configuration path")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except TypeError as exc:
        raise ConfigError("path must be str or PathLike") from exc
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot open configuration: {exc}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ConfigError("configuration path is not a regular file")
        data = b""
        while len(data) <= MAX_CONFIG_BYTES:
            chunk = os.read(fd, MAX_CONFIG_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
        if len(data) > MAX_CONFIG_BYTES:
            raise ConfigError(f"configuration exceeds {MAX_CONFIG_BYTES} bytes")
    except OSError as exc:
        raise ConfigError(f"cannot read configuration: {exc.strerror}") from exc
    finally:
        os.close(fd)
    return parse_config(data)
