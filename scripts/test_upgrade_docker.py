"""显式隔离Docker验收：缓存镜像挂载候选源码，不能冒充正式Release镜像。"""
import json
import os
from pathlib import Path
import secrets
import subprocess
import time
import pytest

pytestmark=pytest.mark.skipif(os.environ.get('CW_UPGRADE_DOCKER_TEST')!='1',reason='explicit isolated Docker acceptance only')
ROOT=Path(__file__).resolve().parents[1]
API_IMAGE=os.environ.get('CW_UPGRADE_TEST_IMAGE','cw2-auth-return-test:local')


def command(args,input=None,check=True):
    p=subprocess.run(args,input=input,capture_output=True,timeout=180)
    if check and p.returncode:raise AssertionError('isolated command failed: '+str(args[:3])+' '+p.stderr.decode()[-1000:])
    return p


@pytest.fixture(scope='module')
def isolated_stack(tmp_path_factory):
    directory=tmp_path_factory.mktemp('cw-upgrade-evidence');prefix='cwug'+secrets.token_hex(5)
    env=directory/'clone.env';env.write_text('POSTGRES_USER=cw_upgrade\nPOSTGRES_PASSWORD=synthetic-only\nPOSTGRES_DB=cw_upgrade_acceptance\n');env.chmod(0o600)
    names=[]
    for kind in ('net','uploads','pg'):
        command(['docker','network' if kind=='net' else 'volume','create',*(['--internal'] if kind=='net' else []),prefix+'_'+kind])
    try:
        command(['docker','run','-d','--pull','never','--name',prefix+'_db','--network',prefix+'_net','--network-alias','db','--env-file',str(env),'-v',prefix+'_pg:/var/lib/postgresql/data','postgres:16-alpine']);names.append(prefix+'_db')
        from upgrade_ops.workflow import Workflow
        readiness=Workflow(ROOT,{'project':'synthetic'},directory/'readiness')
        readiness.prefix=prefix
        readiness.wait_postgres('cw_upgrade_acceptance','entrypoint_ready')
        values=['DATABASE_URL=postgresql+psycopg://cw_upgrade:synthetic-only@db:5432/cw_upgrade_acceptance','UPLOAD_DIR=/data/uploads','CW_UPGRADE_ISOLATED=1','CW_UPGRADE_APP_ROOT=/workspace/backend',
            'PYTHONPATH=/workspace/backend','DEPLOY_MODE=saas','AUTH_SECRET=synthetic-upgrade-only','ADMIN_PASSWORD=','ERROR_REPORT_ENABLED=false','ALLOW_SELF_REGISTRATION=false','CW_CLONE_API='+prefix+'_api']
        def base(detach=False):
            args=['docker','run',*(['-d','--name',prefix+'_api'] if detach else ['--rm']), '--pull','never','--network',prefix+'_net','-w','/workspace/backend','-v',str(ROOT)+':/workspace:ro','-v',prefix+'_uploads:/data/uploads','-v',str(directory)+':/evidence']
            for value in values:args+=['-e',value]
            return args+[API_IMAGE]
        def python(code):return command(base()+['python','-c',code]).stdout
        def probe(action):return json.loads(command(base()+['python','/workspace/scripts/upgrade-runtime.py',*action]).stdout)
        python("from app import main;from app.init_db import init_db;init_db()")
        # Simulate the pre-upgrade schema with original tenant and approval rows.
        python("from app.database import engine;from sqlalchemy import text;\nwith engine.begin() as c:\n for n in ('renewal_cycles','subscription_renewals','registration_agreements','refund_settlements','data_lifecycle_requests'):c.execute(text('DROP TABLE '+n))\n for n in ('tenants','users'):c.execute(text('ALTER TABLE '+n+' DROP COLUMN lifecycle_ref'))\n c.execute(text('ALTER TABLE workflow_instances DROP COLUMN counterparty_change'))")
        yield directory,prefix,base,python,probe,names
    finally:
        for name in names:command(['docker','rm','-f',name],check=False)
        for kind in ('uploads','pg'):command(['docker','volume','rm',prefix+'_'+kind],check=False)
        command(['docker','network','rm',prefix+'_net'],check=False)


