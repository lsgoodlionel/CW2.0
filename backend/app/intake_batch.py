"""持久收集批次。旧资料可保持 batch_id 为空，并继续通过原入口访问。"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import is_saas
from .intake_models import IntakeBatch, IntakeDocument
from .intake_group_models import IntakeBatchGroup
from .intake_grouping import group_documents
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
        db.execute(update(IntakeBatch).where(
            IntakeBatch.id == batch_id,
            IntakeBatch.tenant_id == _tenant_id(),
            IntakeBatch.status == "open",
        ).values(status="finished", grouping_status="queued",
                 finished_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        db.commit()
    return run_grouping_task(db, batch_id)


def run_grouping_task(db: Session, batch_id: int) -> IntakeBatch:
    """按需执行持久任务；运行中可在租约到期后显式重试。"""
    batch = tenant_get(db, IntakeBatch, batch_id)
    if batch is None or batch.tenant_id != _tenant_id():
        raise HTTPException(404, "收集批次不存在")
    if batch.status != "finished":
        raise HTTPException(409, "请先结束收集批次")
    if batch.grouping_status == "completed":
        return batch
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5)
    claimed = db.execute(update(IntakeBatch).where(
        IntakeBatch.id == batch_id,
        IntakeBatch.tenant_id == _tenant_id(),
        or_(IntakeBatch.grouping_status.in_(("queued", "failed")),
            (IntakeBatch.grouping_status == "running") &
            (IntakeBatch.grouping_started_at < cutoff)),
    ).values(grouping_status="running",
             grouping_attempts=IntakeBatch.grouping_attempts + 1,
             grouping_started_at=datetime.now(timezone.utc).replace(tzinfo=None),
             grouping_error=""))
    db.commit()
    if claimed.rowcount == 0:
        raise HTTPException(409, "分组任务正在运行，请稍后再试")
    try:
        document_ids = list(db.scalars(select(IntakeDocument.id).where(
            IntakeDocument.tenant_id == _tenant_id(),
            IntakeDocument.batch_id == batch_id,
            IntakeDocument.voucher_id.is_(None),
            IntakeDocument.expense_claim_id.is_(None),
        ).order_by(IntakeDocument.id)).all())
        groups = group_documents(db, document_ids) if document_ids else []
        db.execute(delete(IntakeBatchGroup).where(
            IntakeBatchGroup.tenant_id == _tenant_id(),
            IntakeBatchGroup.batch_id == batch_id))
        for group in groups:
            member_key = sha256(",".join(map(str, group.document_ids)).encode()).hexdigest()
            db.add(IntakeBatchGroup(
                tenant_id=_tenant_id(), batch_id=batch_id, member_key=member_key,
                document_ids=list(group.document_ids), reasons=list(group.reasons),
                warnings=list(group.warnings),
            ))
        batch = tenant_get(db, IntakeBatch, batch_id)
        batch.grouping_status = "completed"
        batch.grouping_completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.commit()
    except Exception:
        db.rollback()
        batch = tenant_get(db, IntakeBatch, batch_id)
        batch.grouping_status = "failed"
        batch.grouping_error = "分组处理失败，请重试或联系管理员"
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
    groups = db.scalars(select(IntakeBatchGroup).where(
        IntakeBatchGroup.tenant_id == _tenant_id(),
        IntakeBatchGroup.batch_id == batch.id).order_by(IntakeBatchGroup.id)).all()
    assigned_ids = {document.id for document in documents
                    if document.voucher_id is not None or document.expense_claim_id is not None}
    return {
        "id": batch.id,
        "status": batch.status,
        "grouping_status": batch.grouping_status,
        "grouping_attempts": batch.grouping_attempts,
        "grouping_started_at": batch.grouping_started_at,
        "grouping_completed_at": batch.grouping_completed_at,
        "grouping_error": batch.grouping_error,
        "created_at": batch.created_at,
        "finished_at": batch.finished_at,
        "document_ids": [document.id for document in documents],
        "total": len(documents),
        "assigned": sum(document.voucher_id is not None or document.expense_claim_id is not None
                        for document in documents),
        "needs_review": sum(document.voucher_id is None and document.expense_claim_id is None
                            for document in documents),
        "groups": [{
            "id": group.id,
            "document_ids": group.document_ids,
            "reasons": group.reasons,
            "warnings": group.warnings,
            "status": ("assigned" if set(group.document_ids) <= assigned_ids else
                       "partial" if set(group.document_ids) & assigned_ids else group.status),
            "version": group.version,
        } for group in groups],
    }


def list_batches(db: Session, limit: int = 50) -> list[dict]:
    batches = db.scalars(select(IntakeBatch).where(
        IntakeBatch.tenant_id == _tenant_id()).order_by(IntakeBatch.id.desc()).limit(limit)).all()
    return [batch_status(db, batch.id) for batch in batches]
