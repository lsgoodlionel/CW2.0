"""显式隔离Docker验收：缓存镜像挂载候选源码，不能冒充正式Release镜像。"""
from contextlib import contextmanager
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
    with stack(tmp_path_factory.mktemp('cw-upgrade-evidence')) as instance:
        yield instance


@contextmanager
def stack(directory, previous_source=None):
    prefix='cwug'+secrets.token_hex(5)
    env=directory/'clone.env';env.write_text('POSTGRES_USER=cw_upgrade\nPOSTGRES_PASSWORD=synthetic-only\nPOSTGRES_DB=cw_upgrade_acceptance\n');env.chmod(0o600)
    names=[]
    volumes=('uploads','pg',*(['journal'] if previous_source else []))
    for kind in ('net',*volumes):
        command(['docker','network' if kind=='net' else 'volume','create',*(['--internal'] if kind=='net' else []),prefix+'_'+kind])
    try:
        command(['docker','run','-d','--pull','never','--name',prefix+'_db','--network',prefix+'_net','--network-alias','db','--env-file',str(env),'-v',prefix+'_pg:/var/lib/postgresql/data','postgres:16-alpine']);names.append(prefix+'_db')
        from upgrade_ops.workflow import Workflow
        readiness=Workflow(ROOT,{'project':'synthetic'},directory/'readiness')
        readiness.prefix=prefix
        readiness.wait_postgres('cw_upgrade_acceptance','entrypoint_ready')
        values=['DATABASE_URL=postgresql+psycopg://cw_upgrade:synthetic-only@db:5432/cw_upgrade_acceptance','UPLOAD_DIR=/data/uploads','CW_UPGRADE_ISOLATED=1','CW_UPGRADE_APP_ROOT=/workspace/backend',
            'PYTHONPATH=/workspace/backend','DEPLOY_MODE=saas','AUTH_SECRET=synthetic-upgrade-only','ADMIN_PASSWORD=','ERROR_REPORT_ENABLED=false','ALLOW_SELF_REGISTRATION=false','CW_CLONE_API='+prefix+'_api']
        if previous_source:
            values+=['CW_DELETION_DEPLOYMENT_ID=isolated-0123456789abcdef','CW_DELETION_JOURNAL_DIR=/data/deletion-journal']
            command(['docker','run','--rm','--pull','never','--network','none','-v',prefix+'_journal:/journal',API_IMAGE,
                     'sh','-ec',"chmod 700 /journal; umask 077; printf 'isolated-0123456789abcdef\n' > /journal/deployment-id"])
        def base(detach=False,previous=False,restored=False):
            args=['docker','run',*(['-d','--name',prefix+'_api'] if detach else ['--rm']), '--pull','never','--network',prefix+'_net','-w','/workspace/backend','-v',str(ROOT)+':/workspace:ro','-v',prefix+'_uploads:/data/uploads','-v',str(directory)+':/evidence']
            if previous:
                args+=['-v',str(previous_source)+'/backend:/workspace/backend:ro']
            if previous_source:
                args+=['-v',prefix+'_journal:/data/deletion-journal:ro']
            for value in values:
                args+=['-e',value.replace('/cw_upgrade_acceptance','/cw_upgrade_restore') if restored and value.startswith('DATABASE_URL=') else value]
            return args+[API_IMAGE]
        def python(code):return command(base()+['python','-c',code]).stdout
        def probe(action):return json.loads(command(base()+['python','/workspace/scripts/upgrade-runtime.py',*action]).stdout)
        if previous_source:
            command(base(previous=True)+['python','-c',"""
from datetime import datetime
from app import main
from app.init_db import init_db
from app.database import SessionLocal
from app.models import User
from app.payment_models import PaymentConfig, PaymentOrder
init_db()
with SessionLocal() as db:
    config=PaymentConfig(provider='alipay',app_id='synthetic-old-app')
    db.add_all([config,User(username='synthetic-preexisting-user',password_hash='!synthetic')])
    db.flush()
    db.add(PaymentOrder(order_no='synthetic-old-order',tenant_id=1,provider='alipay',config_id=config.id,
                        amount_fen=100,plan_code='synthetic',expires_at=datetime(2099,1,1),idempotency_key='synthetic'))
    db.commit()
"""])
        else:
            python("from app import main;from app.init_db import init_db;init_db()")
            # Simulate the pre-upgrade schema with original tenant and approval rows.
            python("from app.database import engine;from sqlalchemy import text;\nwith engine.begin() as c:\n for n in ('renewal_cycles','subscription_renewals','registration_agreements','refund_settlements','data_lifecycle_requests'):c.execute(text('DROP TABLE '+n))\n for n in ('tenants','users'):c.execute(text('ALTER TABLE '+n+' DROP COLUMN lifecycle_ref'))\n c.execute(text('ALTER TABLE workflow_instances DROP COLUMN counterparty_change'))\n c.execute(text('ALTER TABLE payment_configs ALTER COLUMN app_id TYPE VARCHAR(80)'))")
        yield directory,prefix,base,python,probe,names
    finally:
        for name in names:command(['docker','rm','-f',name],check=False)
        for kind in volumes:command(['docker','volume','rm',prefix+'_'+kind],check=False)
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
        'workflow_instances.columns':['counterparty_change'],'payment_configs.widened_columns':['app_id'],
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
    workflow.state.update(minimum_bytes=1,old={'db':{'Id':prefix+'_db'},'backend':{'Id':source,'Image':image}},network=prefix+'_net',config_hashes=workflow.configuration_hashes())
    atomic(job/'probe.env','DATABASE_URL=postgresql+psycopg://cw_upgrade:synthetic-only@db:5432/cw_upgrade_acceptance\nUPLOAD_DIR=/data/uploads\nDEPLOY_MODE=saas\nAUTH_SECRET=synthetic-upgrade-only\n')
    def live_probe(action,output=None,**kwargs):
        result=probe(action)
        if output:atomic(output,result);return
        return result
    monkeypatch.setattr(workflow,'probe',live_probe)
    monkeypatch.setattr(workflow,'container',lambda s:json.loads(command(['docker','inspect',source]).stdout)[0])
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


