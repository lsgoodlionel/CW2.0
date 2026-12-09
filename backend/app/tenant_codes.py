"""运营支持/对账标识；权限隔离仍只认不可混淆的tenant_id。"""
import uuid
from sqlalchemy import select
from .models import Tenant

def assign(db,tenant):
    if (tenant.code or '').strip():return tenant.code
    db.flush()
    candidate=f'CW{tenant.id:06d}'
    if db.scalar(select(Tenant.id).where(Tenant.code==candidate,Tenant.id!=tenant.id)):
        candidate+='-'+uuid.uuid4().hex[:8]
    tenant.code=candidate
    return candidate

def backfill(db):
    for tenant in db.scalars(select(Tenant).order_by(Tenant.id)):
        assign(db,tenant)
