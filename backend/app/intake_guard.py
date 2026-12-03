"""智能收集凭证的人工复核快照及过账校验。"""
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .database import Base
from . import models, schemas
from .intake_models import IntakeDocument
from .tenant import TenantMixin, tenant_get


class IntakePostingReview(Base, TenantMixin):
    __tablename__ = "intake_posting_reviews"
    __table_args__ = (UniqueConstraint("tenant_id", "voucher_id", name="uq_intake_review_voucher"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    voucher_id: Mapped[int] = mapped_column(ForeignKey("vouchers.id", ondelete="CASCADE"), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    reviewer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


def _documents(db: Session, voucher: models.Voucher) -> list[IntakeDocument]:
    return db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == voucher.tenant_id,
        IntakeDocument.voucher_id == voucher.id,
    ).order_by(IntakeDocument.id)).all()


def _invoice_key(document: IntakeDocument) -> tuple[str, str, str] | None:
    fields = document.extracted_fields or {}

    def value(name: str) -> str:
        item = fields.get(name)
        if isinstance(item, dict):
            item = item.get("value")
        return str(item or "").strip().upper()

    key = (value("invoice_no"), value("seller_tax_id"), value("buyer_tax_id"))
    return key if document.document_type == "invoice" and all(key) else None


def _verify_documents(db: Session, documents: list[IntakeDocument]) -> None:
    if not documents:
        raise HTTPException(409, "智能收集原件关联已变化，请重新核对")
    keys = [_invoice_key(document) for document in documents]
    known = [key for key in keys if key is not None]
    if len(known) != len(set(known)):
        raise HTTPException(409, "收集原件中有重复发票，请核对")
    for document in documents:
        path = Path(document.stored_path)
        if not path.is_file():
            raise HTTPException(409, "智能收集原件缺失，请先恢复后复核")
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != document.sha256:
            raise HTTPException(409, "智能收集原件内容与登记记录不符")
    voucher_id = documents[0].voucher_id
    if voucher_id is not None:
        linked = db.scalars(select(models.Attachment).where(
            models.Attachment.tenant_id == documents[0].tenant_id,
            models.Attachment.voucher_id == voucher_id)).all()
        attachment_hashes: set[str] = set()
        for attachment in linked:
            path = Path(attachment.stored_path)
            if path.is_file():
                digest = hashlib.sha256()
                with path.open("rb") as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(chunk)
                attachment_hashes.add(digest.hexdigest())
        if any(document.sha256 not in attachment_hashes for document in documents):
            raise HTTPException(409, "智能收集原件尚未作为本凭证附件归档，请核对报销归属")
    if not known:
        return
    tenant_id = documents[0].tenant_id
    other_documents = db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == tenant_id,
        IntakeDocument.voucher_id.is_not(None),
        IntakeDocument.voucher_id != documents[0].voucher_id,
    )).all()
    if set(known) & {key for other in other_documents if (key := _invoice_key(other))}:
        raise HTTPException(409, "发票号码及购销方与其他凭证重复，请先核对")


def _entry_data(entries) -> list[dict]:
    return [{
        "summary": entry.summary,
        "account_id": entry.account_id,
        "sub_account": entry.sub_account,
        "debit": str(Decimal(entry.debit).quantize(Decimal("0.01"))),
        "credit": str(Decimal(entry.credit).quantize(Decimal("0.01"))),
    } for entry in entries]


def _verify_bank_receipt(db: Session, voucher: models.Voucher,
                         payload: schemas.VoucherCreate | None = None) -> None:
    entries = payload.entries if payload is not None else voucher.entries
    account_ids = {entry.account_id for entry in entries
                   if entry.debit != 0 or entry.credit != 0}
    bank_ids = set(db.scalars(select(models.Account.id).where(
        models.Account.tenant_id == voucher.tenant_id,
        models.Account.id.in_(account_ids),
        models.Account.code == "1002")).all())
    if not bank_ids:
        return
    receipts = db.scalars(select(models.Attachment).where(
        models.Attachment.tenant_id == voucher.tenant_id,
        models.Attachment.voucher_id == voucher.id,
        models.Attachment.kind == "receipt")).all()
    if not any(Path(attachment.stored_path).is_file() for attachment in receipts):
        raise HTTPException(409, "银行分录须核对本凭证的付款回单后才能复核或过账")


