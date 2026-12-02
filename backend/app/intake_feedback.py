"""模型科目建议的人工反馈。仅保存受控标签与科目，不保存票面原文。"""
from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import models
from .database import Base
from .intake_models import IntakeDocument
from .tenant import TenantMixin, tenant_get


class AccountSuggestionFeedback(Base, TenantMixin):
    __tablename__ = "account_suggestion_feedback"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("intake_documents.id", ondelete="CASCADE"), nullable=False)
    model_name: Mapped[str] = mapped_column(String(200), nullable=False)
    signals: Mapped[list] = mapped_column(JSON, nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    suggested_account_code: Mapped[str] = mapped_column(String(20), nullable=False)
    final_account_code: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    reviewer_id: Mapped[int | None] = mapped_column(Integer)
    review_note: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)


class FeedbackReviewIn(BaseModel):
    decision: Literal["accepted", "corrected", "rejected"]
    final_account_code: str | None = Field(default=None, max_length=20)
    note: str = Field(min_length=3, max_length=300)


def record_model_suggestion(db: Session, tenant_id: int, document_id: int,
                            model_name: str, signals: tuple[str, ...], role: str,
                            event: str, account_code: str) -> AccountSuggestionFeedback:
    """同一单据与模型结论只记一次，防止重复查看造成训练计数膨胀。"""
    existing = db.scalar(select(AccountSuggestionFeedback).where(
        AccountSuggestionFeedback.tenant_id == tenant_id,
        AccountSuggestionFeedback.document_id == document_id,
        AccountSuggestionFeedback.model_name == model_name,
        AccountSuggestionFeedback.role == role,
        AccountSuggestionFeedback.event == event,
        AccountSuggestionFeedback.suggested_account_code == account_code)
        .order_by(AccountSuggestionFeedback.id.desc()).limit(1))
    if existing is not None and existing.signals == list(signals):
        return existing
    row = AccountSuggestionFeedback(tenant_id=tenant_id, document_id=document_id,
                                    model_name=model_name, signals=list(signals), role=role,
                                    event=event, suggested_account_code=account_code)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def review_model_suggestion(db: Session, tenant_id: int, feedback_id: int,
                            payload: FeedbackReviewIn, reviewer_id: int | None) -> dict:
    row = tenant_get(db, AccountSuggestionFeedback, feedback_id)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(404, "模型建议记录不存在")
    if row.status != "pending":
        raise HTTPException(409, "该模型建议已审核")
    document = tenant_get(db, IntakeDocument, row.document_id)
    if document is None or document.tenant_id != tenant_id:
        raise HTTPException(409, "原始资料已不存在")
    final_code = (payload.final_account_code or "").strip()
    if payload.decision == "accepted":
        if final_code and final_code != row.suggested_account_code:
            raise HTTPException(422, "采纳时的科目须与模型建议一致")
        final_code = row.suggested_account_code
    elif payload.decision == "corrected":
        if not final_code or final_code == row.suggested_account_code:
            raise HTTPException(422, "修正时须选择不同的本账套科目")
    elif final_code:
        raise HTTPException(422, "拒绝建议时无需填写科目")
    if final_code:
        active = db.scalar(select(models.Account.id).where(
            models.Account.tenant_id == tenant_id, models.Account.code == final_code,
            models.Account.is_active.is_(True)).limit(1))
        if active is None:
            raise HTTPException(422, "请选择本账套启用科目")
    row.status = payload.decision
    row.final_account_code = final_code
    row.reviewer_id = reviewer_id
    row.review_note = payload.note.strip()
    row.reviewed_at = datetime.now()
    db.commit()
    return {"id": row.id, "status": row.status, "final_account_code": row.final_account_code}


def feedback_bundle(db: Session, tenant_id: int) -> dict:
    """供开发者汇总的脱敏包：只含受控标签和聚合计数，不含单据/人员/原文。"""
    rows = db.scalars(select(AccountSuggestionFeedback).where(
        AccountSuggestionFeedback.tenant_id == tenant_id,
        AccountSuggestionFeedback.status != "pending")).all()
    grouped: dict[tuple, dict] = {}
    for row in rows:
        key = (row.model_name, tuple(row.signals), row.role, row.event,
               row.suggested_account_code, row.final_account_code, row.status)
        item = grouped.setdefault(key, {"model": row.model_name, "signals": row.signals,
                                        "role": row.role, "event": row.event,
                                        "suggested_account_code": row.suggested_account_code,
                                        "reviewed_account_code": row.final_account_code,
                                        "decision": row.status, "count": 0})
        item["count"] += 1
    return {"schema_version": 1, "scope": "current_tenant_aggregated",
            "reviewed_count": len(rows), "groups": sorted(grouped.values(),
            key=lambda item: (item["signals"], item["role"], item["event"], item["decision"]))}
