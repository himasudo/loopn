"""One supervised acceptance driver; no scheduler, installer or native default.

The root supervisor launches this as the separate controller. All actual agent
and verifier work goes through the existing Unix worker/owned-job pipeline.
A failed/unknown stage stops; rerunning never resumes an earlier session.
"""
import argparse
import hashlib
import os
from pathlib import Path
import secrets
import time

from loopn import Controller
from loopn.store import encode, fingerprint
from .acceptance import (Report, catalogue, catalogue_digest, decode_run_plan, checkout_contract,
    EMPTY_TREE, AUTH_TREE, AUTH_PROMPT, ENROLL_PROMPT, PUBLISH_PROMPT, MARKER, MARKER_CONTENT)
from .contracts import BoundaryError, Envelope, require_native_execution


def require_preparation_ready():
    # This checks implementation availability only. Real source custody and a
    # fresh root/TTY session are still required before any effect; no report
    # or compile-time flag promotes the unverified installation to production.
    from .kernel_observation import KernelObserver
    from .code_mode_init import ExecutionWitness
    if not callable(KernelObserver.observation) or not callable(ExecutionWitness.feed):
        raise BoundaryError('trusted observation implementation unavailable')


REPORT_ROOT='/var/lib/loopn-controller/acceptance'
DB='/var/lib/loopn-controller/acceptance/controller.sqlite'


def envelope(plan,name):
    row=dict(plan['envelopes'][name]);row['allowed_paths']=tuple(row['allowed_paths'])
    return Envelope(**row)


def native_components(plan):
    """Construct typed adapters only; constructors do not load credentials."""
    from .worker_daemon import decode_profile
    from .worker import WorkerBinding,UnixWorkerTransport,WorkerBackend
    from .agent_rpc import AgentBackend
    from .podman import OfflineJobPolicy
    from .installation import SOCKET_PATH,WORKER_HOME
    profiles={name:decode_profile(raw) for name,raw in plan['profiles'].items()}
    binding=WorkerBinding(SOCKET_PATH,plan['controller_uid'],plan['worker_uid'])
    jobs=OfflineJobPolicy(WORKER_HOME+'/jobs',memory_bytes=1024*1024*1024,pids=256)
    channel=UnixWorkerTransport(binding)
    return profiles,WorkerBackend(channel),AgentBackend(channel),jobs


def fixed_container(plan,name,profile,backend,jobs):
    """Final-layout source handoff, job, stop and real cgroup receipt."""
    from .podman import JobPlan
    from .supervision import inject_watch_loss
    env=envelope(plan,name);ident=env.attempt_id;deadline=time.time()+env.runtime_seconds
    job=JobPlan(env,profile.identity,jobs,0,EMPTY_TREE.tree_sha,profile.verification.image_digest,
        profile.verification.commands[0],min(env.runtime_seconds,profile.verification.runtime_seconds),False)
    backend.handoff(ident,job,EMPTY_TREE,deadline=deadline)
    backend.source(ident,job,deadline=deadline).require(job,EMPTY_TREE)
    cid=backend.create(ident,job,operation=secrets.token_hex(16),deadline=deadline)
    backend.start(cid,ident=ident,plan=job,operation=secrets.token_hex(16),deadline=deadline)
    if name=='recovery': inject_watch_loss()
    stop=time.monotonic()+12
    while time.monotonic()<stop:
        observed=backend.inspect(ident,job,cid,deadline=deadline)
        if observed is not None and observed.exit_code is not None: break
        time.sleep(.1)
    else: raise BoundaryError('bounded fixed job exit unconfirmed')
    if (name=='isolation' and observed.exit_code!=0 or name=='recovery' and observed.exit_code==0):
        raise BoundaryError('fixed native control result differs')
    backend.remove(cid,ident=ident,plan=job,operation=secrets.token_hex(16),deadline=deadline)
    if backend.inspect(ident,job,cid,deadline=deadline) is not None: raise BoundaryError('owned fixed container removal unconfirmed')
    receipt=backend.drain(ident,job,cid,deadline=deadline)
    receipt.require(ident,job,profile.cgroup_policy_digest)
    return receipt,observed.exit_code


def controlled_client(plan,name,profile,boundary,backend):
    from .agent import AgentPlan
    tree,prompt=(EMPTY_TREE,ENROLL_PROMPT) if name=='enroll' else (AUTH_TREE,AUTH_PROMPT)
    env=envelope(plan,name)
    if name=='enroll': args,invoke=boundary.enrollment_arguments(env,profile)
    else: args,invoke=boundary.arguments(env.attempt_id,env,profile,tree,prompt=prompt)
    job=AgentPlan(env,boundary,tree.tree_sha,invoke,args,time.time()+env.runtime_seconds,False,
        purpose='device_auth' if name=='enroll' else 'engineering')
    first='ENROLL' if name=='enroll' else 'PREPARE'
    if backend.request(job,first,source=tree,prompt=prompt)!={'state':'PREPARED'}: raise BoundaryError('fixed client prepare unconfirmed')
    if backend.request(job,'START')!={'state':'RUNNING'}: raise BoundaryError('fixed client start unconfirmed')
    while time.time()<job.deadline:
        value=backend.request(job,'FINISH')
        if value!={'state':'RUNNING'}: break
        time.sleep(.2)
    else: raise BoundaryError('bounded fixed client did not finish')
    if value.get('state')!='FROZEN': raise BoundaryError('fixed client source/cleanup unavailable')
    from .cgroups import CleanupReceipt
    from .handoff import decode_source
    cleanup=CleanupReceipt(**value['cleanup']);cleanup.require(env.attempt_id,job,boundary.cgroup_policy_digest)
    if decode_source(value['source'])!=tree: raise BoundaryError('fixed control source changed')
    return value


