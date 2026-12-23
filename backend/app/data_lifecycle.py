"""Verified privacy requests, bounded retention and restore-safe deletion journal.

Disabled by default. A durable journal OUTSIDE uploads/backups is required before
processing deletions. No accounting/payment evidence is erased by age alone.
"""
import hashlib,hmac,json,os,secrets,uuid
from datetime import datetime,timedelta,timezone
from pathlib import Path
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,Field,ConfigDict
from sqlalchemy import select,delete,update,func
from .database import Base,get_db
from .response_calendar import response_target, SHANGHAI
from .config import settings
from . import models
from .billing_models import DataRequest,PlatformBusinessConfig
from .identity_models import PlatformAudit,EmailChallenge,MailOutbox
from .auth_mw import current_user
from .routers.platform import require_super_admin
from .tenant import TenantMixin
from .payment_service import lock

router=APIRouter(tags=['data-lifecycle'])
POLICY=dict(enabled=False,business_days=30,backup_days=90,security_log_days=180,response_workdays=15,email_challenge_days=30)
PERIOD_LABELS={
    'response_workdays':'答复工作日',
    'business_days':'在线清理天数',
    'backup_days':'受管备份天数',
    'security_log_days':'一般安全日志天数',
    'email_challenge_days':'过期邮箱验证天数',
}

def now():return datetime.now(timezone.utc).replace(tzinfo=None)
def policy(db):
    row=db.get(PlatformBusinessConfig,'data_retention')
    return {**POLICY,**(row.value if row else {})}

@router.get('/api/privacy/retention-periods')
def retention_periods(db=Depends(get_db),_=Depends(current_user)) -> dict[str,int]:
    value=policy(db)
    return {key:value[key] for key in PERIOD_LABELS}

def journal_path():
    value=os.environ.get('CW_DELETION_JOURNAL_DIR','')
    if not value:raise ValueError('须由部署负责人挂载独立持久删除指令目录，不能使用备份内副本')
    raw=Path(value)
    if not raw.is_absolute() or raw.is_symlink():raise ValueError('删除指令目录须为绝对路径且不能为符号链接')
    path=raw.resolve();upload=Path(settings.upload_dir).resolve()
    backup_root=Path(os.getenv('CW_PLATFORM_BACKUP_ROOT') or upload/'.platform-backups').resolve()
    if path==upload or upload in path.parents or path==backup_root or backup_root in path.parents:raise ValueError('删除指令目录必须位于上传及备份目录之外')
    anchor=os.getenv('CW_DELETION_DEPLOYMENT_ID','')
    marker=path/'deployment-id'
    if not anchor or not marker.is_file() or marker.is_symlink() or marker.read_text().strip()!=anchor:
        raise ValueError('独立持久卷缺失或部署标识不符')
    if path.stat().st_mode&0o077:raise ValueError('删除指令目录权限须为700')
    return path

def directive(case):
    return dict(id=case.id,scope=case.scope,tenant_id=case.tenant_id,user_id=case.user_id,files=[Path(p).relative_to(Path(settings.upload_dir).resolve()).as_posix() for p in case.evidence.get('files',[])])

def signature(data):
    key=settings.auth_secret
    if not key or key=='change-me-please-set-AUTH_SECRET':raise ValueError('部署认证密钥缺失')
    raw=json.dumps(data,sort_keys=True,separators=(',',':')).encode()
    return hmac.new(key.encode(),b'cw-deletion-v1/'+raw,hashlib.sha256).hexdigest()

def journal_required(db):
    return bool(policy(db).get('deployment') or policy(db)['enabled'] or os.getenv('CW_DELETION_JOURNAL_DIR') or os.getenv('CW_DELETION_DEPLOYMENT_ID'))

def intent_path(ident):
    if uuid.UUID(hex=ident).hex!=ident:raise ValueError('清理指令编号无效')
    return journal_path()/(ident+'.json')

