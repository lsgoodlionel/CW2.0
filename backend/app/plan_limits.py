"""套餐策略。旧订阅保留空快照，目录调整只作用于后续开通或续订。"""
from calendar import monthrange
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from . import models

Module = Literal['expense_apply', 'expense', 'contract', 'tax']
OPTIONAL_MODULES = {'expense_apply', 'expense', 'contract', 'tax'}


class PlanLimits(BaseModel):
    model_config = ConfigDict(extra='forbid')
    max_members: int = Field(default=0, ge=0, le=100000, strict=True)
    monthly_manual_vouchers: int = Field(default=0, ge=0, le=1000000, strict=True)
    modules: list[Module] | None = Field(default=None, max_length=4)


def member_limit_exceeded(db, tenant):
    limit = (tenant.plan_limits or {}).get('max_members', 0)
    return bool(limit and member_count(db, tenant.id) >= limit)


def member_count(db, tenant_id):
    return db.scalar(select(func.count()).select_from(models.TenantMembership)
        .join(models.User, models.User.id == models.TenantMembership.user_id)
        .where(models.TenantMembership.tenant_id == tenant_id, models.User.is_super_admin.is_(False))) or 0


def module_allowed(tenant, module: str | None):
    enabled = (tenant.plan_limits or {}).get('modules') if tenant else None
    return module not in OPTIONAL_MODULES or enabled is None or module in enabled


def require_manual_voucher_capacity(db, voucher_date):
    from .config import is_saas
    from .payment_service import lock
    from .tenant import get_current_tenant
    tid = get_current_tenant()
    if not is_saas() or tid is None:
        return
    tenant = db.get(models.Tenant, tid)
    if not tenant or not (tenant.plan_limits or {}).get('monthly_manual_vouchers'):
        return
    lock(db)
    tenant = db.scalar(select(models.Tenant).where(models.Tenant.id == tid)
        .with_for_update().execution_options(populate_existing=True))
    limit = (tenant.plan_limits or {}).get('monthly_manual_vouchers')
    if not limit:
        return
    first = voucher_date.replace(day=1)
    last = first.replace(day=monthrange(first.year, first.month)[1])
    count = db.scalar(select(func.count()).select_from(models.Voucher).where(
        models.Voucher.tenant_id == tid, models.Voucher.voucher_date >= first,
        models.Voucher.voucher_date <= last)) or 0
    if count >= limit:
        raise HTTPException(409, f'该凭证月份已达套餐凭证数量上限（{limit} 张），暂不能新增手工凭证')
