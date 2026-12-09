"""存量SaaS账套责任人迁移；只用于有一致性备份的维护窗口，不开放平台HTTP代授权。"""
from sqlalchemy import select
from fastapi import HTTPException
from . import models
from .config import settings
from .identity_models import PlatformAudit

def assign(db,tenant_id,user_id,membership_id,*,apply=False):
    if settings.deploy_mode!='saas':raise HTTPException(409,'仅SaaS存量责任人迁移使用')
    user=db.get(models.User,user_id);tenant=db.get(models.Tenant,tenant_id)
    member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.id==membership_id,models.TenantMembership.tenant_id==tenant_id,models.TenantMembership.user_id==user_id).with_for_update())
    if not user or not tenant or not member or not member.is_active or user.is_super_admin or not user.is_active or not user.email_verified_at:raise HTTPException(409,'须为本企业现有启用的独立普通成员，并已由本人验证邮箱；不新建成员或转换平台账号')
    other=db.scalar(select(models.TenantMembership.id).join(models.User,models.User.id==models.TenantMembership.user_id).where(models.TenantMembership.tenant_id==tenant_id,models.TenantMembership.is_tenant_admin.is_(True),models.TenantMembership.is_active.is_(True),models.User.is_super_admin.is_(False),models.User.is_active.is_(True),models.User.id!=user_id).limit(1))
    if other:raise HTTPException(409,'企业已有有效管理员，请由原管理员邀请和管理，不使用存量迁移')
    result=dict(tenant_id=tenant_id,user_id=user_id,membership_id=membership_id,already_admin=bool(member.is_tenant_admin),applied=False)
    if apply and not member.is_tenant_admin:
        member.is_tenant_admin=True;user.auth_version=(user.auth_version or 0)+1
        db.add(PlatformAudit(actor_id=None,actor='server-maintenance',action='存量企业责任人迁移（已验证现有成员）',method='CLI',path=f'/maintenance/tenant-owner/{tenant_id}/member/{membership_id}',status_code=200))
        db.commit();result['applied']=True
    return result
