"""收集批次的归组快照，批次结束后可跨进程恢复。"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .tenant import TenantMixin


class IntakeBatchGroup(Base, TenantMixin):
    __tablename__ = "intake_batch_groups"
    __table_args__ = (
        UniqueConstraint("tenant_id", "batch_id", "member_key", name="uq_intake_batch_group_members"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("intake_batches.id", ondelete="CASCADE"), nullable=False, index=True)
    member_key: Mapped[str] = mapped_column(String(255), nullable=False)
    document_ids: Mapped[list[int]] = mapped_column(JSON, nullable=False)
    reasons: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="needs_review")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
