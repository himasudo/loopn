#!/usr/bin/env python3
"""Verified adoption of the Duo goal pipeline (development VM only; no sudo, no network, no git push).

    python3 -I tools/duo/adopt.py --completion-sha256 SHA              # verify only
    python3 -I tools/duo/adopt.py --completion-sha256 SHA --activate   # verify, install, link ~/.local/bin/loopn-duo

Trust: the expected completion-patch digest is supplied by the operator (from the development report), never
read from the candidate; the operator also checks this file's own sha256 before running it (see the report's
activation command).  The job patch digest is pinned below and so is covered by that check.

Provenance: the original development source (read-only) + the recovered job patch + the completion patch must
reproduce the candidate Duo files byte-for-byte.  The suites then run directly on the host against a fresh
copy, and the bubblewrap suite must pass with zero skips.

Activation never overwrites or follows anything: the candidate is staged in a fresh private directory, moved
to a new content-addressed read-only directory, `loopn-duo` is linked only if nothing exists at the link
path, and each receipt is created exclusively under a new name.  The existing supervisor, original source,
historical evidence and completed jobs are fingerprinted before and after and must be unchanged.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Standard library ONLY: nothing from the candidate checkout is imported or executed until provenance
# has been verified (run with `python3 -I`, so the script directory is not on sys.path either).
HERE = Path(__file__).resolve().parents[2]

HOME = Path.home()
DEV = HOME / 'loopn-development'
ORIGINAL_SOURCE = DEV / 'claude-supervisor-work'
JOB_PATCH = DEV / 'duo-jobs/duo-20261027T125133Z-2a8d/final.patch'
JOB_PATCH_SHA256 = 'bd9a30ad91c87f2bebed5db141f028974167caeeb87542f14bcd4735cb04ec95'
COMPLETION_PATCH = HERE / 'docs/duo-pipeline-completion/recovery-completion.patch'
# Everything the Duo CLI and its tests need; nothing else of the repository is installed.
DUO_GLOBS = ('bin/loopn-duo', 'tools/__init__.py', 'tools/duo/*.py', 'tests/test_duo_*.py',
             'tests/fixtures/duo_mock_agent.py', 'docs/DUO_PIPELINE.md', 'docs/DUO_SUPERVISOR.md')
SUITES = ('tests.test_duo_pipeline', 'tests.test_duo_supervisor', 'tests.test_duo_hardening',
          'tests.test_duo_sandbox')
# Must be byte-identical before and after adoption.
PRESERVE = [ORIGINAL_SOURCE, DEV / 'duo-jobs/duo-20261027T112020Z-11bc', DEV / 'duo-jobs/duo-20261027T120634Z-1f3a',
            DEV / 'duo-jobs/duo-20261027T125133Z-2a8d', DEV / 'm2-store-accepted', DEV / 'm2-store-accepted.patch',
            DEV / 'source', DEV / 'runs', DEV / 'autonomous-supervisor-v1', DEV / 'autonomous-supervisor-v2',
            HERE / 'dev-evidence', HERE / 'docs/duo-hardening', HERE / 'docs/duo-sandbox', HERE / 'docs/duo-smoke']
# Overridable only so the activation step itself can be rehearsed in a scratch directory.
INSTALL_ROOT = Path(os.environ.get('LOOPN_ADOPT_INSTALL_ROOT') or DEV / 'duo-installed')
LINK = Path(os.environ.get('LOOPN_ADOPT_LINK') or HOME / '.local/bin/loopn-duo')


class AdoptError(Exception):
    pass


UNITTEST_RAN = re.compile(r'^Ran (\d+) tests? in ', re.M)
UNITTEST_SKIPPED = re.compile(r'^(?:OK|FAILED) \((?:[^)]*?\b)?skipped=(\d+)', re.M)


def unittest_counts(text):
    ran, skipped = UNITTEST_RAN.findall(text), UNITTEST_SKIPPED.findall(text)
    return {'tests_run': sum(map(int, ran)) if ran else None,
            'tests_skipped': sum(map(int, skipped)) if ran else None}


def fingerprint(root):
    """sha256 over every entry under root (paths, types, modes, file contents, symlink targets); no symlink
    is followed.  Raises AdoptError on anything unreadable."""
    h = hashlib.sha256()
    root = Path(root)
    try:
        entries = [root] if not root.is_dir() or root.is_symlink() else None
        if entries is None:
            entries = [root]
            for dp, dn, fn in os.walk(root, followlinks=False):
                dn.sort()
                entries += [Path(dp) / n for n in sorted(dn + fn)]
        for p in entries:
            st = os.lstat(p)
            h.update(f'{p.relative_to(root) if p != root else "."}\0{stat.S_IFMT(st.st_mode)}\0'
                     f'{stat.S_IMODE(st.st_mode)}\0'.encode(errors='surrogateescape'))
            if stat.S_ISLNK(st.st_mode):
                h.update(os.readlink(p).encode(errors='surrogateescape'))
            elif stat.S_ISREG(st.st_mode):
                with open(p, 'rb') as f:
                    for chunk in iter(lambda: f.read(1 << 20), b''):
                        h.update(chunk)
            h.update(b'\1')
    except OSError as exc:
        raise AdoptError(f'cannot fingerprint {root}: {exc}')
    return h.hexdigest()


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def duo_files(root):
    out = {}
    for pat in DUO_GLOBS:
        for p in sorted(Path(root).glob(pat)):
            if p.is_file() and '__pycache__' not in p.parts:
                out[str(p.relative_to(root))] = sha(p)
    return out


def fingerprints():
    return {str(p): (fingerprint(p) if os.path.lexists(p) else None) for p in PRESERVE}


def git_apply(cwd, patch):
    r = subprocess.run(['git', 'apply', '--binary', '--whitespace=nowarn', str(patch)], cwd=cwd,
                       capture_output=True, text=True, env={**os.environ, 'GIT_CEILING_DIRECTORIES': str(Path(cwd).parent)})
    if r.returncode:
        raise AdoptError(f'{patch.name} does not apply: {r.stderr.strip()[-400:]}')


def verify_provenance(work, want, log):
    if sha(JOB_PATCH) != JOB_PATCH_SHA256:
        raise AdoptError(f'{JOB_PATCH} sha256 differs from the pinned {JOB_PATCH_SHA256}')
    if sha(COMPLETION_PATCH) != want:
        raise AdoptError(f'{COMPLETION_PATCH} sha256 {sha(COMPLETION_PATCH)} differs from the operator-supplied {want}')
    rebuilt = work / 'rebuilt'
    rebuilt.mkdir()
    for rel in duo_files(ORIGINAL_SOURCE):
        (rebuilt / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ORIGINAL_SOURCE / rel, rebuilt / rel)
    git_apply(rebuilt, JOB_PATCH)
    git_apply(rebuilt, COMPLETION_PATCH)
    got, cand = duo_files(rebuilt), duo_files(HERE)
    if got != cand:
        diff = sorted(k for k in set(got) | set(cand) if got.get(k) != cand.get(k))
        raise AdoptError(f'candidate differs from original + job patch + completion patch: {diff[:10]}')
    log(f'provenance ok: {len(cand)} files = original source + job patch {JOB_PATCH_SHA256[:12]} + '
        f'completion patch {want[:12]}')
    return cand


def write_exclusive(path, text):
    """Create path; never truncate an existing file and never follow a symlink."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    with os.fdopen(fd, 'w') as f:
        f.write(text)


