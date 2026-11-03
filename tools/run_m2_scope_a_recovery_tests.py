"""Run only the frozen Scope A recovery tests in an isolated offline export.

No operational CLI mode, host query, service, Podman or network is executed.
Use without sudo. Input is the separately reviewed recovery package directory.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path,PurePosixPath
import subprocess
import sys
import tarfile
import tempfile

ARCHIVE_SHA='5df859ec31f46c6031aa5007af078e86675c70bc105571840aff99c2bab6c867'

def sha(raw):return hashlib.sha256(raw).hexdigest()

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package',type=Path,default=Path(__file__).resolve().parent)
    parser.add_argument('--output-dir',type=Path,required=True)
    args=parser.parse_args(argv);package=args.package.resolve()
    if args.output_dir.exists():raise SystemExit('Refusing to overwrite any existing offline result directory.')
    manifest=(package/'SHA256SUMS').read_text('ascii');names=set()
    for line in manifest.splitlines():
        expected,name=line.split('  ',1)
        if len(expected)!=64 or name in names or PurePosixPath(name).name!=name or (package/name).is_symlink():raise SystemExit('Unsafe checksum entry.')
        if sha((package/name).read_bytes())!=expected:raise SystemExit('Frozen package checksum differs.')
        names.add(name)
    required={'m2_scope_a_recover.py','Loopn_Scope_A_Recovery_Plan.json','test_scope_a_recovery.py','run_offline_tests.py','Loopn_M2_Scope_A_Source.tar.gz','source_contract.json','scope_a_host_contract.json'}
    if not required<=names or set(p.name for p in package.iterdir())!=names|{'SHA256SUMS'}:raise SystemExit('Frozen package file set differs.')
    archive=package/'Loopn_M2_Scope_A_Source.tar.gz'
    if sha(archive.read_bytes())!=ARCHIVE_SHA:raise SystemExit('Frozen baseline archive differs.')
    plan_raw=(package/'Loopn_Scope_A_Recovery_Plan.json').read_bytes();plan=json.loads(plan_raw)
    artifact_raw=(package/'m2_scope_a_recover.py').read_bytes()
    if sha(artifact_raw)!=plan['artifact_sha256']:raise SystemExit('Operational artifact differs from frozen plan.')
    contract=json.loads((package/'source_contract.json').read_bytes())
    with tempfile.TemporaryDirectory(prefix='loopn-frozen-offline-') as temp:
        root=Path(temp);(root/'tools').mkdir();(root/'tests').mkdir()
        (root/'tools/m2_scope_a_recover.py').write_bytes(artifact_raw)
        (root/'tests/test_scope_a_recovery.py').write_bytes((package/'test_scope_a_recovery.py').read_bytes())
        (root/'tests/__init__.py').write_bytes(b'')
        (root/'tests/fixtures').mkdir()
        (root/'tests/fixtures/scope_a_host_contract.json').write_bytes((package/'scope_a_host_contract.json').read_bytes())
        expected={p[len('/opt/loopn/'):]:row for p,row in contract['receipt_file_catalogue'].items() if p.startswith('/opt/loopn/')}
        seen=set()
        with tarfile.open(archive,'r:gz') as tf:
            for member in tf:
                name=member.name
                if not member.isfile() or name not in expected or name in seen or str(PurePosixPath(name))!=name or '..' in PurePosixPath(name).parts:raise SystemExit('Unapproved source archive member.')
                row=expected[name]
                if member.size!=row['size']:raise SystemExit('Frozen source size differs.')
                raw=tf.extractfile(member).read(member.size+1)
                if sha(raw)!=row['sha256']:raise SystemExit('Frozen source hash differs.')
                target=root/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw);seen.add(name)
        if seen!=set(expected):raise SystemExit('Frozen source catalogue incomplete.')
        env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','LOOPN_RECOVERY_BASELINE_ARCHIVE':str(archive)}
        code="""import json,sys,unittest
sys.path.insert(0,sys.argv[1])
def flatten(suite):
    for test in suite:
        if isinstance(test,unittest.TestSuite):yield from flatten(test)
        else:yield test
suite=unittest.defaultTestLoader.loadTestsFromName('tests.test_scope_a_recovery')
real={t.id() for t in flatten(suite) if getattr(t,'verification_layer','A')=='B_WORK_FILESYSTEM'}
all_ids={t.id() for t in flatten(suite)}
r=unittest.TextTestRunner(verbosity=2).run(suite)
def layer(ids):
    f=sum(t.id() in ids for t,_ in r.failures);e=sum(t.id() in ids for t,_ in r.errors);s=sum(t.id() in ids for t,_ in r.skipped)
    return dict(tests=len(ids),failures=f,errors=e,skips=s,passed=len(ids)-f-e-s)
print('OFFLINE_RESULT='+json.dumps(dict(tests=r.testsRun,failures=len(r.failures),errors=len(r.errors),skips=len(r.skipped),layer_a=layer(all_ids-real),layer_b_work_filesystem=layer(real))))
sys.exit(not r.wasSuccessful())
"""
        completed=subprocess.run((sys.executable,'-B','-I','-c',code,str(root)),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=90,env=env,cwd=root,check=False)
        combined=(completed.stderr+completed.stdout).decode('utf-8','replace').replace(str(root),'<OFFLINE_EXPORT>')
        result_lines=[line for line in completed.stdout.decode().splitlines() if line.startswith('OFFLINE_RESULT=')]
        if len(result_lines)!=1:raise SystemExit('Offline runner did not produce its result record.')
        result=json.loads(result_lines[0].split('=',1)[1])
    report={'schema':'loopn.scope-a-recovery-offline-verification.v1','environment':'WORK_LINUX_UNIT_AND_LIMITED_FILESYSTEM',
        'exact_artifact_sha256':sha(artifact_raw),'recovery_plan_sha256':sha(plan_raw),
        'tests_sha256':sha((package/'test_scope_a_recovery.py').read_bytes()),'runner_sha256':sha((package/'run_offline_tests.py').read_bytes()),
        'unchanged_baseline_archive_sha256':ARCHIVE_SHA,'verified_source_files':63,'verified_operational_files':62,
        **result,'passed':completed.returncode==0 and not any(result[k] for k in ('failures','errors','skips')),
        'real_work_checks':['read-only standard root-owned sticky Work /var/tmp capacity query','frozen artifact and source hashes','temporary descriptor filesystem IO','exclusive durable records and interruption preservation','trusted Python subprocess deadlines and pipe limits'],
        'mocked_boundaries':['UID/GID ownership and role metadata','three unavailable large runtime blobs','host identity/package/systemd queries','Unix socket syscalls and peer credentials (simulated, no native compatibility evidence)','temporary service and Podman operation'],
        'representative_container_tested':False,'disposable_vm_tested':False,
        'privileged_execution_ready':False,'release_disposition':'REVIEW_ONLY_ENVIRONMENT_GAPS',
        'test_execution_successful':completed.returncode==0,
        'ubuntu_acceptance_performed':False,'image_pull_performed':False,'services_launched':False,
        'authentication_started':False,'native_execution_enabled':False,'hosted_ci_executed':False,'additional_spend':0}
    args.output_dir.mkdir(mode=0o700,parents=False)
    (args.output_dir/'offline_verification.json').write_text(json.dumps(report,sort_keys=True,indent=2)+'\n')
    (args.output_dir/'offline_test_results.txt').write_text(combined)
    print(json.dumps({'passed':report['passed'],**result,'ubuntu_acceptance_performed':False},sort_keys=True))
    return 0 if report['passed'] else 2 if completed.returncode==0 else 1

if __name__=='__main__':raise SystemExit(main())
