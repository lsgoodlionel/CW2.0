"""租户交易接入台账；与平台套餐支付配置及订单完全独立。"""
import uuid
from datetime import datetime
from sqlalchemy import String, Text, Boolean, Integer, DateTime, JSON, LargeBinary, ForeignKey, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from .database import Base
from .tenant import TenantMixin

def ident(): return uuid.uuid4().hex

class TransactionConnection(Base, TenantMixin):
    __tablename__ = 'transaction_connections'
    __table_args__ = (UniqueConstraint('tenant_id', 'provider', name='uq_transaction_connection_provider'),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=ident)
    provider: Mapped[str] = mapped_column(String(20))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    settings_json: Mapped[dict] = mapped_column(JSON, default=dict)
    encrypted_material: Mapped[str] = mapped_column(Text, default='')
    secret_scope: Mapped[int | None] = mapped_column(Integer, nullable=True)
    validation: Mapped[dict] = mapped_column(JSON, default=dict)
    verified_fingerprint: Mapped[str] = mapped_column(String(64), default='')
    company_fingerprint: Mapped[str] = mapped_column(String(64), default='')
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_sync: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_draft: Mapped[bool] = mapped_column(Boolean, default=False)
    rules: Mapped[list] = mapped_column(JSON, default=list)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

class TransactionRun(Base, TenantMixin):
    __tablename__ = 'transaction_runs'
    __table_args__ = (UniqueConstraint('connection_id','event_key',name='uq_transaction_notification_event'),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=ident)
    connection_id: Mapped[str] = mapped_column(ForeignKey('transaction_connections.id'), index=True)
    source: Mapped[str] = mapped_column(String(20))
    period: Mapped[str] = mapped_column(String(10))
    event_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default='running')
    imported: Mapped[int] = mapped_column(Integer, default=0)
    duplicate: Mapped[int] = mapped_column(Integer, default=0)
    exceptions: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(String(300), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

class TransactionStatement(Base, TenantMixin):
    __tablename__ = 'transaction_statements'
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=ident)
    connection_id: Mapped[str] = mapped_column(ForeignKey('transaction_connections.id'), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey('transaction_runs.id'))
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)
    filename: Mapped[str] = mapped_column(String(200))
    mime_type: Mapped[str] = mapped_column(String(100))
    verification: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

class ExternalTransaction(Base, TenantMixin):
    __tablename__ = 'external_transactions'
    __table_args__ = (UniqueConstraint('tenant_id', 'connection_id', 'external_key', name='uq_external_transaction_identity'),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=ident)
    connection_id: Mapped[str] = mapped_column(ForeignKey('transaction_connections.id'), index=True)
    statement_id: Mapped[str] = mapped_column(ForeignKey('transaction_statements.id'))
    external_key: Mapped[str] = mapped_column(String(150))
    transaction_no: Mapped[str] = mapped_column(String(100), default='', index=True)
    order_no: Mapped[str] = mapped_column(String(100), default='')
    occurred_at: Mapped[str] = mapped_column(String(40))
    direction: Mapped[str] = mapped_column(String(10))
    amount_fen: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(10), default='CNY')
    kind: Mapped[str] = mapped_column(String(80), default='')
    description: Mapped[str] = mapped_column(String(300), default='')
    counterparty: Mapped[str] = mapped_column(String(200), default='')
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    issues: Mapped[list] = mapped_column(JSON, default=list)
    voucher_id: Mapped[int | None] = mapped_column(ForeignKey('vouchers.id', ondelete='SET NULL'), nullable=True)
    voucher_fingerprint: Mapped[str] = mapped_column(String(64), default='')
    state: Mapped[str] = mapped_column(String(30), default='pending')
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reviewer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TransactionDocument(Base, TenantMixin):
    """官方资金文件及可靠补件任务；连接/期间隔离，原件哈希不替代逐笔金额核验。"""
    __tablename__ = 'transaction_documents'
    __table_args__ = (UniqueConstraint('connection_id','kind','request_key',name='uq_transaction_document_request'),)
    id: Mapped[str] = mapped_column(String(32),primary_key=True,default=ident)
    connection_id: Mapped[str] = mapped_column(ForeignKey('transaction_connections.id'),index=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey('transaction_runs.id'),nullable=True)
    kind: Mapped[str] = mapped_column(String(30))
    period: Mapped[str] = mapped_column(String(10),index=True)
    request_key: Mapped[str] = mapped_column(String(150))
    business_ref: Mapped[str] = mapped_column(String(150),default='')
    state: Mapped[str] = mapped_column(String(30),default='queued')
    content: Mapped[bytes] = mapped_column(LargeBinary,default=b'')
    sha256: Mapped[str] = mapped_column(String(64),default='')
    filename: Mapped[str] = mapped_column(String(200),default='')
    mime_type: Mapped[str] = mapped_column(String(100),default='application/octet-stream')
    verification: Mapped[dict] = mapped_column(JSON,default=dict)
    attempts: Mapped[int] = mapped_column(Integer,default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime,nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime,nullable=True)
    message: Mapped[str] = mapped_column(String(500),default='等待取得官方原文件；已有资金流水不重复导入')
    created_at: Mapped[datetime] = mapped_column(DateTime,server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime,server_default=func.now())
