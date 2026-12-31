"""升级失败门槛、续办及下载边界。所有场景使用临时目录/合成值。"""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import hashlib
import pytest

sys.path.insert(0,str(Path(__file__).parent))
from upgrade_ops.core import Halt,Runner,atomic,lock,download,sha
from upgrade_ops.workflow import Workflow


def test_atomic_checkpoint_is_private_and_refuses_links(tmp_path):
    path=tmp_path/'state.json';atomic(path,{'stage':'backup','exit':0})
    assert json.loads(path.read_text())['exit']==0 and path.stat().st_mode&0o777==0o600
    link=tmp_path/'link';link.symlink_to(path)
    with pytest.raises(Halt):atomic(link,'no')
    assert json.loads(path.read_text())['exit']==0


def test_single_host_exclusion(tmp_path):
    with lock(tmp_path/'lock'):
        with pytest.raises(Halt):
            with lock(tmp_path/'lock'):pass


def test_dual_stream_logs_never_emit_sensitive_output(tmp_path):
    runner=Runner(tmp_path,tmp_path/'logs')
    p=runner.run([sys.executable,'-c',"import sys;print('synthetic-secret');print('sql-sensitive',file=sys.stderr)"],op='fixture')
    assert p.returncode==0
    out=(tmp_path/'logs/stdout.jsonl').read_text();err=(tmp_path/'logs/stderr.jsonl').read_text()
    assert 'synthetic-secret' not in out and 'sql-sensitive' not in err
    assert json.loads(out)['bytes']>0 and json.loads(err)['bytes']>0
    assert json.loads(err)['exit']==0


def test_bounded_command_timeout_leaves_failure_evidence(tmp_path):
    runner=Runner(tmp_path,tmp_path/'logs')
    with pytest.raises(Halt,match='timeout'):runner.run([sys.executable,'-c','import time;time.sleep(3)'],op='timeout_fixture',timeout=.05)
    assert json.loads((tmp_path/'logs/stderr.jsonl').read_text())['exit']==124


@pytest.fixture
def ranged(tmp_path):
    body=b'cw2-official-content'*5000
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_GET(self):
            value=self.headers.get('Range');start=int(value.split('=')[1].split('-')[0]) if value else 0
            end=int(value.split('-')[1]) if value and value.split('-')[1] else len(body)-1
            self.send_response(206 if value else 200)
            self.send_header('Content-Range',f'bytes {start}-{min(end,len(body)-1)}/{len(body)}');self.end_headers();self.wfile.write(body[start:end+1])
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    yield {'name':'fixture.tar.gz','size':len(body),'digest':'sha256:'+hashlib.sha256(body).hexdigest(),'browser_download_url':f'http://127.0.0.1:{server.server_port}/fixture'},body
    server.shutdown();thread.join()


def test_resume_ranges_and_official_checksum(tmp_path,ranged):
    asset,body=ranged;partial=tmp_path/'fixture.tar.gz.partial';partial.write_bytes(body[:1024])
    runner=Runner(tmp_path,tmp_path/'logs');target=download(asset,tmp_path,[],runner)
    assert target.read_bytes()==body and not partial.exists()
    assert download(asset,tmp_path,[],runner)==target
    assert json.loads((tmp_path/'fixture.tar.gz.sources.json').read_text())['official_sample_sha256']==hashlib.sha256(body[:65536]).hexdigest()


def test_full_length_bad_partial_never_becomes_official(tmp_path,ranged):
    asset,body=ranged;(tmp_path/'fixture.tar.gz.partial').write_bytes(b'x'*len(body))
    with pytest.raises(Halt,match='digest'):download(asset,tmp_path,[],Runner(tmp_path,tmp_path/'logs'))
    assert not (tmp_path/'fixture.tar.gz').exists()


def wf(tmp_path):
    return Workflow(tmp_path,{'project':'synthetic','backup_root':str(tmp_path/'jobs'),'engine_id':'synthetic'},tmp_path/'jobs/upgrade-fixture')


