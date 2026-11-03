"""Pure memory admission decisions for M2 (docs/04-LLD.md section 8.4).

Nothing here writes, sleeps, spawns processes or selects a sandbox backend. Parsers
take bytes already read by an injected reader; `observe` reads through that reader.
All quantities are integer bytes; pressure is the percentage `avg10` from PSI.
"""
from dataclasses import dataclass
import math
import re
from typing import Callable, Optional, Tuple

MAX_PROC_BYTES = 65536
MAX_CGROUP_BYTES = 128
MAX_VALUE = 1 << 63
KIB = 1024

MEMINFO_PATH = '/proc/meminfo'
PRESSURE_PATH = '/proc/pressure/memory'
CGROUP_CURRENT = 'memory.current'
CGROUP_MAX = 'memory.max'

ADMIT = 'admit'
DEFER = 'defer'
INVALID = 'invalid'

R_INSUFFICIENT_AVAILABLE = 'insufficient_mem_available'
R_BELOW_MIN_AVAILABLE = 'below_min_available'
R_INSUFFICIENT_CGROUP = 'insufficient_cgroup_headroom'
R_PRESSURE = 'memory_pressure_high'
R_REQUEST_TOO_LARGE = 'request_exceeds_policy_maximum'
R_INVALID_OBSERVATION = 'invalid_observation'


class AdmissionError(ValueError):
    """Deterministic failure; `code` is stable, the message is informative only."""

    def __init__(self, code, message=''):
        super().__init__(f'{code}: {message}' if message else code)
        self.code = code


def _int(value, name, minimum=0):
    if type(value) is not int:
        raise AdmissionError('invalid_value', f'{name} must be an int (bool and float rejected)')
    if value < minimum or value > MAX_VALUE:
        raise AdmissionError('invalid_value', f'{name} out of range')
    return value


def _pct(value, name):
    if type(value) not in (int, float):
        raise AdmissionError('invalid_value', f'{name} must be a number')
    if not math.isfinite(value) or value < 0 or value > 100:
        raise AdmissionError('invalid_value', f'{name} must be finite and within 0..100')
    return float(value)


@dataclass(frozen=True)
class AdmissionPolicy:
    """Thresholds. Admission needs available >= request + reserve_bytes (equality admits),
    available - request >= min_available_bytes (equality admits) and pressure avg10 <=
    max_pressure_avg10 (equality admits)."""
    reserve_bytes: int
    min_available_bytes: int
    max_pressure_avg10: float
    max_request_bytes: int

    def __post_init__(self):
        _int(self.reserve_bytes, 'reserve_bytes')
        _int(self.min_available_bytes, 'min_available_bytes')
        _int(self.max_request_bytes, 'max_request_bytes', 1)
        object.__setattr__(self, 'max_pressure_avg10', _pct(self.max_pressure_avg10, 'max_pressure_avg10'))
        if self.reserve_bytes + self.min_available_bytes > MAX_VALUE:
            raise AdmissionError('invalid_bounds', 'reserve and minimum overflow bound')
        if self.max_request_bytes > MAX_VALUE - self.reserve_bytes:
            raise AdmissionError('invalid_bounds', 'max_request_bytes plus reserve overflows bound')


@dataclass(frozen=True)
class MemoryObservation:
    """mem_available_bytes and the cgroup values are required. cgroup_max_bytes None means
    'max' (unlimited). pressure_avg10 None means PSI explicitly unavailable."""
    mem_available_bytes: int
    cgroup_current_bytes: int
    cgroup_max_bytes: Optional[int]
    pressure_avg10: Optional[float]

    def __post_init__(self):
        _int(self.mem_available_bytes, 'mem_available_bytes')
        _int(self.cgroup_current_bytes, 'cgroup_current_bytes')
        if self.cgroup_max_bytes is not None:
            _int(self.cgroup_max_bytes, 'cgroup_max_bytes')
        if self.pressure_avg10 is not None:
            object.__setattr__(self, 'pressure_avg10', _pct(self.pressure_avg10, 'pressure_avg10'))

    @property
    def cgroup_headroom_bytes(self):
        """None when unlimited; 0 when current usage meets or exceeds the limit."""
        if self.cgroup_max_bytes is None:
            return None
        return max(0, self.cgroup_max_bytes - self.cgroup_current_bytes)