def record_directive(case):
    target=intent_path(case.id)
    data={**directive(case),'identity':case.evidence['identity'],'deployment':os.environ['CW_DELETION_DEPLOYMENT_ID']}
    write_intent(target,data)

def write_intent(target,data,replace=False):
    root=target.parent
    raw=json.dumps({**data,'signature':signature(data)},sort_keys=True,separators=(',',':')).encode()
    if target.exists() and not replace:
        if target.is_symlink() or target.read_bytes()!=raw:raise ValueError('持久删除指令冲突，停止操作')
        return
    # Atomic durable file first: a crash cannot restore service without replaying intent.
    tmp=root/('.'+uuid.uuid4().hex)
    with tmp.open('xb') as f:
        os.chmod(tmp,0o600);f.write(raw);f.flush();os.fsync(f.fileno())
    os.replace(tmp,target)
    fd=os.open(root,os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)

def save_hold(db,row,active):
    tenant=db.get(models.Tenant,row.tenant_id) if row.tenant_id else None
    user=db.get(models.User,row.user_id)
    if not user or not user.lifecycle_ref or row.tenant_id and (not tenant or not tenant.lifecycle_ref):
        raise ValueError('留存限制的持久身份无法核实')
    data=dict(id=row.id,scope=row.scope,active=active,user_ref=user.lifecycle_ref,
              tenant_ref=tenant.lifecycle_ref if tenant else None,reply_due=row.reply_due_at.isoformat(),
              reply_calendar=(row.evidence or {}).get('reply_calendar'),
              delete_due=row.delete_due_at.isoformat() if row.delete_due_at else None,
              deployment=os.environ['CW_DELETION_DEPLOYMENT_ID'])
    write_intent(intent_path(row.id).with_suffix('.hold'),data,replace=True)

def restore_holds(db,root):
    for path in root.glob('*.hold'):
        data=read_directive(path)
        if not data['active']:continue
        user=db.execute(select(models.User).where(models.User.lifecycle_ref==data['user_ref'])).scalar_one()
        tenant=None
        if data['tenant_ref']:
            tenant=db.execute(select(models.Tenant).where(models.Tenant.lifecycle_ref==data['tenant_ref'])).scalar_one()
        tid=tenant.id if tenant else None
        row=db.get(DataRequest,data['id'])
        if row and (row.scope!=data['scope'] or row.user_id!=user.id or row.tenant_id!=tid or row.state in ('files_pending','completed')):
            raise RuntimeError('恢复留存限制与当前申请冲突，停止开放')
        if not row:
            row=DataRequest(id=data['id'],scope=data['scope'],user_id=user.id,tenant_id=tid,
                            reason='恢复独立留存限制，详情须由负责人核对',reply_due_at=datetime.fromisoformat(data['reply_due']))
            db.add(row)
        if data.get('reply_calendar'):
            row.evidence={**(row.evidence or {}),'reply_calendar':data['reply_calendar']}
        row.state='held'
        row.message='依法限制处理，须核对留存依据后方可解除'
        if data['delete_due']:row.delete_due_at=datetime.fromisoformat(data['delete_due'])
    db.flush()

def tenant_tables():
    return {m.local_table.name:m.local_table for m in Base.registry.mappers if issubclass(m.class_,TenantMixin)}

def safe_attachment(raw):
    path=Path(raw).absolute()
    resolved=path.resolve()
    upload=Path(settings.upload_dir).resolve()
    backup=Path(os.getenv('CW_PLATFORM_BACKUP_ROOT') or upload/'.platform-backups').resolve()
    if path!=resolved or upload not in resolved.parents or backup in resolved.parents or resolved==backup or resolved.is_dir():
        raise ValueError('附件路径不安全，停止清理')
    return resolved

