#!/usr/bin/env python3
"""独占容器内的升级证据工具；只输出摘要和结构，不输出行正文或凭据。"""
import hashlib
import json
import os
import re
from pathlib import Path
import sys
from datetime import date, datetime
from decimal import Decimal

sys.path.insert(0, os.environ.get('CW_UPGRADE_APP_ROOT','/app'))


def digest(value):
    def encode(v):
        if isinstance(v,(date,datetime)):return v.isoformat()
        if isinstance(v,Decimal):return str(v)
        if isinstance(v,bytes):return v.hex()
        raise TypeError()
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,default=encode,separators=(',',':')).encode()).hexdigest()


def files():
    root=Path(os.environ['UPLOAD_DIR']);out={}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():raise ValueError('symlink')
        if path.is_file() and path.name!='.cw2-maintenance':
            h=hashlib.sha256()
            with path.open('rb') as f:
                for data in iter(lambda:f.read(1024*1024),b''):h.update(data)
            # filenames can contain private business data; only their hashes leave this probe.
            out[hashlib.sha256(path.relative_to(root).as_posix().encode()).hexdigest()]=[path.stat().st_size,h.hexdigest()]
    return out


def snapshot(engine):
    from sqlalchemy import MetaData, Table, inspect, select
    tables={}
    with engine.connect() as c:
        if engine.dialect.name=='postgresql':c.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        inspector=inspect(c)
        for name in sorted(inspector.get_table_names()):
            table=Table(name,MetaData(),autoload_with=c);pk=[x.name for x in table.primary_key]
            if not pk:raise ValueError('missing primary key')
            rows={}
            for row in c.execute(select(table)).mappings():
                key=digest([row[x] for x in pk]);rows[key]=digest(dict(row))
            tables[name]={'columns':{x.name:str(x.type) for x in table.columns},'pk':pk,'rows':rows}
        # Restrict facts to IDs and template types. Used to compute the exact missing type set before startup.
        facts={}
        for name,columns in [('tenants',['id']),('workflow_definitions',['id','tenant_id','biz_type'])]:
            if name in tables:
                table=Table(name,MetaData(),autoload_with=c)
                facts[name]=[dict(r) for r in c.execute(select(*(table.c[x] for x in columns))).mappings()]
    return {'tables':tables,'facts':facts}


def isolated(engine):
    if os.environ.get('CW_UPGRADE_ISOLATED')!='1' or not engine.url.database.startswith('cw_upgrade_'):
        raise ValueError('not isolated')