@dataclass(frozen=True)
class AdmissionDecision:
    status: str
    reasons: Tuple[str, ...]
    psi_fallback: bool = False

    def __post_init__(self):
        if self.status not in (ADMIT, DEFER, INVALID):
            raise AdmissionError('invalid_value', 'unknown status')
        if isinstance(self.reasons, (str, bytes)) or not isinstance(self.reasons, (list, tuple)):
            raise AdmissionError('invalid_value', 'reasons must be a sequence of str')
        reasons = tuple(self.reasons)
        if not all(type(r) is str and r for r in reasons):
            raise AdmissionError('invalid_value', 'reasons must be non-empty str')
        object.__setattr__(self, 'reasons', reasons)
        if type(self.psi_fallback) is not bool:
            raise AdmissionError('invalid_value', 'psi_fallback must be bool')
        if (self.status == ADMIT) == bool(reasons):
            raise AdmissionError('invalid_value', 'reasons inconsistent with status')

    @property
    def admitted(self):
        return self.status == ADMIT


def decide(policy, requested_bytes, observation) -> AdmissionDecision:
    """Pure decision. Invalid inputs yield status 'invalid' rather than raising."""
    try:
        if not isinstance(policy, AdmissionPolicy) or not isinstance(observation, MemoryObservation):
            raise AdmissionError('invalid_value', 'policy/observation types')
        _int(requested_bytes, 'requested_bytes', 1)
    except AdmissionError:
        return AdmissionDecision(INVALID, (R_INVALID_OBSERVATION,))
    reasons = []
    if requested_bytes > policy.max_request_bytes:
        reasons.append(R_REQUEST_TOO_LARGE)
    avail = observation.mem_available_bytes
    if avail < requested_bytes + policy.reserve_bytes:
        reasons.append(R_INSUFFICIENT_AVAILABLE)
    if avail - requested_bytes < policy.min_available_bytes:
        reasons.append(R_BELOW_MIN_AVAILABLE)
    room = observation.cgroup_headroom_bytes
    if room is not None and room < requested_bytes + policy.reserve_bytes:
        reasons.append(R_INSUFFICIENT_CGROUP)
    psi = observation.pressure_avg10
    if psi is not None and psi > policy.max_pressure_avg10:
        reasons.append(R_PRESSURE)
    return AdmissionDecision(DEFER if reasons else ADMIT, tuple(reasons), psi is None)


def _text(data, limit, what):
    if not isinstance(data, (bytes, bytearray)):
        raise AdmissionError('unreadable', f'{what}: bytes required')
    if len(data) > limit:
        raise AdmissionError('oversized', f'{what} exceeds {limit} bytes')
    if not data:
        raise AdmissionError('empty', what)
    try:
        return bytes(data).decode('ascii')
    except UnicodeDecodeError:
        raise AdmissionError('malformed', f'{what}: non-ASCII') from None


def parse_meminfo_available(data) -> int:
    """MemAvailable in bytes; the kernel unit 'kB' is 1024 bytes and is required."""
    found = None
    for line in _text(data, MAX_PROC_BYTES, 'meminfo').split('\n'):
        if line.startswith('MemAvailable:'):
            m = re.fullmatch(r'MemAvailable:[ \t]+([0-9]{1,19}) kB', line)
            if not m:
                raise AdmissionError('malformed', 'MemAvailable line')
            if found is not None:
                raise AdmissionError('duplicate', 'MemAvailable')
            found = int(m.group(1)) * KIB
    if found is None:
        raise AdmissionError('missing', 'MemAvailable')
    if found > MAX_VALUE:
        raise AdmissionError('malformed', 'MemAvailable too large')
    return found


_NUM = r'([0-9]{1,3}(?:\.[0-9]{1,2})?)'
_PSI = re.compile(rf'(some|full) avg10={_NUM} avg60={_NUM} avg300={_NUM} total=([0-9]{{1,19}})')


def parse_memory_pressure_avg10(data) -> float:
    """The 'some' avg10 percentage. A 'full' line is validated if present."""
    seen = {}
    for line in _text(data, MAX_PROC_BYTES, 'pressure').split('\n'):
        if not line:
            continue
        m = _PSI.fullmatch(line)
        if not m:
            raise AdmissionError('malformed', 'pressure line')
        if m.group(1) in seen:
            raise AdmissionError('duplicate', m.group(1))
        if any(float(m.group(i)) > 100 for i in (2, 3, 4)) or int(m.group(5)) > MAX_VALUE:
            raise AdmissionError('malformed', 'pressure value out of range')
        seen[m.group(1)] = float(m.group(2))
    if 'some' not in seen:
        raise AdmissionError('missing', 'some')
    return seen['some']