def safe_dir(p):
    """An existing real directory (not a symlink) we own, or create it."""
    if p.is_symlink():
        raise AdoptError(f'{p} is a symlink; refusing')
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(p)
    if not os.path.isdir(p) or st.st_uid != os.getuid():
        raise AdoptError(f'{p} is not a directory owned by this user')
    return p


def run_suites(copy, work, log):
    results = {}
    env = {k: v for k, v in os.environ.items() if k != 'LOOPN_DUO_SANDBOX'}
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    for mod in SUITES:
        r = subprocess.run([sys.executable, '-m', 'unittest', mod], cwd=copy, env=env, capture_output=True,
                           text=True, timeout=3600)
        (work / f'{mod}.log').write_text(r.stdout + r.stderr)
        results[mod] = {'exit': r.returncode, **unittest_counts(r.stderr),
                        'log_sha256': hashlib.sha256((r.stdout + r.stderr).encode()).hexdigest()}
        log(f'{mod}: exit {r.returncode}, ran {results[mod]["tests_run"]}, skipped {results[mod]["tests_skipped"]}')
        if r.returncode:
            raise AdoptError(f'{mod} failed; see {work / (mod + ".log")}')
    ev = work / 'sandbox-verification.json'
    r = subprocess.run([sys.executable, '-I', str(copy / 'bin/loopn-duo'), 'verify-sandbox-tests', '--source',
                        str(copy), '--evidence', str(ev)], env=env, capture_output=True, text=True, timeout=3600)
    rec = json.loads(ev.read_text())
    results['verify-sandbox-tests'] = {k: rec.get(k) for k in ('passed', 'tests_run', 'tests_skipped', 'problem')}
    log(f'verify-sandbox-tests: passed={rec["passed"]} ran {rec.get("tests_run")} skipped {rec.get("tests_skipped")}')
    if r.returncode or not rec['passed']:
        raise AdoptError(f'strict sandbox verification failed: {rec.get("problem")}')
    return results