def inspect_journal(destination=None, clone_env=None):
    from app import data_lifecycle as lifecycle
    from app.config import settings

    source = lifecycle.journal_path()
    if source.stat().st_mode & 0o777 != 0o700:
        raise ValueError('journal directory permissions')
    inputs = {}
    checked = {}
    for path in sorted(source.iterdir()):
        if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
            raise ValueError('unsafe journal entry')
        raw = path.read_bytes()
        inputs[path.name] = hashlib.sha256(raw).hexdigest()
        if path.name != 'deployment-id':
            if not re.fullmatch(r'[0-9a-f]{32}\.(json|hold)', path.name):
                raise ValueError('unexpected journal entry')
            checked[path.name] = lifecycle.read_directive(path)
            if path.read_bytes() != raw:
                raise ValueError('journal changed during inspection')
    manifest = {'entries': len(checked), 'sha256': digest(inputs)}
    if destination is None:
        return manifest

    values = dict(line.split('=', 1) for line in clone_env.read_text().splitlines())
    clone_secret = values['AUTH_SECRET']
    clone_anchor = values['CW_DELETION_DEPLOYMENT_ID']
    if (not re.fullmatch(r'isolated-[0-9a-f]{16}', clone_anchor)
            or clone_anchor == os.environ['CW_DELETION_DEPLOYMENT_ID']
            or not clone_secret or clone_secret == settings.auth_secret
            or destination.is_symlink() or source.samefile(destination) or any(destination.iterdir())):
        raise ValueError('unsafe isolated journal')
    destination.chmod(0o700)
    owner = source.stat()
    if os.geteuid() == 0:
        os.chown(destination, owner.st_uid, owner.st_gid)
    elif destination.stat().st_uid != owner.st_uid:
        raise ValueError('isolated journal ownership')
    fd = os.open(destination / 'deployment-id', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w') as file:
        file.write(clone_anchor + '\n')
        file.flush()
        os.fsync(file.fileno())
    original = settings.auth_secret
    try:
        settings.auth_secret = clone_secret
        for name, value in checked.items():
            lifecycle.write_intent(destination / name, {**value, 'deployment': clone_anchor})
    finally:
        settings.auth_secret = original
    if os.geteuid() == 0:
        for path in destination.iterdir():
            os.chown(path, owner.st_uid, owner.st_gid)
    fd = os.open(destination, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return {'source': manifest}


def guard(engine):
    from sqlalchemy import inspect, text
    isolated(engine);ins=inspect(engine);names=ins.get_table_names();counts={}
    with engine.begin() as c:
        for name,fields in {'platform_mail_config':['enabled'],'transaction_connections':['enabled','auto_sync','auto_draft']}.items():
            if name not in names:continue
            cols={x['name'] for x in ins.get_columns(name)}
            for field in fields:
                if field in cols:
                    counts[name+'.'+field]=c.execute(text(f'UPDATE "{name}" SET "{field}"=false WHERE "{field}"=true')).rowcount
        if 'platform_backup_settings' in names:
            from app.platform_backup_models import PlatformBackupSettings
            table=PlatformBackupSettings.__table__
            for row in c.execute(table.select()).mappings():
                config=row['config'] or {}
                if config.get('enabled'):
                    c.execute(table.update().where(table.c.id==row['id']).values(config={**config,'enabled':False}))
                    counts['backup_schedules']=counts.get('backup_schedules',0)+1
        if 'mail_outbox' in names:
            counts['mail_outbox']=c.execute(text("UPDATE mail_outbox SET state='cancelled' WHERE state IN ('queued','sending','pending','retry')")).rowcount
        for name in ('platform_backup_jobs','provider_messages'):
            if name in names:
                counts[name]=c.execute(text(f"UPDATE {name} SET state='upgrade_isolated' WHERE state IN ('queued','running','received')")).rowcount
        if 'platform_business_config' in names:
            # JSON value contains public renewal parameters plus enabled flag. Preserve all other parameters.
            from app.billing_models import PlatformBusinessConfig
            table=PlatformBusinessConfig.__table__
            rows=c.execute(table.select()).mappings().all()
            for row in rows:
                if row['key'] != 'data_retention':
                    continue
                value = row['value'] or {}
                if not (value.get('deployment') or value.get('enabled')):
                    continue
                anchor = os.getenv('CW_DELETION_DEPLOYMENT_ID', '')
                if not re.fullmatch(r'isolated-[0-9a-f]{16}', anchor):
                    raise ValueError('missing isolated retention anchor')
                c.execute(table.update().where(table.c.key == row['key']).values(
                    value={**value, 'enabled': False, 'deployment': anchor}))
                counts['retention_policy'] = 1
            for row in rows:
                for col in table.columns:
                    value=row[col.name]
                    if isinstance(value,dict) and ('enabled' in value) and ('renewal' in str(row.get('key',''))):
                        c.execute(table.update().where(table.c.key==row['key']).values({col.name:{**value,'enabled':False}}))
        if 'users' in names:
            counts['sessions']=c.execute(text('UPDATE users SET auth_version=COALESCE(auth_version,0)+1')).rowcount
        if 'subscription_renewals' in names:
            counts['renewals']=c.execute(text("UPDATE subscription_renewals SET state='paused' WHERE state IN ('active','pending')")).rowcount
    return counts


def expected(before,after,engine):
    """精确校验旧行/ID保持，仅允许清单中的空表、列初始化及缺失的系统审批定义/步骤。"""
    from sqlalchemy import MetaData, Table, select
    from app.workflow_presets import CATALOG, MARKER
    from app.voucher_approval import PRESET
    tables=after['tables'];old=before['tables'];changes={}
    allowed={'subscription_renewals','renewal_cycles','registration_agreements','refund_settlements','data_lifecycle_requests'}
    column_additions={'tenants':{'lifecycle_ref','plan_limits'},'platform_plans':{'plan_limits'},'users':{'lifecycle_ref'},
                      'workflow_instances':{'counterparty_change'}}
    if set(old)-set(tables):raise ValueError('table removed')
    for name in set(tables)-set(old):
        if name not in allowed or tables[name]['rows']:raise ValueError('unexpected new table')
        from app.database import Base
        model=Base.metadata.tables[name]
        if set(tables[name]['columns'])!={x.name for x in model.columns}:raise ValueError('new table columns')
        changes[name]=0
    with engine.connect() as c:
        if engine.dialect.name=='postgresql':
            c.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        for name,table in old.items():
            current=tables[name]
            columns=table['columns']
            new_columns=set(current['columns'])-set(columns)
            changed_types = {(key, value, current['columns'].get(key)) for key, value in columns.items()
                             if current['columns'].get(key) != value}
            # PostgreSQL enforces VARCHAR length, unlike SQLite. No other type change is allowed.
            allowed_types = {('app_id', 'VARCHAR(80)', 'VARCHAR(300)')} if name == 'payment_configs' else set()
            if table['pk']!=current['pk'] or not changed_types<=allowed_types or not new_columns<=column_additions.get(name,set()):
                raise ValueError('schema changed')
            if changed_types:
                changes[name+'.widened_columns'] = sorted(key for key, _, _ in changed_types)
            current_rows=current['rows']
            if new_columns:
                reflected=Table(name,MetaData(),autoload_with=c)
                current_rows={}
                values=set()
                for row in c.execute(select(reflected)).mappings():
                    identity=digest([row[key] for key in table['pk']])
                    current_rows[identity]=digest({key:row[key] for key in columns})
                    if 'lifecycle_ref' in new_columns:
                        ref=row['lifecycle_ref']
                        if not isinstance(ref,str) or not re.fullmatch('[0-9a-f]{32}',ref) or ref in values:
                            raise ValueError('invalid lifecycle identity backfill')
                        values.add(ref)
                    if 'counterparty_change' in new_columns and row['counterparty_change'] is not None:
                        raise ValueError('unexpected counterparty approval backfill')
                    if 'plan_limits' in new_columns and row['plan_limits'] is not None:
                        raise ValueError('unexpected subscription policy backfill')
                changes[name+'.columns']=sorted(new_columns)
            if any(current_rows.get(key)!=value for key,value in table['rows'].items()):
                raise ValueError('old row changed')
            added=set(current_rows)-set(table['rows'])
            if added:
                if name not in ('workflow_definitions','workflow_steps'):raise ValueError('unexpected additions')
                changes[name]=len(added)
    # Calculate missing definitions from ANY old definition, including disabled/custom/empty.
    tenants=[r['id'] for r in before['facts'].get('tenants',[])]
    present={(r['tenant_id'],r['biz_type']) for r in before['facts'].get('workflow_definitions',[])}
    wanted={(tid,kind):(title,steps) for tid in tenants for kind,title,steps,_ in CATALOG
        if kind!='transaction_review' and (tid,kind) not in present}
    if changes.get('workflow_definitions',0)!=len(wanted):raise ValueError('definition count')
    wanted_steps=0
    with engine.connect() as c:
        defs=Table('workflow_definitions',MetaData(),autoload_with=c);steps=Table('workflow_steps',MetaData(),autoload_with=c)
        old_ids={r['id'] for r in before['facts'].get('workflow_definitions',[])}
        for row in c.execute(select(defs)).mappings():
            if row['id'] in old_ids:continue
            key=(row['tenant_id'],row['biz_type']);title,chain=wanted.pop(key)
            marker=PRESET if row['biz_type'] in ('voucher','voucher_large') else MARKER
            if row['name']!=title+'（系统预设）' or row['note']!=marker or not row['is_active']:raise ValueError('seed definition')
            actual=c.execute(select(steps).where(steps.c.definition_id==row['id']).order_by(steps.c.step_no)).mappings().all()
            if [(x['step_no'],x['name'],x['approver_type'],x['approver_employee_id'],x['approver_role']) for x in actual]!=[(i,n,r,None,None) for i,(n,r) in enumerate(chain,1)]:raise ValueError('seed steps')
            wanted_steps+=len(chain)
    if wanted or changes.get('workflow_steps',0)!=wanted_steps:raise ValueError('unmatched seeds')
    return changes


def clone_request(path,token='',body=None):
    import urllib.request, urllib.error
    req=urllib.request.Request('http://'+os.environ['CW_CLONE_API']+':8000'+path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={'Content-Type':'application/json',**({'Authorization':'Bearer '+token} if token else {})})
    try:
        with urllib.request.urlopen(req,timeout=5) as r:return r.status,json.load(r)
    except urllib.error.HTTPError as exc:return exc.code,{}


def session_sample(engine,action):
    isolated(engine)
    from sqlalchemy import MetaData, Table
    from app import auth_svc
    from datetime import timezone
    import secrets
    if action=='seed-session':
        password=secrets.token_urlsafe(24)
        with engine.begin() as conn:
            users=Table('users',MetaData(),autoload_with=conn)
            members=Table('tenant_memberships',MetaData(),autoload_with=conn)
            values=dict(
                username='cw_upgrade_sample',email='cw-upgrade@example.invalid',
                email_verified_at=datetime.now(timezone.utc).replace(tzinfo=None),
                auth_version=0,display_name='',password_hash=auth_svc.hash_password(password),
                is_super_admin=True,is_active=True)
            if 'lifecycle_ref' in users.c:
                # A reflected column does not carry the ORM's UUID default.
                # Put the clone-only identity in the baseline before startup backfills old rows.
                values['lifecycle_ref']=secrets.token_hex(16)
            user_id=conn.scalar(users.insert().values(**values).returning(users.c.id))
            # Reflect the source schema: target model columns need not exist before migration.
            conn.execute(members.insert().values(user_id=user_id,tenant_id=1,is_active=False,is_tenant_admin=False))
        token=auth_svc.make_token(user_id,None)
        Path('/data/uploads/.sample-session.json').write_text(json.dumps({'token':token,'password':password}))
        os.chmod('/data/uploads/.sample-session.json',0o600)
        return {'synthetic_only':True}
    source=json.loads(Path('/data/uploads/.sample-session.json').read_text())
    status,_=clone_request('/api/auth/me',source['token'])
    if status!=401:raise ValueError('old session accepted')
    status,new=clone_request('/api/auth/login',body={'username':'cw-upgrade@example.invalid','password':source['password']})
    if status!=200:raise ValueError('fresh login failed')
    status,_=clone_request('/api/auth/me',new['token'])
    if status!=200:raise ValueError('fresh session failed')
    Path('/data/uploads/.sample-session.json').unlink()
    return {'synthetic_only':True,'old_session':401,'login':200,'new_session':200}


def tenant_matrix(engine):
    """Use only newly created entities after the data preservation and restart checks."""
    isolated(engine)
    from app import models, auth_svc
    from sqlalchemy.orm import Session
    import secrets
    if os.environ.get('DEPLOY_MODE','').lower()!='saas':
        return {'mode':'private','applicable':False}
    accounts=[]
    with Session(engine) as db:
        for _ in range(2):
            ident=secrets.token_hex(6)
            email=f'upgrade-{ident}@example.invalid'
            password=secrets.token_urlsafe(24)
            tenant=models.Tenant(name='Isolation '+ident,code=ident,status='active')
            user=models.User(username=ident,email=email,email_verified_at=datetime.now(),
                             password_hash=auth_svc.hash_password(password),is_active=True)
            db.add_all([tenant,user]);db.flush()
            db.add(models.TenantMembership(user_id=user.id,tenant_id=tenant.id,is_tenant_admin=True))
            accounts.append((tenant.id,email,password))
        db.commit()
    for index,(tenant_id,email,password) in enumerate(accounts):
        status,login=clone_request('/api/auth/login',body={'username':email,'password':password})
        if status!=200:raise ValueError('tenant login')
        token=login['token']
        status,me=clone_request('/api/auth/me',token)
        if status!=200 or me['tenant_id']!=tenant_id:raise ValueError('tenant identity')
        status,visible=clone_request('/api/auth/tenants',token)
        if status!=200 or [tenant['id'] for tenant in visible]!=[tenant_id]:raise ValueError('tenant visibility')
        status,_=clone_request('/api/auth/switch-tenant',token,{'tenant_id':accounts[1-index][0]})
        if status!=403:raise ValueError('foreign tenant access')
    return {'mode':'saas','verified_tenants':2,'cross_tenant_status':403}


def main():
    action=sys.argv[1]
    if action=='files':return files()
    if action=='journal-inspect':return inspect_journal()
    if action=='journal-copy':return inspect_journal(Path('/clone-journal'), Path('/clone-journal.env'))
    if action=='marker':
        path=Path(os.environ['UPLOAD_DIR'])/'.cw2-maintenance';owner=sys.argv[3]
        if action=='marker' and sys.argv[2]=='set':
            if path.exists() and path.read_text()!=owner:raise ValueError('foreign marker')
            path.write_text(owner);path.chmod(0o600)
        else:
            if not path.is_file() or path.read_text()!=owner:raise ValueError('foreign marker')
            path.unlink()
        return {'maintenance':sys.argv[2]=='set'}
    from app import main as registered
    from app.database import engine
    if action=='capacity':
        import shutil
        from sqlalchemy import text
        with engine.connect() as c:size=c.scalar(text('SELECT pg_database_size(current_database())'))
        return {'database_bytes':size,'upload_bytes':sum(v[0] for v in files().values()),'upload_free_bytes':shutil.disk_usage(os.environ['UPLOAD_DIR']).free}
    if action=='snapshot':return snapshot(engine)
    if action=='tenant-matrix':return tenant_matrix(engine)
    if action=='guard':return guard(engine)
    if action in ('seed-session','session-test'):return session_sample(engine,action)
    if action=='compare':
        before=json.loads(Path(sys.argv[2]).read_text());after=snapshot(engine)
        return expected(before,after,engine)
    if action=='serve':
        isolated(engine)
        import threading,uvicorn
        @registered.app.get('/__upgrade_workers')
        def workers():
            from app.version import about
            return {'threads':sorted(t.name for t in threading.enumerate() if t.is_alive()),'build':about()}
        uvicorn.run(registered.app,host='0.0.0.0',port=8000,access_log=False)
        return None
    raise ValueError('unknown action')


if __name__=='__main__':
    try:
        result=main()
        if result is not None:print(json.dumps(result,sort_keys=True))
    except Exception:
        print('{"error":"upgrade_probe_failed"}',file=sys.stderr);sys.exit(1)