def test_failed_backup_restores_service_and_never_completes(tmp_path,monkeypatch):
    workflow=wf(tmp_path);workflow.state['minimum_bytes']=1
    events=[]
    monkeypatch.setattr(workflow,'probe',lambda *a,**kw: {'database_bytes':1,'upload_bytes':1,'upload_free_bytes':10**10} if a[0]==['capacity'] else (_ for _ in ()).throw(Halt('injected_dump_failure')))
    monkeypatch.setattr(workflow,'stop_old',lambda:events.append('stop'))
    monkeypatch.setattr(workflow,'restart_old',lambda:events.append('restore'))
    with pytest.raises(Halt):workflow.backup()
    assert events==['stop','restore'] and not (workflow.job/'backup/complete.json').exists()


def test_open_intent_never_automatically_overwrites_new_business(tmp_path):
    workflow=wf(tmp_path);workflow.state['opened_intent']=True
    with pytest.raises(Halt,match='manual_recovery'):workflow.recover()


def test_checkpoint_does_not_claim_running_stage_passed(tmp_path):
    workflow=wf(tmp_path)
    with pytest.raises(Halt):workflow.stage('clone',lambda:(_ for _ in ()).throw(Halt('fault')))
    value=json.loads(workflow.state_path.read_text())
    assert value['stages']['clone']['status']=='failed' and not (workflow.job/'completed.json').exists()


def test_retain_only_three_restored_points_and_preserve_failed_diagnostics(tmp_path):
    workflow=wf(tmp_path);workflow.job.mkdir(parents=True,exist_ok=True)
    dirs=[]
    for n in range(5):
        d=workflow.job.parent/f'upgrade-{n}';b=d/'backup';b.mkdir(parents=True);(b/'file').write_text('synthetic')
        atomic(b/'complete.json',{'owner':'synthetic:synthetic','restore_verified':True,'checksums':{'file':sha(b/'file')}})
        atomic(d/'checkpoint.json',{'status':'completed'})
        (d/'log.json').write_text('{}');dirs.append(d)
    b=workflow.job/'backup';b.mkdir();(b/'file').write_text('current')
    atomic(b/'complete.json',{'owner':'synthetic:synthetic','restore_verified':True,'checksums':{'file':sha(b/'file')}})
    failed=workflow.job.parent/'upgrade-failed';failed.mkdir();(failed/'evidence').write_text('preserve')
    workflow.retain()
    assert sum((d/'backup').exists() for d in [*dirs,workflow.job])==3
    assert all((d/'log.json').exists() for d in dirs) and (failed/'evidence').exists()


def test_same_stage_cannot_enter_a_third_failed_attempt(tmp_path):
    workflow=wf(tmp_path)
    for _ in range(2):
        with pytest.raises(Halt):workflow.stage('dump',lambda:(_ for _ in ()).throw(Halt('injected')))
    with pytest.raises(Halt,match='failed_twice'):workflow.stage('dump',lambda:None)
    assert workflow.state['stages']['dump']['attempts']==2


def test_https_mirror_registration_is_normalized_to_fixed_docker_reference():
    from upgrade_ops.core import registry_reference
    official='ghcr.io/lsgoodlionel/cw2-backend@sha256:'+'a'*64
    assert registry_reference('https://mirror.example:5443/cache',official)=='mirror.example:5443/cache/lsgoodlionel/cw2-backend@sha256:'+'a'*64
    with pytest.raises(Halt):registry_reference('http://mirror.example',official)
    with pytest.raises(Halt):registry_reference('https://user:secret@mirror.example',official)


def test_unchecked_timeout_returns_124_for_fallback(tmp_path):
    runner=Runner(tmp_path,tmp_path/'logs')
    p=runner.run([sys.executable,'-c','import time;time.sleep(2)'],op='pull',timeout=.05,check=False)
    assert p.returncode==124


def test_allowlisted_diagnostics_do_not_store_upstream(tmp_path):
    runner=Runner(tmp_path,tmp_path/'logs')
    runner.event('native_restore',1,b'',b'FATAL: password authentication failed for user secret-user postgresql://secret',.1)
    record=json.loads((tmp_path/'logs/stderr.jsonl').read_text())
    assert record['diagnosis']==['authentication_failed']
    detail=tmp_path/'logs/diagnostics'/(record['diagnostic_id']+'.json')
    assert detail.stat().st_mode&0o777==0o600
    assert json.loads(detail.read_text())['lines'][0]['categories']==['authentication_failed']
    assert 'secret' not in detail.read_text() and 'secret' not in json.dumps(record)


