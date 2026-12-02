"""持久收集批次。旧资料可保持 batch_id 为空，并继续通过原入口访问。"""
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import is_saas
from .intake_models import IntakeBatch, IntakeDocument
from .tenant import get_current_tenant, tenant_get


def _tenant_id() -> int:
    tenant_id = get_current_tenant()
    if tenant_id is None and is_saas():
        raise HTTPException(400, "请先选择账套")
    return tenant_id or 1


def create_batch(db: Session, idempotency_key: str | None = None) -> IntakeBatch:
    key = idempotency_key or uuid4().hex
    if not key or len(key) > 100:
        raise HTTPException(400, "批次幂等键无效")
    tenant_id = _tenant_id()
    existing = db.scalar(select(IntakeBatch).where(
        IntakeBatch.tenant_id == tenant_id, IntakeBatch.idempotency_key == key))
    if existing:
        return existing
    batch = IntakeBatch(tenant_id=tenant_id, idempotency_key=key)
    db.add(batch)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(IntakeBatch).where(
            IntakeBatch.tenant_id == tenant_id, IntakeBatch.idempotency_key == key))
        if existing:
            return existing
        raise
    db.refresh(batch)
    return batch


def add_document(db: Session, batch_id: int, document_id: int) -> IntakeDocument:
    batch = tenant_get(db, IntakeBatch, batch_id)
    document = tenant_get(db, IntakeDocument, document_id)
    if batch is None or document is None or batch.tenant_id != _tenant_id() or document.tenant_id != batch.tenant_id:
        raise HTTPException(404, "收集批次或文件不存在")
    if batch.status != "open":
        raise HTTPException(409, "收集批次已结束")
    if document.batch_id not in (None, batch.id):
        raise HTTPException(409, "文件已属于其他收集批次")
    document.batch_id = batch.id
    db.commit()
    db.refresh(document)
    return document


def finish_batch(db: Session, batch_id: int) -> IntakeBatch:
    batch = tenant_get(db, IntakeBatch, batch_id)
    if batch is None or batch.tenant_id != _tenant_id():
        raise HTTPException(404, "收集批次不存在")
    if batch.status == "open":
        batch.status = "finished"
        batch.finished_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.commit()
        db.refresh(batch)
    return batch


def batch_status(db: Session, batch_id: int) -> dict:
    batch = tenant_get(db, IntakeBatch, batch_id)
    if batch is None or batch.tenant_id != _tenant_id():
        raise HTTPException(404, "收集批次不存在")
    documents = db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == _tenant_id(),
        IntakeDocument.batch_id == batch.id).order_by(IntakeDocument.id)).all()
    return {
        "id": batch.id,
        "status": batch.status,
        "created_at": batch.created_at,
        "finished_at": batch.finished_at,
        "document_ids": [document.id for document in documents],
        "total": len(documents),
        "assigned": sum(document.voucher_id is not None or document.expense_claim_id is not None
                        for document in documents),
        "needs_review": sum(document.voucher_id is None and document.expense_claim_id is None
                            for document in documents),
    }


def list_batches(db: Session, limit: int = 50) -> list[dict]:
    batches = db.scalars(select(IntakeBatch).where(
        IntakeBatch.tenant_id == _tenant_id()).order_by(IntakeBatch.id.desc()).limit(limit)).all()
    return [batch_status(db, batch.id) for batch in batches]