def _fingerprint(db: Session, voucher: models.Voucher, documents: list[IntakeDocument],
                 payload: schemas.VoucherCreate | None = None) -> str:
    source = payload or voucher
    data = {
        "voucher_no": source.voucher_no or voucher.voucher_no,
        "voucher_date": source.voucher_date.isoformat(),
        "note": source.note,
        "customer_id": source.customer_id,
        "required_attachment_kinds": (
            source.required_attachment_kinds if payload else voucher.required_attachment_kinds
        ),
        "entries": _entry_data(source.entries),
        "documents": [(document.id, document.sha256, document.status,
                       document.document_type, document.extracted_fields)
                      for document in documents],
        "attachments": [],
    }
    attachments = db.scalars(select(models.Attachment).where(
        models.Attachment.tenant_id == voucher.tenant_id,
        models.Attachment.voucher_id == voucher.id).order_by(models.Attachment.id)).all()
    for attachment in attachments:
        path = Path(attachment.stored_path)
        if not path.is_file():
            raise HTTPException(409, "凭证附件缺失，请恢复后重新复核")
        digest = hashlib.sha256()
        with path.open("rb") as source_file:
            for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                digest.update(chunk)
        data["attachments"].append((attachment.id, attachment.kind, digest.hexdigest()))
    if payload:
        data["required_attachment_kinds"] = sorted(payload.required_attachment_kinds)
    else:
        from .voucher_attachments import parse_required_attachment_kinds
        data["required_attachment_kinds"] = sorted(parse_required_attachment_kinds(
            voucher.required_attachment_kinds))
    from .intake_reversal import verify_reversal
    token = verify_reversal(db, voucher, documents, payload)
    if token:
        data["reversal"] = token
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def review_voucher(db: Session, voucher_id: int, reviewer_id: int | None) -> IntakePostingReview:
    """财务人员在核对原件和分录后明确确认当前草稿版本。"""
    voucher = tenant_get(db, models.Voucher, voucher_id)
    if voucher is None:
        raise HTTPException(404, "凭证不存在")
    if voucher.status != "draft" or voucher.workflow_instance_id:
        raise HTTPException(409, "仅未提交审批的草稿可重新复核")
    documents = _documents(db, voucher)
    if not documents:
        raise HTTPException(400, "该凭证没有智能收集原件")
    review = db.scalar(select(IntakePostingReview).where(
        IntakePostingReview.tenant_id == voucher.tenant_id,
        IntakePostingReview.voucher_id == voucher_id,
    ))
    if review is None:
        raise HTTPException(400, "该凭证不是智能制证草稿")
    _verify_documents(db, documents)
    _verify_bank_receipt(db, voucher)
    review.fingerprint = _fingerprint(db, voucher, documents)
    review.reviewer_id = reviewer_id
    review.reviewed_at = datetime.now()
    db.commit()
    return review


def ensure_postable(db: Session, voucher: models.Voucher,
                    payload: schemas.VoucherCreate | None = None) -> None:
    """仅拦截有智能收集来源的凭证；旧 CW 凭证保持原过账规则。"""
    review = db.scalar(select(IntakePostingReview).where(
        IntakePostingReview.tenant_id == voucher.tenant_id,
        IntakePostingReview.voucher_id == voucher.id,
    ))
    if review is None:
        return
    documents = _documents(db, voucher)
    if not review.fingerprint:
        raise HTTPException(409, "智能收集凭证须先核对原件与分录")
    _verify_documents(db, documents)
    _verify_bank_receipt(db, voucher, payload)
    if review.fingerprint != _fingerprint(db, voucher, documents, payload):
        raise HTTPException(409, "凭证或原件在复核后发生变化，请重新核对")
