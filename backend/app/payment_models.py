"""平台收款台账；不混入租户财务账。每个入口必须显式校验租户或超管权限。"""
import uuid
from datetime import datetime
from sqlalchemy import String, Integer, Text, Boolean, DateTime, ForeignKey, JSON, func, UniqueConstraint,false
from sqlalchemy.orm import Mapped, mapped_column
from .database import Base

def ident(): return uuid.uuid4().hex

class PaymentConfig(Base):
    __tablename__='payment_configs'
    id: Mapped[str]=mapped_column(String(32),primary_key=True,default=ident)
    provider: Mapped[str]=mapped_column(String(20),index=True)
    environment: Mapped[str]=mapped_column(String(20),default='production')
    app_id: Mapped[str]=mapped_column(String(300),default='')
    merchant_id: Mapped[str]=mapped_column(String(80),default='')
    signing_mode: Mapped[str]=mapped_column(String(30),default='certificate')
    encryption_mode: Mapped[str]=mapped_column(String(20),default='AES')
    public_origin: Mapped[str]=mapped_column(String(300),default='')
    enabled: Mapped[bool]=mapped_column(Boolean,default=False)
    encrypted_material: Mapped[str]=mapped_column(Text,default='')
    validation: Mapped[dict]=mapped_column(JSON,default=dict)
    connection_test: Mapped[dict]=mapped_column(JSON,default=dict)
    created_at: Mapped[datetime]=mapped_column(DateTime,server_default=func.now())

class PaymentChannel(Base):
    __tablename__='payment_channels'
    provider: Mapped[str]=mapped_column(String(20),primary_key=True)
    config_id: Mapped[str]=mapped_column(ForeignKey('payment_configs.id'))

class PaymentOrder(Base):
    __tablename__='payment_orders'
    order_no: Mapped[str]=mapped_column(String(64),primary_key=True)
    tenant_id: Mapped[int]=mapped_column(ForeignKey('tenants.id'),index=True)
    creator_id: Mapped[int | None]=mapped_column(Integer,nullable=True)
    provider: Mapped[str]=mapped_column(String(20))
    config_id: Mapped[str]=mapped_column(ForeignKey('payment_configs.id'))
    amount_fen: Mapped[int]=mapped_column(Integer)
    currency: Mapped[str]=mapped_column(String(3),default='CNY')
    plan_code: Mapped[str]=mapped_column(String(20))
    plan_snapshot: Mapped[dict]=mapped_column(JSON,default=dict)
    tenant_snapshot: Mapped[dict]=mapped_column(JSON,default=dict)
    state: Mapped[str]=mapped_column(String(20),default='pending')
    fulfillment: Mapped[str]=mapped_column(String(30),default='awaiting_payment')
    issue: Mapped[str]=mapped_column(String(300),default='')
    provider_trade_no: Mapped[str | None]=mapped_column(String(100),nullable=True)
    checkout_data: Mapped[dict]=mapped_column(JSON,default=dict)
    expires_at: Mapped[datetime]=mapped_column(DateTime)
    paid_at: Mapped[datetime | None]=mapped_column(DateTime,nullable=True)
    last_query_at: Mapped[datetime | None]=mapped_column(DateTime,nullable=True)
    idempotency_key: Mapped[str]=mapped_column(String(64))
    tenant_hidden: Mapped[bool]=mapped_column(Boolean,default=False,server_default=false())
    replaces_order_no: Mapped[str | None]=mapped_column(String(64),nullable=True)
    created_at: Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
    __table_args__=(UniqueConstraint('tenant_id','idempotency_key',name='uq_payment_order_retry'),
                   UniqueConstraint('provider','provider_trade_no',name='uq_payment_provider_trade'))

class PaymentEvent(Base):
    __tablename__='payment_events'
    id: Mapped[str]=mapped_column(String(32),primary_key=True,default=ident)
    order_no: Mapped[str]=mapped_column(ForeignKey('payment_orders.order_no'),index=True)
    source: Mapped[str]=mapped_column(String(20))
    digest: Mapped[str]=mapped_column(String(64))
    result: Mapped[str]=mapped_column(String(60))
    created_at: Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
    __table_args__=(UniqueConstraint('order_no','digest',name='uq_payment_event_digest'),)

class SubscriptionGrant(Base):
    __tablename__='subscription_grants'
    order_no: Mapped[str]=mapped_column(ForeignKey('payment_orders.order_no'),primary_key=True)
    before: Mapped[dict]=mapped_column(JSON)
    after: Mapped[dict]=mapped_column(JSON)
    created_at: Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