def install(cand, completion_sha, results, log):
    digest = hashlib.sha256(json.dumps(cand, sort_keys=True).encode()).hexdigest()
    safe_dir(INSTALL_ROOT)
    dest = INSTALL_ROOT / f'loopn-duo-{digest[:16]}'
    if dest.is_symlink():
        raise AdoptError(f'{dest} is a symlink; refusing')
    if dest.exists():
        if duo_files(dest) != cand:
            raise AdoptError(f'{dest} exists with different content; refusing to overwrite')
        log(f'already installed at {dest} (identical)')
    else:
        tmp = Path(tempfile.mkdtemp(prefix='.staging-', dir=INSTALL_ROOT))      # fresh, private, exclusive
        for rel in cand:
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(HERE / rel, tmp / rel, follow_symlinks=False)
            shutil.copymode(HERE / rel, tmp / rel)
        if duo_files(tmp) != cand:
            raise AdoptError('copy verification failed')
        if os.path.lexists(dest):
            raise AdoptError(f'{dest} appeared during installation; refusing')
        os.rename(tmp, dest)
        if duo_files(dest) != cand:
            raise AdoptError(f'{dest} does not hold the verified files after installation')
        for p in sorted(dest.rglob('*'), reverse=True):        # read-only install
            p.chmod(0o555 if p.is_dir() or os.access(p, os.X_OK) else 0o444)
        dest.chmod(0o555)
        log(f'installed {len(cand)} files at {dest}')
    target = dest / 'bin/loopn-duo'
    if LINK.is_symlink() and Path(os.readlink(LINK)) == target:
        log(f'{LINK} already points to {target}')
    elif LINK.exists() or LINK.is_symlink():
        raise AdoptError(f'{LINK} already exists ({os.readlink(LINK) if LINK.is_symlink() else "file"}); '
                         'not replacing it - remove it yourself if that is intended')
    else:
        LINK.parent.mkdir(parents=True, exist_ok=True)
        LINK.symlink_to(target)
        log(f'linked {LINK} -> {target}')
    receipt = {'schema': 'loopn.duo-adoption.v1', 'installed': str(dest), 'link': str(LINK),
               'files_digest': digest, 'files': cand, 'job_patch_sha256': JOB_PATCH_SHA256,
               'completion_patch_sha256': completion_sha, 'tests': results, 'independent_validation': False}
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    rp = INSTALL_ROOT / f'adoption-{digest[:16]}-{stamp}-{secrets.token_hex(4)}.json'
    write_exclusive(rp, json.dumps({**receipt, 'at': stamp}, indent=2) + '\n')
    return dest, rp


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--completion-sha256', required=True,
                    help='expected sha256 of the completion patch, taken from the development report')
    ap.add_argument('--activate', action='store_true', help='install and link after successful verification')
    a = ap.parse_args(argv)
    log = lambda m: print(f'adopt: {m}', flush=True)   # noqa: E731
    if os.environ.get('LOOPN_DUO_SANDBOX'):
        log('refusing: run on the host, not inside a duo sandbox')
        return 4
    before = fingerprints()
    work = Path(tempfile.mkdtemp(prefix='duo-adopt-'))
    log(f'work dir {work}')
    try:
        completion_sha = a.completion_sha256.strip().lower()
        cand = verify_provenance(work, completion_sha, log)
        copy = work / 'candidate'
        for rel in cand:
            (copy / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(HERE / rel, copy / rel)
        results = run_suites(copy, work, log)
        if fingerprints() != before:
            raise AdoptError('a preserved location changed during verification')
        if not a.activate:
            log('VERIFIED (not activated); rerun with --activate to install')
            return 0
        dest, receipt = install(cand, completion_sha, results, log)
        if fingerprints() != before:
            raise AdoptError('a preserved location changed during activation')
        log(f'ACTIVATED: {LINK} -> {dest}/bin/loopn-duo; receipt {receipt}')
        log('preserved unchanged: ' + ', '.join(str(p) for p in PRESERVE if p.exists()))
        return 0
    except (AdoptError, OSError, subprocess.SubprocessError) as exc:
        log(f'FAILED: {exc}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
