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