def test_raw_pg_restore_exactly_preserves_old_ids_and_files(isolated_stack):
    directory,prefix,base,python,probe,names=isolated_stack
    python("from pathlib import Path;Path('/data/uploads/synthetic-evidence.txt').write_text('only synthetic evidence')")
    before=probe(['snapshot']);files=probe(['files'])
    raw=command(['docker','exec',prefix+'_db','pg_dump','-U','cw_upgrade','-d','cw_upgrade_acceptance','-Fc']).stdout
    command(['docker','exec',prefix+'_db','createdb','-U','cw_upgrade','cw_upgrade_restore'])
    command(['docker','exec','-i',prefix+'_db','pg_restore','-U','cw_upgrade','-d','cw_upgrade_restore','--exit-on-error','--no-owner','--no-privileges'],input=raw)
    restored=python("from sqlalchemy import create_engine;import runpy,json;m=runpy.run_path('/workspace/scripts/upgrade-runtime.py');print(json.dumps(m['snapshot'](create_engine('postgresql+psycopg://cw_upgrade:synthetic-only@db:5432/cw_upgrade_restore'))))")
    assert json.loads(restored)==before and probe(['files'])==files
    (directory/'raw-before.json').write_text(json.dumps(before))
    corrupt=command(['docker','exec','-i',prefix+'_db','pg_restore','-U','cw_upgrade','-d','cw_upgrade_restore','--exit-on-error'],input=b'corrupt synthetic dump',check=False)
    assert corrupt.returncode!=0


def test_guards_precede_first_http_and_revoke_copied_session(isolated_stack):
    directory,prefix,base,python,probe,names=isolated_stack
    python("from app.database import SessionLocal;from app.platform_backup_models import PlatformBackupSettings as B;db=SessionLocal();db.merge(B(id=1,config={'enabled':True,'fixture':'preserve'}));db.commit()")
    probe(['seed-session']);counts=probe(['guard'])
    assert counts['backup_schedules']==1
    python("from app.database import SessionLocal;from app.platform_backup_models import PlatformBackupSettings as B;assert SessionLocal().get(B,1).config=={'enabled':False,'fixture':'preserve'}")
    assert counts['sessions']>=1
    before=probe(['snapshot']);(directory/'guarded.json').write_text(json.dumps(before))
    command(base(True)+['python','/workspace/scripts/upgrade-runtime.py','serve']);names.append(prefix+'_api')
    def workers():
        p=command(['docker','exec',prefix+'_api','python','-c',"import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/__upgrade_workers',timeout=2).read().decode())"],check=False)
        return json.loads(p.stdout) if p.returncode==0 else None
    for _ in range(45):
        value=workers()
        if value:break
        time.sleep(1)
    assert {'cw-transaction-sync','cw-mail-outbox','cw-alipay-from-messages','platform-backup','subscription-renewal'}<=set(value['threads'])
    info=json.loads(command(['docker','inspect',prefix+'_api']).stdout)[0]
    net=json.loads(command(['docker','network','inspect',prefix+'_net']).stdout)[0]
    assert not info['HostConfig']['PortBindings'] and net['Internal'] and set(info['NetworkSettings']['Networks'])=={prefix+'_net'}
    assert probe(['compare','/evidence/guarded.json'])=={
        'subscription_renewals':0,'renewal_cycles':0,'registration_agreements':0,
        'refund_settlements':0,'data_lifecycle_requests':0,
        'tenants.columns':['lifecycle_ref'],'users.columns':['lifecycle_ref'],
        'workflow_instances.columns':['counterparty_change'],
    }
    assert probe(['session-test'])=={'synthetic_only':True,'old_session':401,'login':200,'new_session':200}
    baseline=probe(['snapshot']);time.sleep(35)
    assert probe(['snapshot'])==baseline
    command(['docker','restart',prefix+'_api'])
    for _ in range(45):
        if workers():break
        time.sleep(1)
    time.sleep(35);assert probe(['snapshot'])==baseline
    assert probe(['tenant-matrix'])=={'mode':'saas','verified_tenants':2,'cross_tenant_status':403}