@pytest.mark.parametrize('subnet,occupied,error',[
    ('172.30.137.0/28','172.30.0.0/16','clone_subnet_conflict'),
    ('127.0.0.0/28',None,'invalid_clone_subnet'),
    ('fd00::/64',None,'invalid_clone_subnet'),
    ('172.30.137.1/28',None,'invalid_clone_subnet'),
    (None,'172.30.0.0/16','clone_subnet_exhausted'),
])
def test_clone_network_rejects_conflicts_before_creation(tmp_path,subnet,occupied,error):
    w=Workflow(tmp_path,{'project':'synthetic','clone_subnet':subnet},tmp_path/'job')
    calls=[]
    def run(args,op,**kw):
        calls.append(args)
        return subprocess.CompletedProcess(args,0,b'network-id\n',b'')
    w.run=run
    w.js=lambda args,op: ([{'IPAM':{'Config':[{'Subnet':occupied}] if occupied else []}}] if op=='network_subnets' else [])
    with pytest.raises(Halt,match=error):w.create_clone_network()
    assert not any('create' in args for args in calls)


def test_clone_network_checks_routes_and_scopes_explicit_subnet(tmp_path):
    w=Workflow(tmp_path,{'project':'synthetic','clone_subnet':'172.30.137.0/28'},tmp_path/'job')
    calls=[]
    w.run=lambda args,op,**kw: (calls.append(args) or subprocess.CompletedProcess(args,0,b'id',b''))
    w.js=lambda args,op: [] if op=='network_subnets' else [{'dst':'172.30.137.0/28'}]
    with pytest.raises(Halt,match='conflict'):w.create_clone_network()
    w.js=lambda args,op: []
    w.create_clone_network()
    assert calls[-1]==['docker','network','create','--internal','--subnet','172.30.137.0/28','--label','cw2.upgrade.job='+w.state['id'],w.prefix+'_net']


def test_registry_timeout_uses_official_offline_and_resume_skips_same_pull(tmp_path,monkeypatch):
    import tarfile
    workflow=wf(tmp_path)
    commit='1'*40;tag='v2.0.99';ref='ghcr.io/lsgoodlionel/cw2-backend@sha256:'+'2'*64
    names=[f'CW2-backend-{tag}-linux-amd64'+ext for ext in ('.json','.tar.gz')]
    workflow.state.update(release={'commit':commit,'tag':tag,'assets':{n:{'name':n} for n in names}},
                          images={'backend':{'config':'sha256:'+'3'*64,'ref':ref}})
    operations=[];assets=[]
    script=tmp_path/'runtime.py';script.write_text('# fixture')
    def run(args,op,**kw):
        operations.append(op)
        if op=='target_source':
            with tarfile.open(kw['output'],'w') as tar:tar.add(script,arcname='scripts/upgrade-runtime.py')
        if op=='fixed_child_pull':
            return workflow.runner.run([sys.executable,'-c','import time;time.sleep(1)'],op=op,timeout=.05,check=False)
        return subprocess.CompletedProcess(args,int(op in ('cache_lookup','registry_probe')),
                                          commit.encode() if op=='tag_sha' else b'',b'')
    monkeypatch.setattr(workflow,'run',run)
    monkeypatch.setattr(workflow,'verify_image',lambda image:operations.append('verify'))
    monkeypatch.setattr('upgrade_ops.workflow.download',lambda asset,*args:assets.append(asset['name']))
    workflow.acquire()
    assert operations[-2:]==['official_offline_load','verify'] and assets==names
    assert json.loads(workflow.state_path.read_text())['pull_attempts']['backend'][0]['exit']==124
    workflow.acquire()
    assert operations.count('fixed_child_pull')==1 and operations.count('official_offline_load')==2