def test_retention_overlay_switch_rollback_and_isolated_copy(tmp_path):
    """Use distinct Docker volumes and the same Compose argument builder as production."""
    from upgrade_ops.core import atomic
    from upgrade_ops.workflow import Workflow

    project='cwret'+secrets.token_hex(4)
    source=project+'_source'
    clone=project+'_clone'
    target='/data/deletion-journal'
    workflow=Workflow(tmp_path,{'project':project,'uploads_volume':'unrelated_uploads','db_volume':'unrelated_pg'},tmp_path/'job')
    atomic(tmp_path/'.env','AUTH_SECRET=synthetic-source-only\n')
    atomic(tmp_path/'docker-compose.yml',{
        'services':{'backend':{'image':API_IMAGE,'network_mode':'none','working_dir':'/workspace/backend','command':['sleep','600']}}})
    atomic(tmp_path/'docker-compose.override.yml',{
        'services':{'backend':{'environment':{'AUTH_SECRET':'${AUTH_SECRET}',
            'CW_DELETION_JOURNAL_DIR':target,'CW_DELETION_DEPLOYMENT_ID':'synthetic-source-anchor',
            'CW_UPGRADE_APP_ROOT':'/workspace/backend','PYTHONPATH':'/workspace/backend','UPLOAD_DIR':'/data/uploads'},
            'volumes':['journal:'+target,str(ROOT)+':/workspace:ro']}},
        'volumes':{'journal':{'external':True,'name':source}}})
    rollback=tmp_path/'rollback.json'
    # A unique image reference forces Compose to resolve and honor a final rollback overlay.
    old_ref=project+'-backend:rollback'
    command(['docker','image','tag',API_IMAGE,old_ref])
    atomic(rollback,{'services':{'backend':{'image':old_ref}}})
    command(['docker','volume','create',source])
    command(['docker','volume','create',clone])
    try:
        command(workflow.dc('up','-d','--pull','never'))
        cid=command(workflow.dc('ps','-q','backend')).stdout.decode().strip()
        seed=(
            'from app import data_lifecycle as l;from pathlib import Path;import os;'
            'p=Path(os.environ["CW_DELETION_JOURNAL_DIR"]);p.chmod(0o700);'
            'marker=p/"deployment-id";marker.write_text(os.environ["CW_DELETION_DEPLOYMENT_ID"]);marker.chmod(0o600);'
            'ident="d"*32;'
            'l.write_intent(p/(ident+".json"),{"id":ident,"deployment":os.environ["CW_DELETION_DEPLOYMENT_ID"],"scope":"account"});'
            'l.write_intent(p/(ident+".hold"),{"id":ident,"deployment":os.environ["CW_DELETION_DEPLOYMENT_ID"],"active":False})'
        )
        command(['docker','exec',cid,'python','-c',seed])
        def inspect_container():
            container=command(workflow.dc('ps','-q','backend')).stdout.decode().strip()
            return json.loads(command(['docker','inspect',container]).stdout)[0]
        before=workflow.journal_binding(inspect_container())
        config=json.loads(command(workflow.dc('config','--format','json')).stdout)
        workflow.guard_journal_compose(inspect_container(),config,before)
        tool=['python','/workspace/scripts/upgrade-runtime.py']
        original=json.loads(command(['docker','exec',cid,*tool,'journal-inspect']).stdout)
        clone_env=tmp_path/'clone.env'
        atomic(clone_env,'AUTH_SECRET=synthetic-clone-only\nCW_DELETION_DEPLOYMENT_ID=isolated-1111111111111111\n')
        base=['docker','run','--rm','--pull','never','--network','none','-e','CW_UPGRADE_APP_ROOT=/workspace/backend',
              '-e','UPLOAD_DIR=/data/uploads','-e','CW_DELETION_JOURNAL_DIR='+target,'-v',str(ROOT)+':/workspace:ro']
        copy_args=[*base,'-e','AUTH_SECRET=synthetic-source-only','-e','CW_DELETION_DEPLOYMENT_ID=synthetic-source-anchor',
                   '-v',source+':'+target+':ro','-v',clone+':/clone-journal',
                   '-v',str(clone_env)+':/clone-journal.env:ro',API_IMAGE,*tool,'journal-copy']
        assert json.loads(command(copy_args).stdout)['source']==original
        clone_inspect=[*base,'--env-file',str(clone_env),'-v',clone+':'+target+':ro',API_IMAGE,*tool,'journal-inspect']
        resealed=json.loads(command(clone_inspect).stdout)
        assert resealed['entries']==original['entries']==2 and resealed['sha256']!=original['sha256']
        assert command([*base,'--env-file',str(tmp_path/'.env'),'-e','CW_DELETION_DEPLOYMENT_ID=synthetic-source-anchor',
                        '-v',clone+':'+target+':ro',API_IMAGE,*tool,'journal-inspect'],check=False).returncode==1
        for overlay in (rollback,None):
            command(workflow.dc('up','-d','--force-recreate','--pull','never',override=overlay))
            current=inspect_container()
            assert workflow.journal_binding(current)==before
            assert json.loads(command(['docker','exec',current['Id'],*tool,'journal-inspect']).stdout)==original
    finally:
        command(workflow.dc('down'),check=False)
        command(['docker','volume','rm',source,clone],check=False)
        command(['docker','image','rm',old_ref],check=False)