def _cgroup_value(data, what, allow_max):
    text = _text(data, MAX_CGROUP_BYTES, what)
    if not text.endswith('\n') or text.count('\n') != 1:
        raise AdmissionError('malformed', f'{what}: expected one line')
    text = text[:-1]
    if allow_max and text == 'max':
        return None
    if not re.fullmatch(r'[0-9]{1,19}', text):
        raise AdmissionError('malformed', what)
    value = int(text)
    if value > MAX_VALUE:
        raise AdmissionError('malformed', f'{what} too large')
    return value


def parse_cgroup_memory_current(data) -> int:
    return _cgroup_value(data, CGROUP_CURRENT, False)


def parse_cgroup_memory_max(data) -> Optional[int]:
    """Bytes, or None for the literal 'max' (unlimited)."""
    return _cgroup_value(data, CGROUP_MAX, True)


def observe(read: Callable[[str], bytes], cgroup_dir: str) -> MemoryObservation:
    """Collect an observation through `read(path) -> bytes` (injected; no I/O here).

    A missing PSI file (FileNotFoundError) is the documented MemAvailable-only fallback.
    Any other PSI failure, and any failure of a required observation, raises AdmissionError.
    """
    def fetch(path):
        try:
            return read(path)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise AdmissionError('unreadable', f'{path}: {type(exc).__name__}') from None

    def required(path):
        try:
            return fetch(path)
        except FileNotFoundError:
            raise AdmissionError('missing', path) from None

    available = parse_meminfo_available(required(MEMINFO_PATH))
    current = parse_cgroup_memory_current(required(f'{cgroup_dir}/{CGROUP_CURRENT}'))
    limit = parse_cgroup_memory_max(required(f'{cgroup_dir}/{CGROUP_MAX}'))
    try:
        data = fetch(PRESSURE_PATH)
    except FileNotFoundError:
        return MemoryObservation(available, current, limit, None)
    return MemoryObservation(available, current, limit, parse_memory_pressure_avg10(data))


def decide_from_reader(policy, requested_bytes, read, cgroup_dir) -> AdmissionDecision:
    """Observe then decide; unusable required observations become status 'invalid'."""
    try:
        observation = observe(read, cgroup_dir)
    except AdmissionError as exc:
        return AdmissionDecision(INVALID, (f'{R_INVALID_OBSERVATION}:{exc.code}',))
    return decide(policy, requested_bytes, observation)


MIB = 1024 * KIB
# Upper bound the configuration parser enforces for admission.min_free_memory_mb.
MAX_CONFIG_MIN_FREE_MB = 1 << 30


def policy_from_config(config, reserve_bytes, max_request_bytes) -> AdmissionPolicy:
    """Passive conversion of a validated `loopn.config.AdmissionConfig` to a policy.

    `min_free_memory_mb` is mebibytes (1 MB here = 1048576 bytes, matching the kB = 1024
    convention of the parsers) and becomes `min_available_bytes` exactly. The pressure
    threshold is preserved. `reserve_bytes` and `max_request_bytes` are required explicit
    arguments: the configuration has no such fields and no default is supplied. Nothing is
    clamped; invalid types (bool/float/str), non-finite or out-of-range values and
    overflowing bounds raise AdmissionError (`invalid_value` or `invalid_bounds`).
    No file, environment, database, subprocess or network access.
    """
    # No import of loopn.config (this module stays stdlib-only); match the exact config type.
    kind = type(config)
    if (kind.__module__, kind.__qualname__) != ('loopn.config', 'AdmissionConfig'):
        raise AdmissionError('invalid_value', 'config must be an AdmissionConfig')
    mb = _int(config.min_free_memory_mb, 'min_free_memory_mb')
    if mb > MAX_CONFIG_MIN_FREE_MB:
        raise AdmissionError('invalid_value', 'min_free_memory_mb exceeds configuration bound 2**30')
    if mb * MIB > MAX_VALUE:
        raise AdmissionError('invalid_bounds', 'min_free_memory_mb overflows bound')
    pressure = config.max_memory_pressure_avg10
    # Range-check ints before AdmissionPolicy's float conversion can raise OverflowError.
    if type(pressure) is int and not 0 <= pressure <= 100:
        raise AdmissionError('invalid_value', 'max_memory_pressure_avg10 must be within 0..100')
    return AdmissionPolicy(
        reserve_bytes=reserve_bytes,
        min_available_bytes=mb * MIB,
        max_pressure_avg10=pressure,
        max_request_bytes=max_request_bytes)
