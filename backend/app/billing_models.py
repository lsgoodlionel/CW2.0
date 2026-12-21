"""运营方资料及订阅售后台账；全局表，路由必须显式校验平台/订单租户。"""
from datetime import datetime,timezone
from sqlalchemy import String,Integer,Text,JSON,DateTime,ForeignKey,UniqueConstraint,func
from sqlalchemy.orm import Mapped,mapped_column
from .database import Base
from .payment_models import ident


class PlatformBusinessConfig(Base):
    __tablename__='platform_business_config'
    key:Mapped[str]=mapped_column(String(30),primary_key=True)
    value:Mapped[dict]=mapped_column(JSON,default=dict)
    revision:Mapped[int]=mapped_column(Integer,default=1)


class PaymentRefund(Base):
    __tablename__='payment_refunds'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=ident)
    order_no:Mapped[str]=mapped_column(ForeignKey('payment_orders.order_no'),index=True)
    tenant_id:Mapped[int]=mapped_column(ForeignKey('tenants.id'),index=True)
    amount_fen:Mapped[int]=mapped_column(Integer)
    reason:Mapped[str]=mapped_column(String(300))
    state:Mapped[str]=mapped_column(String(30),default='requested')
    result:Mapped[str]=mapped_column(String(500),default='等待平台审核，尚未发起原路退款')
    entitlement:Mapped[str]=mapped_column(String(30),default='unchanged')
    provider_refund_no:Mapped[str]=mapped_column(String(100),default='')
    creator_id:Mapped[int|None]=mapped_column(Integer,nullable=True)
    operator_id:Mapped[int|None]=mapped_column(Integer,nullable=True)
    request_key:Mapped[str]=mapped_column(String(64))
    created_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
    updated_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
    __table_args__=(UniqueConstraint('tenant_id','request_key',name='uq_billing_refund_request'),)


class SubscriptionInvoice(Base):
    __tablename__='subscription_invoices'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=ident)
    order_no:Mapped[str]=mapped_column(ForeignKey('payment_orders.order_no'),unique=True)
    tenant_id:Mapped[int]=mapped_column(ForeignKey('tenants.id'),index=True)
    amount_fen:Mapped[int]=mapped_column(Integer)
    buyer:Mapped[dict]=mapped_column(JSON)
    issuer_snapshot:Mapped[dict]=mapped_column(JSON,default=dict)
    state:Mapped[str]=mapped_column(String(30),default='requested')
    result:Mapped[str]=mapped_column(String(500),default='申请已保存，尚未开具')
    provider_apply_id:Mapped[str]=mapped_column(String(100),default='')
    invoice_no:Mapped[str]=mapped_column(String(100),default='')
    file_url:Mapped[str]=mapped_column(Text,default='')
    created_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
    updated_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())


class ProviderMessage(Base):
    __tablename__='provider_messages'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=ident)
    app_id:Mapped[str]=mapped_column(String(80))
    notify_id:Mapped[str]=mapped_column(String(128))
    method:Mapped[str]=mapped_column(String(150))
    digest:Mapped[str]=mapped_column(String(64))
    encrypted_payload:Mapped[str]=mapped_column(Text)
    state:Mapped[str]=mapped_column(String(30),default='received')
    result:Mapped[str]=mapped_column(String(500),default='已验签留存，等待分类核对')
    tenant_id:Mapped[int|None]=mapped_column(Integer,nullable=True,index=True)
    attempts:Mapped[int]=mapped_column(Integer,default=0)
    lease_until:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)
    created_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
    __table_args__=(UniqueConstraint('app_id','notify_id',name='uq_alipay_from_message'),)


class UserNotice(Base):
    __tablename__='user_notices'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=ident)
    user_id:Mapped[int]=mapped_column(ForeignKey('users.id'),index=True)
    tenant_id:Mapped[int|None]=mapped_column(Integer,nullable=True,index=True)
    event_key:Mapped[str]=mapped_column(String(64))
    title:Mapped[str]=mapped_column(String(150))
    message:Mapped[str]=mapped_column(String(1000))
    link:Mapped[str]=mapped_column(String(300),default='')
    read_at:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)
    created_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
    __table_args__=(UniqueConstraint('user_id','event_key',name='uq_personal_business_notice'),)


class RefundSettlement(Base):
    """Immutable calculation saved before any gateway call; global, order-owner checked."""
    __tablename__='refund_settlements'
    refund_id:Mapped[str]=mapped_column(ForeignKey('payment_refunds.id'),primary_key=True)
    calculation:Mapped[dict]=mapped_column(JSON)
    outcome:Mapped[dict]=mapped_column(JSON,default=dict)


class DataRequest(Base):
    __tablename__='data_lifecycle_requests'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=ident)
    tenant_id:Mapped[int|None]=mapped_column(Integer,nullable=True,index=True)
    user_id:Mapped[int]=mapped_column(Integer)
    scope:Mapped[str]=mapped_column(String(20))
    state:Mapped[str]=mapped_column(String(30),default='requested')
    message:Mapped[str]=mapped_column(String(500),default='待核实身份、范围及法定留存；尚未删除')
    reason:Mapped[str]=mapped_column(String(500))
    evidence:Mapped[dict]=mapped_column(JSON,default=dict)
    created_at:Mapped[datetime]=mapped_column(DateTime,default=lambda:datetime.now(timezone.utc).replace(tzinfo=None))
    reply_due_at:Mapped[datetime]=mapped_column(DateTime)
    delete_due_at:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)
    backup_due_at:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)