def test_private_override_is_bound_at_each_compose_call(tmp_path, monkeypatch):
    workflow=wf(tmp_path)
    for name in ('.env','docker-compose.yml'):
        atomic(workflow.root/name,'')
    overlay=workflow.root/'docker-compose.override.yml'
    atomic(overlay,'services: {}\n')
    monkeypatch.setattr(workflow,'run',lambda *a,**k:subprocess.CompletedProcess([],0,b'?? docker-compose.override.yml\n'))
    workflow.clean_checkout()
    hashes=workflow.configuration_hashes()
    rollback=workflow.job/'old-images.json'
    args=workflow.dc('config',override=rollback)
    assert [args[i+1] for i,x in enumerate(args) if x=='-f']==[
        str(workflow.root/'docker-compose.yml'),str(overlay),str(rollback)]
    atomic(overlay,'services: {backend: {}}\n')
    assert workflow.configuration_hashes()!=hashes
    overlay.chmod(0o644)
    with pytest.raises(Halt,match='private_compose_override'):workflow.dc('config')
    overlay.unlink();overlay.symlink_to(workflow.root/'docker-compose.yml')
    with pytest.raises(Halt,match='unsafe_compose_override'):workflow.clean_checkout()


def test_resolved_compose_must_preserve_running_retention_binding(tmp_path):
    workflow=wf(tmp_path)
    workflow.profile.update(uploads_volume='uploads',db_volume='pg')
    target='/data/deletion-journal'
    env={'CW_DELETION_JOURNAL_DIR':target,'CW_DELETION_DEPLOYMENT_ID':'synthetic-deployment','AUTH_SECRET':'synthetic-only'}
    backend={'Config':{'Env':[f'{k}={v}' for k,v in env.items()]},
             'Mounts':[{'Destination':target,'Name':'dedicated','Type':'volume','RW':True}]}
    binding=workflow.journal_binding(backend)
    mount={'source':'journal','target':target,'type':'volume'}
    config={'services':{'backend':{'environment':dict(env),'volumes':[mount]}},
            'volumes':{'journal':{'name':'dedicated','external':True}}}
    workflow.guard_journal_compose(backend,config,binding)
    for key in ('AUTH_SECRET','CW_DELETION_DEPLOYMENT_ID'):
        config['services']['backend']['environment'][key]='drift'
        with pytest.raises(Halt):workflow.guard_journal_compose(backend,config,binding)
        config['services']['backend']['environment'][key]=env[key]
    mount['read_only']=True
    with pytest.raises(Halt,match='mount_drift'):workflow.guard_journal_compose(backend,config,binding)
    backend['Mounts'][0]['Name']='uploads'
    with pytest.raises(Halt,match='separate_named_volume'):workflow.journal_binding(backend)


def test_native_registry_preserves_excluded_backup(tmp_path):
    from types import SimpleNamespace
    from upgrade_ops.core import Halt, atomic, sha
    from upgrade_ops.native_point import BASE, check_point, retain_fixed_points, verify_points

    root = tmp_path / 'deployment'
    root.mkdir()
    base = tmp_path / 'points'
    base.mkdir(mode=0o700)
    atomic(root / '.cw2-upgrade.json', {'backup_root': str(base), 'engine_id': 'test', 'project': 'cw'})
    commit = 'a' * 40
    atomic(root / '.deployed_sha', commit)
    old_a, old_b, bad, new, current = [f'upgrade-20261228T01000{i}Z-abcdef0{i}' for i in range(5)]
    for name in (old_a, old_b, bad, new, current):
        job = base / name
        job.mkdir(mode=0o700)
        backup = job / 'backup'
        backup.mkdir(mode=0o700)
        for filename in BASE:
            atomic(backup / filename, (commit if filename == '.deployed_sha' else 'synthetic') + '\n')
        atomic(backup / 'complete.json', {'owner': 'test:cw', 'restore_verified': True,
                                      'checksums': {filename: sha(backup / filename) for filename in BASE}})
        state = {'status': 'completed'}
        if name == new:
            state.update(kind='native_rollback', old_sha=commit, old_on_migrated_verified=True,
                         clone_runtime={'raw_restore_verified': True, 'before_first_http_guard': True})
        atomic(job / 'checkpoint.json', state)
    path = base / bad / 'backup/uploads.tar'
    original = path.read_bytes()
    atomic(path, 'damaged synthetic archive')
    marker_path = base / bad / 'backup/complete.json'
    marker = marker_path.read_bytes()

    atomic(base / current / 'checkpoint.json', {'status': 'running'})
    assert verify_points(root, new, {bad}) == [new, old_b, old_a]
    with pytest.raises(Halt, match='native_point_digest_mismatch'):
        check_point(base / bad, 'test:cw')
    # Mark the protected archive valid again; the rotator must still ignore it.
    atomic(path, original.decode())
    target = SimpleNamespace(profile={'engine_id': 'test'}, project='cw', job=base / current,
                             state={'status': 'running'}, save=lambda: None)
    retain_fixed_points(target, {bad})
    assert marker_path.read_bytes() == marker and path.read_bytes() == original
    assert not (base / old_a / 'backup').exists()
    assert target.state['retained_backups'] == [current, new, old_b]

    atomic(base / new / 'backup/uploads.tar', 'other damaged archive')
    with pytest.raises(Halt, match='three_verified_native_points_required'):
        verify_points(root, new, {bad})