def business_files(db,tid,pending=()):
    tables=[t for t in tenant_tables().values() if 'stored_path' in t.c]
    paths={safe_attachment(raw) for raw in pending}
    others=set()
    for table in tables:
        for owner,raw in db.execute(select(table.c.tenant_id,table.c.stored_path)):
            if not raw:continue
            if owner==tid:paths.add(safe_attachment(raw))
            else:others.add(Path(raw).resolve())
    if paths & others:raise ValueError('附件仍由其他企业引用，停止清理')
    return sorted(map(str,paths))

def purge_business(db,tid):
    tenant=db.get(models.Tenant,tid)
    if not tenant:raise ValueError('企业身份不存在，不能重放至其他对象')
    tenant.is_active=False;tenant.status='suspended'
    tables=tenant_tables()
    for child in tables.values():
        for fk in child.foreign_keys:
            parent=fk.column.table
            if parent.name not in tables:continue
            child_alias=child.alias()
            referenced=select(fk.column).where(parent.c.tenant_id==tid)
            if db.execute(select(child_alias.c.tenant_id).where(child_alias.c.tenant_id!=tid,child_alias.c[fk.parent.name].in_(referenced)).limit(1)).first():
                raise ValueError('其他企业引用待清理记录，停止清理')
    # Nullable cycle edges are severed in this tenant only. Non-null cycles fail closed.
    for table in tables.values():
        values={c.name:None for c in table.c if c.nullable and any(fk.column.table.name in tables for fk in c.foreign_keys)}
        if values:db.execute(update(table).where(table.c.tenant_id==tid).values(**values))
    from .renewal_models import SubscriptionRenewal
    db.execute(update(SubscriptionRenewal).where(SubscriptionRenewal.tenant_id==tid).values(state='paused',message='企业退出清理，禁止继续扣款'))
    db.execute(update(models.User).where(models.User.employee_id.in_(select(models.Employee.id).where(models.Employee.tenant_id==tid))).values(employee_id=None))
    db.execute(update(models.TenantMembership).where(models.TenantMembership.tenant_id==tid).values(employee_id=None,is_active=False))
    db.flush()
    # Topological sorting from actual FK graph; self/nullable edges were handled above.
    remaining=dict(tables)
    while remaining:
        leaves=[name for name,t in remaining.items() if not any(fk.column.table.name==name and child!=name and not c.nullable for child,ct in remaining.items() for c in ct.c for fk in c.foreign_keys)]
        if not leaves:raise ValueError('业务外键存在无法安全清理的依赖，需人工处理')
        for name in leaves:
            db.execute(delete(remaining[name]).where(remaining[name].c.tenant_id==tid));remaining.pop(name)
    tenant.name='已退出企业-'+str(tid);tenant.owner_email=None;tenant.notification_email=None
    tenant.notification_email_verified_at=None;tenant.notification_confirmed_by_user_id=None