def test_v238_restore_preserves_existing_lifecycle_identities(tmp_path):
    location=os.getenv('CW_UPGRADE_V238_SOURCE')
    if not location:
        pytest.skip('set CW_UPGRADE_V238_SOURCE to the verified v2.0.38 source')
    previous=Path(location).resolve()
    assert (previous/'VERSION').read_text().strip()=='2.0.38'
    with stack(tmp_path,previous_source=previous) as (directory,prefix,base,python,probe,names):
        def restored(action):
            return json.loads(command(base(restored=True)+['python','/workspace/scripts/upgrade-runtime.py',*action]).stdout)

        def ready():
            for _ in range(45):
                result=command(['docker','exec',prefix+'_api','python','-c',
                    "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/__upgrade_workers',timeout=2).read().decode())"],check=False)
                if result.returncode==0:
                    data=json.loads(result.stdout)
                    assert {'cw-transaction-sync','cw-mail-outbox','cw-alipay-from-messages','platform-backup','subscription-renewal'}<=set(data['threads'])
                    inspection=json.loads(command(['docker','inspect',prefix+'_api']).stdout)[0]
                    assert not inspection['HostConfig']['PortBindings']
                    mounts=inspection['Mounts']
                    assert any(m['Destination']=='/data/deletion-journal' and m['Name']==prefix+'_journal' and not m['RW'] for m in mounts)
                    return data['build']['version']
                time.sleep(1)
            pytest.fail('the isolated runtime did not start')

        python("from pathlib import Path;Path('/data/uploads/synthetic-legacy.txt').write_text('synthetic attachment')")
        original=probe(['snapshot'])
        files=probe(['files'])
        assert original['tables']['payment_configs']['columns']['app_id']=='VARCHAR(80)'
        assert original['tables']['payment_orders']['rows']
        assert original['tables']['payment_configs']['rows']
        assert 'lifecycle_ref' in original['tables']['users']['columns']
        dump=command(['docker','exec',prefix+'_db','pg_dump','-U','cw_upgrade','-d','cw_upgrade_acceptance','-Fc']).stdout
        command(['docker','exec',prefix+'_db','createdb','-U','cw_upgrade','cw_upgrade_restore'])
        command(['docker','exec','-i',prefix+'_db','pg_restore','-U','cw_upgrade','-d','cw_upgrade_restore',
                 '--exit-on-error','--no-owner','--no-privileges'],input=dump)
        assert restored(['snapshot'])==original and restored(['files'])==files
        restored(['seed-session'])
        count=restored(['guard'])
        assert count['sessions']==len(original['tables']['users']['rows'])+1
        guarded=restored(['snapshot'])
        (directory/'guarded-v238.json').write_text(json.dumps(guarded))
        command(base(True,restored=True)+['python','/workspace/scripts/upgrade-runtime.py','serve'])
        names.append(prefix+'_api')
        assert ready()==(ROOT/'VERSION').read_text().strip()
        assert restored(['compare','/evidence/guarded-v238.json'])=={'payment_configs.widened_columns':['app_id']}
        assert restored(['session-test'])=={'synthetic_only':True,'old_session':401,'login':200,'new_session':200}
        migrated=restored(['snapshot'])
        for table in ('users','payment_configs','payment_orders'):
            assert migrated['tables'][table]['rows']==guarded['tables'][table]['rows']
        command(['docker','restart',prefix+'_api']);ready()
        assert restored(['snapshot'])==migrated and restored(['files'])==files
        command(['docker','rm','-f',prefix+'_api'])
        command(base(True,previous=True,restored=True)+['python','/workspace/scripts/upgrade-runtime.py','serve'])
        assert ready()=='2.0.38'
        command(['docker','restart',prefix+'_api']);assert ready()=='2.0.38'
        assert restored(['snapshot'])==migrated and restored(['files'])==files
        command(['docker','rm','-f',prefix+'_api'])
        command(base(True,restored=True)+['python','/workspace/scripts/upgrade-runtime.py','serve'])
        ready()
        assert restored(['tenant-matrix'])=={'mode':'saas','verified_tenants':2,'cross_tenant_status':403}
        assert probe(['snapshot'])==original
