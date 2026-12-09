"""平台特殊账号恢复：目标企业、原因和影响范围必须明确；不读取账务或代设口令。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import select
from . import models, email_identity, mail_service as mail
from .database import get_db
from .routers.platform import require_super_admin
from .identity_models import PlatformAudit
from .config import is_saas
from .tenant import set_current_tenant

router=APIRouter(prefix='/api/platform',tags=['platform-account-recovery'])

class RecoveryIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    tenant_id:int
    reason:str=Field(min_length=15,max_length=500)
    display_name:str|None=Field(default=None,max_length=60)
    member_active:bool|None=None
    is_tenant_admin:bool|None=None
    global_active:bool|None=None
    acknowledge_all_tenants:bool=False
    send_reset:bool=False

@router.post('/users/{user_id}/recovery')
def recover(user_id:int,payload:RecoveryIn,db=Depends(get_db),actor=Depends(require_super_admin)):
    if not is_saas():raise HTTPException(409,'特殊企业账号恢复仅供SaaS平台使用')
    set_current_tenant(None)
    tenant=db.get(models.Tenant,payload.tenant_id)
    user=db.get(models.User,user_id)
    member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.tenant_id==payload.tenant_id,models.TenantMembership.user_id==user_id).with_for_update())
    if not tenant or not user or not member or user.is_super_admin:raise HTTPException(404,'目标企业现有普通成员不存在；新成员须经企业邀请及本人验证')
    if all(v is None for v in (payload.display_name,payload.member_active,payload.is_tenant_admin,payload.global_active)) and not payload.send_reset:raise HTTPException(422,'请指定至少一项账号恢复操作')
    if payload.global_active is not None and not payload.acknowledge_all_tenants:raise HTTPException(422,'全局启停会影响该账号所有企业，请明确确认影响范围')
    if payload.is_tenant_admin and (not user.email or not user.email_verified_at or not (user.is_active or payload.global_active is True)):
        raise HTTPException(409,'授予企业管理员须目标成员本人已验证邮箱且全局账号启用')
    if member.is_tenant_admin and member.is_active and user.is_active and (payload.member_active is False or payload.is_tenant_admin is False or payload.global_active is False):
        other=db.scalar(select(models.TenantMembership.id).join(models.User,models.User.id==models.TenantMembership.user_id).where(models.TenantMembership.tenant_id==tenant.id,models.TenantMembership.user_id!=user.id,models.TenantMembership.is_tenant_admin.is_(True),models.TenantMembership.is_active.is_(True),models.User.is_active.is_(True),models.User.is_super_admin.is_(False)).limit(1))
        if not other:raise HTTPException(409,'不能停用或撤销本企业最后一位有效管理员')
    if payload.global_active is False and user.is_active:
        for relation in db.scalars(select(models.TenantMembership).where(models.TenantMembership.user_id==user.id,models.TenantMembership.is_tenant_admin.is_(True),models.TenantMembership.is_active.is_(True))):
            other=db.scalar(select(models.TenantMembership.id).join(models.User,models.User.id==models.TenantMembership.user_id).where(models.TenantMembership.tenant_id==relation.tenant_id,models.TenantMembership.user_id!=user.id,models.TenantMembership.is_tenant_admin.is_(True),models.TenantMembership.is_active.is_(True),models.User.is_active.is_(True),models.User.is_super_admin.is_(False)).limit(1))
            if not other:raise HTTPException(409,'该账号是另一企业最后一位有效管理员；须先交接，不可全局停用')
    if payload.display_name is not None:member.display_name=payload.display_name.strip()
    if payload.member_active is not None:member.is_active=payload.member_active
    if payload.is_tenant_admin is not None:member.is_tenant_admin=payload.is_tenant_admin
    if payload.global_active is not None:user.is_active=payload.global_active
    user.auth_version=(user.auth_version or 0)+1
    actions=[key for key in ('display_name','member_active','is_tenant_admin','global_active') if getattr(payload,key) is not None]
    if payload.send_reset:
        if not user.email or not user.email_verified_at or not user.is_active:raise HTTPException(409,'仅向已验证且启用的本人邮箱发送重设链接')
        email_identity.issue(db,user.email,'reset','platform-recovery',dict(actor_id=actor.id,tenant_id=tenant.id))
        actions.append('send_reset')
    if user.email and user.email_verified_at and mail.ready(mail.get(db)):
        cfg=mail.get(db)
        mail.enqueue(db,'account_recovery','account-recovery:'+str(user.id)+':'+str(user.auth_version),user.email,dict(tenant_name=tenant.name,result='、'.join(actions),link=cfg.settings_json['public_origin']+'/identity'),tenant.id)
    db.add(PlatformAudit(actor_id=actor.id,actor=actor.username,action='特殊企业账号维护：'+'、'.join(actions),reason=payload.reason.strip(),target_user_id=user.id,tenant_id=tenant.id,method='POST',path=f'/api/platform/users/{user.id}/recovery',status_code=200))
    db.commit()
    affected=[t.name for t in db.scalars(select(models.Tenant).join(models.TenantMembership,models.TenantMembership.tenant_id==models.Tenant.id).where(models.TenantMembership.user_id==user.id))] if payload.global_active is not None else [tenant.name]
    return dict(success=True,user_id=user.id,tenant_id=tenant.id,affected_tenants=affected,old_sessions_revoked=True,reset_queued=payload.send_reset)
