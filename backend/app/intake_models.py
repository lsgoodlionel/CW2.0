"""智能收集的原件、识别快照与人工归属状态。"""
from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .tenant import TenantMixin


class IntakeDocument(Base, TenantMixin):
    __tablename__ = "intake_documents"
    __table_args__ = (UniqueConstraint("tenant_id", "sha256", name="uq_intake_tenant_hash"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_path: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="needs_review", nullable=False)
    document_type: Mapped[str] = mapped_column(String(24), default="unknown", nullable=False)
    extracted_fields: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    warnings: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    voucher_id: Mapped[int | None] = mapped_column(ForeignKey("vouchers.id", ondelete="SET NULL"), nullable=True)
    expense_claim_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_claims.id", ondelete="SET NULL"), nullable=True, index=True)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("intake_batches.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)


class IntakeBatch(Base, TenantMixin):
    __tablename__ = "intake_batches"
    __table_args__ = (UniqueConstraint("tenant_id", "idempotency_key", name="uq_intake_batch_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)
    grouping_status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued", nullable=False)
    grouping_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    grouping_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    grouping_completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    grouping_error: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
