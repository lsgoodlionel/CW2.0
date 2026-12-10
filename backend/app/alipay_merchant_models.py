"""平台第三方应用配置与独立于账务备份的租户授权。"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .tenant import TenantMixin


class MerchantApplication(Base):
    __tablename__ = 'alipay_merchant_application'

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(Boolean)
    settings_json: Mapped[dict] = mapped_column(JSON)
    encrypted_material: Mapped[str] = mapped_column(Text, default='')


class MerchantGrant(Base, TenantMixin):
    __tablename__ = 'alipay_merchant_grants'

    tenant_id: Mapped[int] = mapped_column(ForeignKey('tenants.id'), primary_key=True)
    connection_id: Mapped[str] = mapped_column(ForeignKey('transaction_connections.id', ondelete='CASCADE'), unique=True)
    app_revision: Mapped[str] = mapped_column(String(32))
    merchant_id: Mapped[str] = mapped_column(String(16), unique=True)
    merchant_app_id: Mapped[str] = mapped_column(String(32))
    company_fingerprint: Mapped[str] = mapped_column(String(64))
    confirmed_by: Mapped[int] = mapped_column(Integer)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime)
    encrypted_tokens: Mapped[str] = mapped_column(Text, default='')
    access_expires_at: Mapped[datetime] = mapped_column(DateTime)
    refresh_expires_at: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(String(300), default='')


class MerchantAttempt(Base, TenantMixin):
    __tablename__ = 'alipay_merchant_attempts'

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    actor_id: Mapped[int] = mapped_column(Integer, index=True)
    app_revision: Mapped[str] = mapped_column(String(32))
    company_fingerprint: Mapped[str] = mapped_column(String(64))
    connection_stamp: Mapped[str] = mapped_column(String(64), default='')
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    code_digest: Mapped[str | None] = mapped_column(String(64), unique=True)
    encrypted_result: Mapped[str] = mapped_column(Text, default='')
    status: Mapped[str] = mapped_column(String(20), default='waiting')
    message: Mapped[str] = mapped_column(String(300), default='')