def controlled_publication(plan,profile,boundary,worker,agent,jobs,pins):
    """One real bounded task -> exact frozen verifier -> publisher -> CI wait."""
    from .agent_controller import AgentCoordinator
    from .source import GitHubSourceReader
    from .github import GitHubClient,GitHubHTTP
    from .credential import ControllerToken
    from .journal import EngineeringJournal
    from .jobs import OwnedJobs
    from .verifier import WorkerVerification
    from .publication import Publisher
    from .collector import GitHubCICollector
    from .checkout import ReviewedCheckoutObserver
    from .pipeline import EngineeringPipeline
    env=envelope(plan,'publish')
    with Controller(DB) as controller:
        if controller.generation!=1: raise BoundaryError('acceptance journal already started; no resume')
        from .installation import authorize_pristine_seed
        authorize_pristine_seed(controller,env,profile)
        journal=EngineeringJournal(controller)
        journal.reserve_supervised(env,profile)
        gh=GitHubClient(profile,GitHubHTTP(profile,ControllerToken(plan['controller_uid'])))
        contract=checkout_contract(pins)
        pipeline=EngineeringPipeline(WorkerVerification(OwnedJobs(journal,worker)),Publisher(journal,profile,gh),
            GitHubCICollector(gh,checkout_observer=ReviewedCheckoutObserver(gh,contract)))
        def exact_result(candidate):
            if next((f.content for f in candidate.frozen.files if f.path==MARKER),None)!=MARKER_CONTENT:
                raise BoundaryError('supervised result differs from its exact acceptance text')
        coordinator=AgentCoordinator(journal,profile,boundary,agent,GitHubSourceReader(gh),pipeline,candidate_guard=exact_result)
        coordinator.prepare(env,prompt=PUBLISH_PROMPT)
        until=time.monotonic()+env.runtime_seconds
        while time.monotonic()<until:
            # Before any publication transition, check the one approved result.
            state=controller.db.execute('SELECT state FROM m2_agents WHERE attempt_id=?',(env.attempt_id,)).fetchone()
            if state is not None and state[0]=='READY':
                files=coordinator.candidate(env).frozen.files
                if next((f.content for f in files if f.path==MARKER),None)!=MARKER_CONTENT: raise BoundaryError('supervised result differs from its exact acceptance text')
            result=coordinator.advance(env,jobs,public_summary='Add supervised M2 acceptance marker.')
            if result.state=='AWAITING_MERGE':
                candidate=coordinator.candidate(env)
                if next((f.content for f in candidate.frozen.files if f.path==MARKER),None)!=MARKER_CONTENT:
                    raise BoundaryError('supervised result differs from its exact acceptance text')
                receipt=controller.db.execute('SELECT document FROM m2_ci_receipts WHERE attempt_id=?',(env.attempt_id,)).fetchone()
                return result.head_sha,fingerprint(receipt[0]) if receipt else None
            if result.state not in ('AGENT_RUNNING','WAITING','PENDING','WAITING_CI'): raise BoundaryError('native task requires explicit reconciliation')
            time.sleep(.2 if result.state!='WAITING_CI' else 10)
        raise BoundaryError('supervised task or exact CI exceeded its session budget')