@pytest.mark.parametrize("producer_exit", [0, 1])
def test_native_uploads_publishes_only_complete_output(tmp_path, producer_exit):
    target = tmp_path / "uploads.tar"
    target.write_bytes(b"previous archive")
    runner = Runner(tmp_path, tmp_path / "logs")
    command = [sys.executable, "-c",
               f"import sys; sys.stdout.buffer.write(b'new archive'); sys.exit({producer_exit})"]
    result = runner.run(command, op="native_uploads", output=target, check=False)
    assert result.returncode == producer_exit
    assert target.read_bytes() == (b"previous archive" if producer_exit else b"new archive")
    assert not list(tmp_path.glob(".uploads-*"))
    if not producer_exit:
        assert target.stat().st_mode & 0o777 == 0o600


def test_native_uploads_timeout_leaves_no_archive(tmp_path):
    target = tmp_path / "uploads.tar"
    runner = Runner(tmp_path, tmp_path / "logs")
    with pytest.raises(Halt, match="bounded_command_timeout"):
        runner.run([sys.executable, "-c", "import time; print('partial', flush=True); time.sleep(5)"],
                   op="native_uploads", output=target, timeout=.2)
    assert not target.exists()
    assert not list(tmp_path.glob(".uploads-*"))


def test_clone_postgres_override_is_pinned_only_for_new_upgrade_job(tmp_path):
    script = Path(__file__).parent / 'safe-upgrade.py'
    for extra, reason in [
        (['--resume','--clone-postgres-image','sha256:'+'b'*64], 'clone_postgres_image_requires_new_upgrade_job'),
        (['--start','--clone-postgres-image','postgres:16-alpine'], 'clone_postgres_fixed_image_id_required'),
    ]:
        result = subprocess.run([sys.executable,str(script),'--app-dir',str(tmp_path),*extra],
                                capture_output=True, text=True, check=False)
        assert result.returncode == 1 and json.loads(result.stderr)['reason'] == reason


def test_clone_postgres_identity_keeps_original_db_and_locks_expected_version(tmp_path, monkeypatch):
    workflow = wf(tmp_path)
    source, candidate = ('sha256:'+letter*64 for letter in 'ab')
    workflow.state['old'] = {'db': {'Id':'production-db','Image':source}}
    assert workflow.clone_postgres_identity(source) is None
    workflow.state['requested_clone_postgres_image'] = candidate
    versions = {source:['16','16.14','amd64'],candidate:['16','16.16','amd64']}

    def inspect(args, op, **kwargs):
        major, version, platform = versions[args[-1]]
        return [{'Id':args[-1],'Os':'linux','Architecture':platform,
                 'Config':{'Env':[f'PG_MAJOR={major}',f'PG_VERSION={version}']}}]

    monkeypatch.setattr(workflow,'js',inspect)
    expected = workflow.clone_postgres_identity(source)
    assert expected['image_id'] == candidate and expected['server_version_num'] == 160016
    assert json.loads(workflow.state_path.read_text())['clone_postgres_identity'] == expected
    assert workflow.state['old']['db']['Image'] == source
    for value, error in [
        (['16','16.16','arm64'],'major_mismatch'),
        (['17','17.1','amd64'],'major_mismatch'),
        (['16','16.12','amd64'],'minor_downgrade'),
        (['16','16.17','amd64'],'identity_changed'),
        (['16','unknown','amd64'],'metadata_invalid'),
    ]:
        versions[candidate] = value
        with pytest.raises(Halt, match=error):
            workflow.clone_postgres_identity(source)