def purge_account(db,uid):
    user=db.get(models.User,uid)
    if not user:raise ValueError('账号不存在，停止清理')
    if user.is_super_admin:raise ValueError('平台管理员须先完成独立运营身份移交')
    memberships=select(models.TenantMembership.tenant_id).where(models.TenantMembership.user_id==uid,models.TenantMembership.is_active.is_(True))
    list(db.scalars(select(models.Tenant.id).where(models.Tenant.id.in_(memberships)).order_by(models.Tenant.id).with_for_update()))
    for member in db.scalars(select(models.TenantMembership).where(models.TenantMembership.user_id==uid,models.TenantMembership.is_active.is_(True),models.TenantMembership.is_tenant_admin.is_(True))):
        count=db.scalar(select(func.count()).select_from(models.TenantMembership).join(models.User,models.User.id==models.TenantMembership.user_id).where(models.TenantMembership.tenant_id==member.tenant_id,models.TenantMembership.user_id!=uid,models.TenantMembership.is_active.is_(True),models.TenantMembership.is_tenant_admin.is_(True),models.User.is_active.is_(True)))
        if not count:raise ValueError('须先移交全部企业的最后管理员职责，不能注销')
    email=user.email
    # Replaying a completed instruction must preserve the already-invalid login and row fingerprint.
    already_deleted=(user.username=='deleted-'+str(uid) and not user.is_active
                     and user.password_hash.startswith('!deleted-'))
    user.username='deleted-'+str(uid);user.display_name='已注销账号';user.email=None;user.email_verified_at=None;user.employee_id=None
    if not already_deleted:
        user.password_hash='!deleted-'+secrets.token_hex(24);user.auth_version+=1
    user.is_active=False
    db.execute(delete(models.TenantMembership).where(models.TenantMembership.user_id==uid))
    db.execute(delete(models.UserRole).where(models.UserRole.user_id==uid).execution_options(skip_tenant=True))
    if email:
        db.execute(delete(EmailChallenge).where(EmailChallenge.email==email))
        db.execute(update(MailOutbox).where(MailOutbox.recipient==email).values(recipient='deleted@example.invalid',encrypted_message='',state='cancelled'))
    # IDs in legal/audit/financial evidence remain pseudonymous, never rebound to another user.


def out(case):
    result={k:getattr(case,k) for k in ('id','tenant_id','scope','state','message','reason','created_at','reply_due_at','delete_due_at','backup_due_at')}
    result['evidence']={k:v for k,v in (case.evidence or {}).items() if k not in ('files','identity')}
    calendar=result['evidence'].get('reply_calendar', {'status':'legacy','version':'weekdays-v1'})
    result['reply_calendar']=calendar
    local=case.reply_due_at.replace(tzinfo=timezone.utc).astimezone(SHANGHAI).isoformat()
    result['reply_local_at']=local
    if calendar['status']=='needs_review':
        result.update(reply_due_at=None, reply_local_at=None, review_local_at=local)
    return result

class PrivacyRequestIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    scope:str=Field(pattern='^(business|account)$')
    reason:str=Field(min_length=8,max_length=500)
    confirmed:bool=False

@router.post('/api/privacy/requests',status_code=201)
def request(payload:PrivacyRequestIn,db=Depends(get_db),actor=Depends(current_user)):
    from .tenant import get_current_tenant
    tid=get_current_tenant()
    if actor.is_super_admin:raise HTTPException(403,'平台身份不能代企业或个人发起删除请求')
    if not payload.confirmed:raise HTTPException(422,'请本人确认申请范围；提交申请不会立即删除')
    if payload.scope=='business':
        member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.tenant_id==tid,models.TenantMembership.user_id==actor.id,models.TenantMembership.is_active.is_(True),models.TenantMembership.is_tenant_admin.is_(True)))
        if not member:raise HTTPException(403,'仅本企业管理员可申请企业资料退出')
    existing=db.scalar(select(DataRequest).where(DataRequest.user_id==actor.id,DataRequest.scope==payload.scope,DataRequest.tenant_id==tid,DataRequest.state.in_(('requested','verified','held','failed','files_pending'))))
    if existing:return out(existing)
    workdays=policy(db)['response_workdays']
    due,calendar=response_target(now(),workdays)
    row=DataRequest(user_id=actor.id,tenant_id=tid,scope=payload.scope,reason=payload.reason,reply_due_at=due,
                    evidence={'reply_calendar':{**calendar,'workdays':workdays}})
    db.add(row);db.commit();return out(row)

@router.get('/api/privacy/requests')
def own_requests(db=Depends(get_db),actor=Depends(current_user)):
    return [out(r) for r in db.scalars(select(DataRequest).where(DataRequest.user_id==actor.id).order_by(DataRequest.created_at.desc()))]

