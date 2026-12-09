"""移出账套只撤本企业权限，不删除共享邮箱身份；保留至少一位有效负责人。"""
from fastapi import HTTPException
from sqlalchemy import select,func,delete
from . import models

def remove(db,membership):
    user=db.get(models.User,membership.user_id)
    if membership.is_tenant_admin and membership.is_active and user and user.is_active and not user.is_super_admin:
        remaining=db.scalar(select(func.count()).select_from(models.TenantMembership).join(models.User,models.User.id==models.TenantMembership.user_id).where(models.TenantMembership.tenant_id==membership.tenant_id,models.TenantMembership.id!=membership.id,models.TenantMembership.is_active.is_(True),models.TenantMembership.is_tenant_admin.is_(True),models.User.is_active.is_(True),models.User.is_super_admin.is_(False))) or 0
        if not remaining:raise HTTPException(409,'至少保留一位启用的企业管理员；平台可停用账套，不可清空负责人后接管')
    db.execute(delete(models.UserRole).where(models.UserRole.tenant_id==membership.tenant_id,models.UserRole.user_id==membership.user_id).execution_options(skip_tenant=True))
    db.delete(membership)