def run(plan,report):
    from .supervision import checkpoint
    from .supervisor import root_read
    from .worker_daemon import decode_client_setup,decode_setup
    from .installation import WORKER_HOME
    profiles,worker,agent,jobs=native_components(plan)
    # The controller cannot traverse worker private policy/auth/runtime. The
    # root-approved run plan includes a non-secret client contract for local
    # deterministic construction, reconstructed by the same decoder.
    from .client_boundary import ClientBoundary
    from .native_policy import CodexClientPolicy
    from .relay import RelayPolicy
    # Frozen contract is read from a root-owned public-to-roles copy, not HOME.
    raw=root_read('/etc/loopn-m2/client.json',32768)
    if hashlib.sha256(raw).hexdigest()!=plan['client_config_sha256']: raise BoundaryError('reviewed client contract changed')
    from .codex import strict_json
    d=strict_json(raw);r=dict(d['relay']);r['hosts']=tuple(r['hosts'])
    boundary=ClientBoundary(worker.binding,CodexClientPolicy(**d['client']),RelayPolicy(**r),jobs,
        profiles['publish'].cgroup_policy_digest,profiles['publish'].worker_process_digest,**d['paths'],helper_digest=d['helper_digest'])
    report.add('PREPARE','PASS','root_bound_source_and_roles_checked')
    if plan['mode']=='initial':
        checkpoint('ISOLATION')
        receipt,code=fixed_container(plan,'isolation',profiles['isolation'],worker,jobs)
        report.add('ISOLATION','PASS','final_layout_fixed_job_and_empty_scope',receipt_digest=fingerprint(receipt.__dict__),exit_code=code)
        checkpoint('RECOVERY')
        receipt,code=fixed_container(plan,'recovery',profiles['recovery'],worker,jobs)
        report.add('RECOVERY_WATCH','PASS','watch_eof_stopped_detached_descendant',receipt_digest=fingerprint(receipt.__dict__),exit_code=code)
        checkpoint('ENROLL')
        controlled_client(plan,'enroll',profiles['enroll'],boundary,agent)
        report.add('ENROLL','PASS','dedicated_device_login_exit_and_private_metadata_checked')
    else:
        report.add('ISOLATION','SKIP','retained_auth_session_does_not_repeat_prior_layout_controls')
        report.add('RECOVERY_WATCH','SKIP','retained_auth_session_does_not_repeat_prior_watch_controls')
        report.add('ENROLL','SKIP','explicitly_approved_retained_dedicated_auth_no_new_login')
    report.add('RECOVERY_REBOOT','MANUAL_REQUIRED','deliberate_sleep_reboot_and_unit_recreation_require_separate_checkpoint')
    checkpoint('AUTH')
    value=controlled_client(plan,'auth',profiles['auth'],boundary,agent)
    witness=value['report'].get('acceptance_witness',{})
    count=witness.get('command_count',0)
    report.add('AUTH_SHELL','PASS' if type(count) is int and count>0 else 'MANUAL_REQUIRED',
        'fixed_command_observed' if type(count) is int and count>0 else 'no_fixed_command_witness',command_count=count if type(count) is int else 0)
    from .supervision import kernel_observations
    kernel=kernel_observations(envelope(plan,'auth'))
    if kernel['unsafe']:raise BoundaryError('unsafe authenticated tool namespace or descriptor observed')
    mode=witness.get('code_mode_observed') is True and kernel['code_mode'] is True
    report.add('AUTH_CODE_MODE','PASS' if mode else 'MANUAL_REQUIRED','fixed_code_mode_command_observed' if mode else 'code_mode_execution_not_observable',code_mode_observed=mode)
    filesystem=kernel['filesystem'] is True
    report.add('AUTH_FILESYSTEM','PASS' if filesystem else 'MANUAL_REQUIRED','kernel_observed_private_builtin_helper' if filesystem else 'builtin_helper_not_observed',filesystem_observed=filesystem)
    checkpoint('REFRESH')
    refresh=witness.get('refresh_observed') is True
    report.add('REFRESH','PASS' if refresh else 'MANUAL_REQUIRED',
        'source_attributed_auth_route_atomic_replacement_and_model_success' if refresh else 'natural_refresh_not_observed',refresh_observed=refresh)
    if not (type(count) is int and count>0 and mode and filesystem and refresh):
        report.add('PUBLISH','SKIP','blocked_by_incomplete_authenticated_acceptance')
        return 3
    checkpoint('PUBLISH')
    from .codex import strict_json
    pins=strict_json(root_read('/opt/loopn/policy/acceptance/m2.pins.json',32768))
    head,ci=controlled_publication(plan,profiles['publish'],boundary,worker,agent,jobs,pins)
    report.add('PUBLISH','PASS','one_verified_pr_waits_for_human_merge',head_sha=head,ci_receipt_digest=ci)
    checkpoint('CLOSE')
    report.add('UNATTENDED','SKIP','production_admission_remains_unimplemented')
    return 0


def main(argv=None):
    parser=argparse.ArgumentParser(description='Finite M2 acceptance; default is an inert catalogue description.')
    parser.add_argument('--run',action='store_true')
    args=parser.parse_args(argv)
    if not args.run:
        print(encode({'schema':'loopn.acceptance-description.v1','catalogue':catalogue(),'native_gate':'CLOSED',
            'readiness':'PREPARED_NOT_INSTALLED_OR_NATIVE_ACCEPTED','installed':False,'executed':False}))
        return 0
    report=None
    try:
        from .supervision import bind_supervised
        from .supervisor import root_read,PLAN
        require_preparation_ready()
        bind_supervised('controller')
        plan=decode_run_plan(root_read(PLAN,2*1024*1024))
        report=Report(source_digest=plan['source_digest'])
        return run(plan,report)
    except (BoundaryError,OSError,ValueError,KeyError,TypeError):
        if report is not None: report.add('SESSION','FAIL','stage_failed_or_outcome_unknown_no_resume')
        return 2
    finally:
        if report is not None:
            try:
                from .supervision import _CURRENT
                report.write(REPORT_ROOT+'/session-'+_CURRENT.permit.identity[:16])
            except (BoundaryError,OSError): pass


if __name__=='__main__': raise SystemExit(main())