@router.get('/api/platform/data-lifecycle')
def admin_read(db=Depends(get_db),_=Depends(require_super_admin)):
    try:journal_path();journal_ready=True
    except ValueError:journal_ready=False
    row=db.get(PlatformBusinessConfig,'data_retention')
    value=policy(db)
    return dict(policy={key:value[key] for key in POLICY},policy_revision=row.revision if row else 0,
                journal_ready=journal_ready,requests=[out(r) for r in db.scalars(select(DataRequest).order_by(DataRequest.created_at.desc()).limit(200))])

class PrivacyDecisionIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    action:str=Field(pattern='^(reply|verify|hold|execute)$')
    reason:str=Field(min_length=8,max_length=500)
    identity_verified:bool=False
    archive_return_confirmed:bool=False
    no_legal_hold:bool=False
    confirmed:bool=False

@router.post('/api/platform/data-lifecycle/{ident}')
def decide(ident:str,payload:PrivacyDecisionIn,db=Depends(get_db),actor=Depends(require_super_admin)):
    lock(db)
    db.scalar(select(PlatformBusinessConfig).where(PlatformBusinessConfig.key=='data_retention').with_for_update())
    rules=policy(db)
    row=db.scalar(select(DataRequest).where(DataRequest.id==ident).with_for_update())
    if not row:raise HTTPException(404,'请求不存在')
    if row.state=='completed':return out(row)
    if row.state=='files_pending' and payload.action!='execute':raise HTTPException(409,'主库已清理，须先完成附件清除，不重新核验或撤销')
    if payload.action=='reply':row.evidence={**row.evidence,'reply_at':now().isoformat(),'reply':payload.reason}
    elif payload.action=='hold':
        if journal_required(db):save_hold(db,row,True)
        row.state='held';row.message='依法限制处理，未删除；'+payload.reason
    elif payload.action=='verify':
        if not payload.identity_verified:raise HTTPException(422,'须核实本人或企业代表身份与申请范围')
        if row.state=='held' and not payload.no_legal_hold:
            raise HTTPException(409,'须确认留存限制已解除并记录解除依据')
        if row.state=='held' and journal_required(db):save_hold(db,row,False)
        verified_at=now()
        if row.delete_due_at is None:
            row.delete_due_at=verified_at+timedelta(days=rules['business_days'])
            row.evidence={**row.evidence,'business_days':rules['business_days']}
        row.state='verified';row.evidence={**row.evidence,'identity_verified_at':verified_at.isoformat(),'verified_by':actor.id,'verification_reason':payload.reason}
    else:
        if row.state not in ('verified','failed','files_pending'):raise HTTPException(409,'须先完成身份核验，存在留存限制时不得清理')
        if not all((payload.confirmed,payload.archive_return_confirmed,payload.no_legal_hold)):raise HTTPException(422,'须明确确认已完成返还/归档、无未解除留存限制及不可逆清理')
        try:
            if not rules['enabled']:raise ValueError('须先开启并核对数据留存策略和独立指令持久卷')
            journal_path()
            other_hold=select(DataRequest.id).where(DataRequest.state=='held',DataRequest.id!=ident)
            if db.scalar(other_hold.where((DataRequest.user_id==row.user_id)|(DataRequest.tenant_id==row.tenant_id)).limit(1)):
                raise ValueError('有关联的留存限制，停止清理')
            pending=[]
            if row.state=='files_pending':
                intent=read_directive(intent_path(row.id))
                if intent['identity']!=row.evidence.get('identity') or intent['scope']!=row.scope:
                    raise ValueError('待清理文件与持久指令不符')
                pending=[Path(settings.upload_dir)/relative for relative in intent['files']]
            if row.state=='files_pending':
                paths=business_files(db,None,pending)
            else:
                paths=business_files(db,row.tenant_id) if row.scope=='business' else []
            if row.state!='files_pending':
                subject=db.get(models.Tenant,row.tenant_id) if row.scope=='business' else db.get(models.User,row.user_id)
                if not subject or not subject.lifecycle_ref:raise ValueError('清理对象缺少可核实的持久身份')
                row.evidence={**row.evidence,'identity':subject.lifecycle_ref,'files':paths,'execution_reason':payload.reason,'executed_by':actor.id,'archive_return_confirmed':True,'no_legal_hold':True}
                if row.scope=='business':purge_business(db,row.tenant_id)
                else:purge_account(db,row.user_id)
                db.flush()
                record_directive(row)
                row.state='files_pending'
                row.message='主库已清理，正在核对附件和备份清除'
                if row.backup_due_at is None:
                    row.backup_due_at=now()+timedelta(days=rules['backup_days'])
                    row.evidence={**row.evidence,'backup_days':rules['backup_days']}
            db.commit()
            for raw in business_files(db,None,paths) if paths else []:safe_attachment(raw).unlink(missing_ok=True)
            row.state='completed';row.message='主库及在线附件已清理，法定交易证据限制保留；备份清除期限见本申请';row.evidence={**row.evidence,'online_completed_at':now().isoformat()}
        except Exception as exc:
            db.rollback();row=db.get(DataRequest,ident)
            if row.state!='files_pending':row.state='failed'
            row.message='清理未完整完成，必须重放持久指令并核对；错误类别：'+type(exc).__name__
    db.add(PlatformAudit(actor_id=actor.id,actor=actor.username,action='数据权利请求处理',reason=payload.action+'；'+payload.reason,tenant_id=row.tenant_id,method='POST',path='/api/platform/data-lifecycle/'+ident,status_code=200))
    db.commit();return out(row)


