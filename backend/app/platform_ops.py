"""平台运营只读统计：只返回数量、订阅及自身收款，不返回企业账务内容。"""
from collections import deque
from datetime import datetime,timezone
from pathlib import Path
import os,shutil,time,threading
from decimal import Decimal
from fastapi import APIRouter,Depends
from sqlalchemy import select,func,text
from starlette.middleware.base import BaseHTTPMiddleware
from . import models
from .database import get_db
from .config import settings
from .routers.platform import require_super_admin
from .tenant import set_current_tenant
from .version import APP_VERSION,build_commit,RELEASE_DATE

router=APIRouter(prefix='/api/platform',tags=['platform'])
started=time.monotonic();samples=deque(maxlen=2500);guard=threading.Lock()

class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self,request,call_next):
        begin=time.monotonic();status=500
        try:
            response=await call_next(request);status=response.status_code;return response
        finally:
            # 不采URL、用户、IP、正文、金额或租户标识。
            with guard:samples.append((time.monotonic(),status,round((time.monotonic()-begin)*1000,2)))

@router.get('/audit')
def audit(db=Depends(get_db),_=Depends(require_super_admin)):
    from .identity_models import PlatformAudit
    return [{key:getattr(row,key) for key in ('id','actor','action','reason','target_user_id','tenant_id','method','path','status_code','created_at')} for row in db.scalars(select(PlatformAudit).order_by(PlatformAudit.id.desc()).limit(100))]

@router.get('/overview')
def overview(db=Depends(get_db),_=Depends(require_super_admin)):
    set_current_tenant(None)
    def count(cls):return db.scalar(select(func.count()).select_from(cls)) or 0
    def grouped(cls):return dict(db.execute(select(cls.tenant_id,func.count()).group_by(cls.tenant_id)).all())
    from .intake_models import IntakeDocument
    from .payment_models import PaymentOrder
    members=dict(db.execute(select(models.TenantMembership.tenant_id,func.count()).join(models.User,models.User.id==models.TenantMembership.user_id).where(models.User.is_super_admin.is_(False)).group_by(models.TenantMembership.tenant_id)).all());vouchers=grouped(models.Voucher);files=grouped(models.Attachment);originals=grouped(IntakeDocument)
    tenants=list(db.scalars(select(models.Tenant).order_by(models.Tenant.id)))
    data=[dict(id=t.id,name=t.name,code=t.code,active=t.is_active,status=t.status,plan=t.plan,expires_at=t.expires_at,member_count=members.get(t.id,0),voucher_count=vouchers.get(t.id,0),attachment_count=files.get(t.id,0),original_count=originals.get(t.id,0)) for t in tenants]
    disk=shutil.disk_usage(Path(settings.upload_dir).parent if Path(settings.upload_dir).parent.exists() else Path.cwd())
    with guard:recent=[v for v in samples if time.monotonic()-v[0]<=300]
    latencies=sorted(v[2] for v in recent)
    return dict(at=datetime.now(timezone.utc).isoformat(),version=APP_VERSION,build_commit=build_commit(),release_date=RELEASE_DATE,
        privacy='仅运营统计；不提供企业资料、科目、凭证内容、附件文件名、银行税号或业务金额。一个租户对应一个独立账套。',
        summary=dict(tenants=len(tenants),active_tenants=sum(t.is_active for t in tenants),users=count(models.User),active_users=db.scalar(select(func.count()).select_from(models.User).where(models.User.is_active.is_(True))),memberships=sum(members.values()),vouchers=sum(vouchers.values()),attachments=sum(files.values()),originals=sum(originals.values()),platform_orders=count(PaymentOrder),platform_paid_amount=str(Decimal(db.scalar(select(func.coalesce(func.sum(PaymentOrder.amount_fen),0)).where(PaymentOrder.state=='paid')) or 0)/100)),
        server=dict(database_ok=db.scalar(text('SELECT 1'))==1,uptime_seconds=int(time.monotonic()-started),disk_total=disk.total,disk_free=disk.free,disk_used_percent=round(disk.used/disk.total*100,1),process_id=os.getpid(),load_average=list(os.getloadavg()) if hasattr(os,'getloadavg') else [],requests_last_5m=len(recent),errors_5xx=sum(v[1]>=500 for v in recent),latency_p95_ms=latencies[min(len(latencies)-1,int(len(latencies)*.95))] if latencies else None),tenants=data)