def test_maintenance_blocks_api_and_all_five_tick_writers(isolated_stack):
    directory,prefix,base,python,probe,names=isolated_stack
    probe(['marker','set','synthetic-owner'])
    status=python("import urllib.request,urllib.error\ntry:urllib.request.urlopen('http://'+__import__('os').environ['CW_CLONE_API']+':8000/api/auth/me')\nexcept urllib.error.HTTPError as e:print(e.code)")
    assert status.strip()==b'503'
    before=probe(['snapshot'])
    python("from app import transaction_worker,mail_worker,billing_notifications,platform_backups,subscription_renewal;from app.database import SessionLocal;transaction_worker.tick();mail_worker.tick();billing_notifications.tick();\nwith SessionLocal() as db:platform_backups.tick(db);subscription_renewal.tick(db)")
    assert probe(['snapshot'])==before
    probe(['marker','clear','synthetic-owner'])
    status=python("import urllib.request,urllib.error\ntry:urllib.request.urlopen('http://'+__import__('os').environ['CW_CLONE_API']+':8000/api/auth/me')\nexcept urllib.error.HTTPError as e:print(e.code)")
    assert status.strip()==b'401'


def test_docker_failure_injections_restore_service_and_block_cutover(isolated_stack,monkeypatch):
    """真实Docker停写后令pg_dump失败，再验证切前新增记录必须停止切换。"""
    from upgrade_ops.workflow import Workflow
    from upgrade_ops.core import Halt,atomic
    directory,prefix,base,python,probe,names=isolated_stack
    # Earlier worker tests leave the clone API connected. This scenario owns a
    # separate writer and must stop that clone before checking PG exclusivity.
    if prefix+'_api' in names:
        command(['docker','stop',prefix+'_api'])
    # This test also works alone; use a synthetic sleeping service as the original writer process.
    source=prefix+'_writer'
    command(base()+['true'])
    writer_args=base();writer_args.remove('--rm')
    writer_args[2:2]=['-d','--name',source]
    command(writer_args+['python','-c','import time;time.sleep(600)']);names.append(source)
    root=directory/'synthetic-deployment';root.mkdir()
    for n,value in {'.env':'ONLY_SYNTHETIC=true\n','docker-compose.yml':'services: {}\n','.deployed_sha':'a'*40,'VERSION':'2.0.33'}.items():atomic(root/n,value)
    job=directory/'fault-job';job.mkdir()
    profile={'project':'synthetic','engine_id':'synthetic','uploads_volume':prefix+'_uploads'}
    workflow=Workflow(root,profile,job)
    image=json.loads(command(['docker','image','inspect',API_IMAGE]).stdout)[0]['Id']
    workflow.state.update(minimum_bytes=1,old={'db':{'Id':prefix+'_db'},'backend':{'Id':source,'Image':image}},network=prefix+'_net',config_hashes={})
    atomic(job/'probe.env','DATABASE_URL=postgresql+psycopg://cw_upgrade:synthetic-only@db:5432/cw_upgrade_acceptance\nUPLOAD_DIR=/data/uploads\nDEPLOY_MODE=saas\nAUTH_SECRET=synthetic-upgrade-only\n')
    def live_probe(action,output=None,**kwargs):
        result=probe(action)
        if output:atomic(output,result);return
        return result
    monkeypatch.setattr(workflow,'probe',live_probe)
    def stop():
        workflow.state['source_stopped']=True;workflow.save();command(['docker','stop',source])
    def restore():
        command(['docker','start',source]);workflow.state['source_stopped']=False;workflow.save()
    monkeypatch.setattr(workflow,'stop_old',stop);monkeypatch.setattr(workflow,'restart_old',restore)
    real_run=workflow.run;inject={'dump':True}
    def run(args,op,**kwargs):
        if op=='native_dump' and inject['dump']:args=[*args[:-1],args[-1]+' --cw-injected-invalid-option']
        return real_run(args,op,**kwargs)
    monkeypatch.setattr(workflow,'run',run)
    before=probe(['snapshot'])
    with pytest.raises(Halt):workflow.backup()
    assert json.loads(command(['docker','inspect',source]).stdout)[0]['State']['Running']
    assert probe(['snapshot'])==before and not (job/'backup/complete.json').exists()
    inject['dump']=False;workflow.backup();meta=workflow.verify_backup();meta['restore_verified']=True;atomic(job/'backup/complete.json',meta)
    python("from app import models;from app.database import SessionLocal;\nwith SessionLocal() as db:db.add(models.Customer(tenant_id=1,name='合成切前新增',party_type='enterprise'));db.commit()")
    with pytest.raises(Halt,match='precut_data_delta'):workflow.switch()
    workflow.recover()
    assert json.loads(command(['docker','inspect',source]).stdout)[0]['State']['Running']
    assert not (job/'completed.json').exists() and not workflow.state.get('cut_intent')