def read_directive(path):
    if path.is_symlink() or path.stat().st_mode&0o077:raise RuntimeError('删除指令文件不安全')
    data=json.loads(path.read_text())
    tag=data.pop('signature','')
    if not hmac.compare_digest(tag,signature(data)) or data['deployment']!=os.environ['CW_DELETION_DEPLOYMENT_ID'] or path.stem!=data['id']:
        raise RuntimeError('删除指令未通过部署与完整性核验')
    return data

def replay(db):
    """Must run before HTTP/workers after restoration; a missing configured journal fails closed."""
    if not journal_required(db):return
    root=journal_path()
    expected=policy(db).get('deployment')
    if expected and expected!=os.getenv('CW_DELETION_DEPLOYMENT_ID'):raise RuntimeError('恢复的部署标识不匹配')
    restore_holds(db,root)
    db.commit()
    for case_id in db.scalars(select(DataRequest.id).where(DataRequest.state.in_(('files_pending','completed')))):
        if not intent_path(case_id).is_file():raise RuntimeError('已执行申请缺少独立删除指令，拒绝启动')
    for path in root.glob('*.json'):
        data=read_directive(path)
        model=models.Tenant if data['scope']=='business' else models.User
        subject=db.execute(select(model).where(model.lifecycle_ref==data['identity'])).scalar_one_or_none()
        if not subject:raise RuntimeError('备份无法对应指令中的持久身份，停止开放')
        tid=uid=subject.id
        held=select(DataRequest.id).where(DataRequest.state=='held')
        if db.scalar(held.where(DataRequest.tenant_id==tid if data['scope']=='business' else DataRequest.user_id==uid).limit(1)):
            raise RuntimeError('删除指令与留存限制冲突，须隔离核对')
        pending=[Path(settings.upload_dir)/relative for relative in data['files']]
        if data['scope']=='business':
            paths=business_files(db,tid,pending)
            purge_business(db,tid)
        elif data['scope']=='account' and not pending:
            paths=[]
            purge_account(db,uid)
        else:raise RuntimeError('删除指令范围无效，拒绝启动')
        db.commit()
        for raw in business_files(db,None,paths) if paths else []:safe_attachment(raw).unlink(missing_ok=True)
        case=db.get(DataRequest,data['id'])
        if case and case.state!='completed':
            case.state='completed'
            case.message='独立指令已重放，已核对主库及在线附件清理'
            case.evidence={**case.evidence,'online_completed_at':now().isoformat()}
            db.commit()