def test_clone_postgres_rejects_production_volume_or_wrong_runtime_before_restore(tmp_path, monkeypatch):
    from types import SimpleNamespace
    workflow = wf(tmp_path)
    image = 'sha256:'+'b'*64
    network = workflow.prefix+'_net'
    mount = {'Type':'volume','Name':'production-db','Destination':'/var/lib/postgresql/data'}
    monkeypatch.setattr(workflow,'inspect',lambda name: {
        'Image':image,'HostConfig':{},'Mounts':[mount],
        'NetworkSettings':{'Networks':{network:{}}}})
    monkeypatch.setattr(workflow,'js',lambda *a,**k: [
        {'Internal':True,'Labels':{'cw2.upgrade.job':workflow.state['id']}}])
    number = b'160014'
    monkeypatch.setattr(workflow,'run',lambda *a,**k: SimpleNamespace(stdout=number))
    identity = {'server_version_num':160016}
    with pytest.raises(Halt, match='exposure_or_image_mismatch'):
        workflow.verify_clone_postgres('isolated',image,identity)
    mount['Name'] = workflow.prefix+'_pg'
    with pytest.raises(Halt, match='runtime_version_mismatch'):
        workflow.verify_clone_postgres('isolated',image,identity)
    number = b'160016'
    workflow.verify_clone_postgres('isolated',image,identity)
    assert workflow.state['clone_postgres_runtime']['image_id'] == image


def test_fixed_postgres_clone_stamp_required_before_stopping_production(tmp_path, monkeypatch):
    workflow = wf(tmp_path)
    workflow.state['requested_clone_postgres_image'] = 'sha256:'+'b'*64
    monkeypatch.setattr(workflow,'verify_backup',lambda: {'restore_verified':True})
    monkeypatch.setattr(workflow,'stop_old',lambda: pytest.fail('cannot stop source on incomplete rehearsal'))
    with pytest.raises(Halt, match='fixed_postgres_rehearsal_required'):
        workflow.switch()


def test_crashed_postgres_records_exit_and_recovers_old_service(tmp_path, monkeypatch):
    from types import SimpleNamespace
    workflow = wf(tmp_path)
    workflow.state['source_stopped'] = True
    monkeypatch.setattr(workflow,'run',lambda *a,**k: SimpleNamespace(returncode=1,stdout=b''))
    monkeypatch.setattr(workflow,'inspect',lambda name: {
        'State':{'Status':'exited','ExitCode':139,'OOMKilled':False}})
    restarted = []
    monkeypatch.setattr(workflow,'restart_old',lambda: restarted.append(True))
    with pytest.raises(Halt, match='isolated_postgres_exited_before_ready'):
        workflow.stage('clone',lambda: workflow.wait_postgres('isolated','fixture'))
    workflow.recover()
    state = json.loads(workflow.state_path.read_text())
    assert state['clone_postgres_start_failure'] == {'exit_code':139,'oom_killed':False}
    assert state['stages']['clone']['status'] == 'failed'
    assert restarted == [True] and state['status'] == 'stopped_old_service_restored'
    assert not state.get('cut_intent')


def test_backup_verification_records_exact_mismatch_without_rewriting_registration(tmp_path):
    from upgrade_ops.backup_check import describe_backup
    workflow = wf(tmp_path)
    backup = workflow.job/'backup'
    backup.mkdir(parents=True)
    for name in workflow.required_backup_files():
        (backup/name).write_bytes(b'fixture backup content')
    marker = backup/'complete.json'
    hashes = {name:sha(backup/name) for name in workflow.required_backup_files()}
    atomic(marker, {'owner':'synthetic:synthetic','checksums':hashes,'restore_verified':False})
    assert not workflow.verify_backup()['restore_verified']
    old_marker = marker.read_bytes()
    (backup/'application.zip').write_bytes(b'changed backup content')
    with pytest.raises(Halt, match='backup_checksum_mismatch'):
        workflow.verify_backup()
    evidence = workflow.job/'logs'/workflow.state['backup_verification_evidence']
    result = json.loads(evidence.read_text())
    mismatch, = [member for member in result['members'] if member['status']!='match']
    assert mismatch['name']=='application.zip' and mismatch['actual_sha256']!=mismatch['expected_sha256']
    assert marker.read_bytes()==old_marker and not workflow.state.get('cut_intent')
    before = {path.name:path.stat().st_mtime_ns for path in backup.iterdir()}
    assert describe_backup(backup,workflow.required_backup_files(),owner='synthetic:synthetic')[0]['reason']=='backup_checksum_mismatch'
    assert before=={path.name:path.stat().st_mtime_ns for path in backup.iterdir()}