def tick(db,at=None):
    row=db.get(PlatformBusinessConfig,'data_retention',populate_existing=True,with_for_update=True)
    rules=policy(db)
    if row is None or not rules['enabled']:return
    revision=row.revision
    journal_path();at=at or now()
    # Minimal security logs only; financial, payment and agreement evidence never swept by age.
    cutoff=at-timedelta(days=rules['security_log_days'])
    held={r.tenant_id for r in db.scalars(select(DataRequest).where(DataRequest.state=='held'))}
    stmt=delete(models.OperationLog).where(models.OperationLog.created_at<cutoff,models.OperationLog.path.in_(('/api/auth/login','/api/auth/me','/api/auth/switch-tenant')))
    if None in held:return
    if held:stmt=stmt.where(models.OperationLog.tenant_id.not_in(list(held)))
    db.execute(stmt)
    db.execute(delete(EmailChallenge).where(EmailChallenge.expires_at<at-timedelta(days=rules['email_challenge_days'])))
    db.commit()
    from . import platform_backups
    platform_backups.expire_by_age(db,at,rules['backup_days'],policy_revision=revision)


class RetentionPolicyIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    enabled:bool
    confirmed:bool=False
    expected_revision:int|None=Field(default=None,ge=0)
    reason:str|None=Field(default=None,max_length=300)
    business_days:int|None=Field(default=None,strict=True,ge=1,le=3650)
    backup_days:int|None=Field(default=None,strict=True,ge=1,le=3650)
    security_log_days:int|None=Field(default=None,strict=True,ge=1,le=3650)
    email_challenge_days:int|None=Field(default=None,strict=True,ge=1,le=3650)
    response_workdays:int|None=Field(default=None,strict=True,ge=1,le=365)

@router.put('/api/platform/data-lifecycle')
def set_policy(payload:RetentionPolicyIn,db=Depends(get_db),actor=Depends(require_super_admin)):
    if not payload.confirmed:raise HTTPException(422,'请确认已核对分类留存与独立持久卷，法定证据不按年龄自动删除')
    lock(db)
    row=db.scalar(select(PlatformBusinessConfig).where(PlatformBusinessConfig.key=='data_retention').with_for_update())
    current=policy(db)
    revision=row.revision if row else 0
    changed={key:getattr(payload,key) for key in PERIOD_LABELS
             if getattr(payload,key) is not None and getattr(payload,key)!=current[key]}
    if (changed or payload.expected_revision is not None) and payload.expected_revision!=revision:
        raise HTTPException(409,'留存规则已更新，请刷新后重新修改')
    reason=(payload.reason or '').strip()
    if changed and len(reason)<8:
        raise HTTPException(422,'请填写至少8字的留存规则变更依据')
    if payload.enabled:
        try:journal_path()
        except ValueError as exc:raise HTTPException(409,str(exc)) from None
    if payload.enabled and not current['enabled']:
        for held in db.scalars(select(DataRequest).where(DataRequest.state=='held')):
            save_hold(db,held,True)
    value={**current,**changed,'enabled':payload.enabled,'deployment':current.get('deployment') or os.getenv('CW_DELETION_DEPLOYMENT_ID')}
    if row:row.value=value;row.revision+=1
    else:db.add(PlatformBusinessConfig(key='data_retention',value=value))
    changes='；'.join(f'{PERIOD_LABELS[key]} {current[key]} → {value[key]}' for key in changed)
    audit_reason='；'.join(part for part in (changes,reason,'定时清理启用='+str(payload.enabled)) if part)
    db.add(PlatformAudit(actor_id=actor.id,actor=actor.username,action='更新分类留存策略',reason=audit_reason,method='PUT',path='/api/platform/data-lifecycle',status_code=200))
    db.commit();return admin_read(db,actor)