def test_backup_registration_cannot_be_changed_to_match_modified_archive(tmp_path):
    workflow = wf(tmp_path)
    backup = workflow.job/'backup'
    backup.mkdir(parents=True)
    for name in workflow.required_backup_files():
        (backup/name).write_bytes(b'original content')
    marker = backup/'complete.json'
    data = {'owner':'synthetic:synthetic','checksums':{
        name:sha(backup/name) for name in workflow.required_backup_files()},'restore_verified':False}
    atomic(marker,data)
    workflow.verify_backup()
    (backup/'uploads.tar').write_bytes(b'replacement content')
    data['checksums']['uploads.tar']=sha(backup/'uploads.tar')
    atomic(marker,data)
    with pytest.raises(Halt,match='backup_registration_changed'):
        workflow.verify_backup()
    result=json.loads((workflow.job/'logs'/workflow.state['backup_verification_evidence']).read_text())
    assert all(member['status']=='match' for member in result['members'])
    assert result['registered_checksums_sha256']!=workflow.state['registered_backup_checksums']


def test_diagnose_existing_task_is_read_only_and_names_problem(tmp_path):
    from upgrade_ops.backup_check import required_members

    base = tmp_path/'jobs'
    job = base/'upgrade-20261231T075216Z-9569f9e6'
    backup = job/'backup'
    backup.mkdir(parents=True)
    state = {'old_sha':'fixture','phase':'clone'}
    atomic(tmp_path/'.cw2-upgrade.json',{'backup_root':str(base),'engine_id':'fixture','project':'fixture'})
    atomic(job/'checkpoint.json',state)
    for name in required_members(state):
        atomic(backup/name,'fixture bytes')
    atomic(backup/'complete.json',{'owner':'fixture:fixture','restore_verified':False,
        'checksums':{name:sha(backup/name) for name in required_members(state)}})
    (backup/'uploads.tar').write_bytes(b'replaced fixture bytes')
    before={path.relative_to(job):path.stat().st_mtime_ns for path in job.rglob('*')}
    script=Path(__file__).parent/'safe-upgrade.py'
    result=subprocess.run([sys.executable,str(script),'--app-dir',str(tmp_path.resolve()),
        '--diagnose-backup','--job',str(job)],capture_output=True,text=True,check=False)
    assert result.returncode==1
    report=json.loads(result.stdout)
    assert report['reason']=='backup_checksum_mismatch'
    assert [row['name'] for row in report['members'] if row['status']!='match']==['uploads.tar']
    assert before=={path.relative_to(job):path.stat().st_mtime_ns for path in job.rglob('*')}


def test_archive_reader_verifies_actual_input_before_extracting(tmp_path):
    import io
    import tarfile
    from upgrade_ops.restore_archive import RejectedArchive, restore

    def archive(name, value):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w') as bundle:
            entry = tarfile.TarInfo(name)
            entry.size = len(value)
            bundle.addfile(entry,io.BytesIO(value))
        return stream.getvalue()

    correct = archive('sample.bin',b'original bytes')
    replacement = archive('sample.bin',b'replaced bytes')
    assert len(correct)==len(replacement)
    registered = hashlib.sha256(correct).hexdigest()
    with pytest.raises(RejectedArchive,match='input_mismatch'):
        restore(io.BytesIO(replacement),tmp_path,len(correct),registered)
    assert list(tmp_path.iterdir()) == []

    escape = archive('../outside.bin',b'fixture')
    with pytest.raises(RejectedArchive,match='unsafe_backup_tar'):
        restore(io.BytesIO(escape),tmp_path,len(escape),hashlib.sha256(escape).hexdigest())
    assert list(tmp_path.iterdir()) == []

    assert restore(io.BytesIO(correct),tmp_path,len(correct),registered) == {
        'sha256':registered,'bytes':len(correct)}
    assert (tmp_path/'sample.bin').read_bytes() == b'original bytes'
