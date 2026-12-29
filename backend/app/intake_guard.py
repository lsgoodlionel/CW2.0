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
    from .voucher_attachments import receipt_waiver_for_write

    if receipt_waiver_for_write(voucher, payload):
        return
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


WRITE_OFF_MARKER = "_intake_write_off"
WRITE_OFF_NOTE = "智能收集整笔核销"


def write_off_stamp(origin, line):
    """按业务字段保存原凭证快照，备份恢复重排主键后仍可核对。"""
    def stable(entry):
        values = _entry_data([entry])[0]
        values.pop("account_id")
        return {**values, "account_code": entry.account.code}
    data = {
        "voucher_no": origin.voucher_no, "date": origin.voucher_date.isoformat(),
        "note": origin.note, "total": format(origin.total_credit, ".2f"),
        "party": [origin.customer.name, origin.customer.tax_number] if origin.customer else None,
        "entries": [stable(entry) for entry in origin.entries], "original": stable(line),
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _write_off_snapshot(db, voucher, documents, source):
    markers = [d.extracted_fields[WRITE_OFF_MARKER] for d in documents
               if WRITE_OFF_MARKER in (d.extracted_fields or {})]
    link = models.VoucherLink
    links = db.scalars(select(link).where(link.tenant_id == voucher.tenant_id,
        link.source_id == voucher.id, link.relation_type == "write_off",
        link.note == WRITE_OFF_NOTE).with_for_update().execution_options(populate_existing=True)).all()
    # 既有人工核销不依赖本机制。自动核销必须同时保有系统关联与原件上的来源快照。
    if not links and not markers:
        return None
    if len(links) != 1 or not markers or any(m != markers[0] for m in markers):
        raise HTTPException(409, "自动核销关联或来源快照已变化，请核对原凭证")
    relation = links[0]
    origin = db.scalar(select(models.Voucher).where(
        models.Voucher.tenant_id == voucher.tenant_id, models.Voucher.id == relation.target_id
    ).with_for_update().execution_options(populate_existing=True))
    if (not origin or origin.status != "posted" or origin.voucher_date > source.voucher_date
            or origin.total_credit != origin.total_debit
            or sum(e.debit for e in source.entries) != origin.total_credit
            or sum(e.credit for e in source.entries) != origin.total_credit):
        raise HTTPException(409, "原计提或挂账已变更，请核对过账状态、日期和整笔金额")
    if db.scalar(select(link.id).where(link.tenant_id == voucher.tenant_id,
            link.id != relation.id, link.relation_type.in_(("write_off", "reversal")),
            (link.source_id == origin.id) | (link.target_id == origin.id)).limit(1)):
        raise HTTPException(409, "原凭证另有核销或冲销，请核对重复结算")
    matched = [e for e in origin.entries if e.tenant_id == voucher.tenant_id
               and e.debit + e.credit == origin.total_credit and write_off_stamp(origin, e) == markers[0]]
    if len(matched) != 1 or not any(
            e.account_id == matched[0].account_id and e.sub_account == matched[0].sub_account
            and e.debit == matched[0].credit and e.credit == matched[0].debit for e in source.entries):
        raise HTTPException(409, "原凭证内容或核销科目、方向、明细不符，请重新核对")
    return (relation.id, origin.id, markers[0])


def _fingerprint(db: Session, voucher: models.Voucher, documents: list[IntakeDocument],
                 payload: schemas.VoucherCreate | None = None) -> str:
    from .intake_perspective import assert_identity, VERSION
    assert_identity(db, documents)
    from .intake_authorization import check_voucher_authority
    check_voucher_authority(db, voucher, documents, payload)
    from .intake_split import check_split_voucher
    check_split_voucher(db, voucher, documents, payload)
    source = payload or voucher
    data = {
        "identity_rule_version": VERSION,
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
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == voucher.tenant_id).order_by(models.CompanyInfo.id).limit(1))
    if any((d.extracted_fields or {}).get("contract_operation") for d in documents):
        from .contract_accounting import VERSION as CONTRACT_VERSION
        data["contract_rule_version"] = CONTRACT_VERSION
    data["company_identity"] = (company.name, company.tax_number, company.accounting_standard,
                                company.industry, company.taxpayer_kind) if company else None
    from .financial_automation import review_policy_stamp
    data['financial_policy'] = review_policy_stamp(db, voucher.tenant_id)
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
    from .voucher_attachments import receipt_waiver_for_write
    if receipt_waiver_for_write(voucher, payload):
        data["bank_receipt_waived"] = True
    from .settlement_operations import guard as settlement_guard
    settlement_state = settlement_guard(db, voucher, documents, payload)
    if settlement_state:
        data["settlements"] = settlement_state
    write_off = _write_off_snapshot(db, voucher, documents, source)
    if write_off:
        data["write_off"] = write_off
    from .intake_reversal import verify_reversal
    token = verify_reversal(db, voucher, documents, payload)
    if token:
        data["reversal"] = token
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def pending_order_review(db, voucher):
    from .intake_paid_order import review_note
    return review_note(_documents(db, voucher))


def _verify_order_settlement(db, voucher, documents, payload=None):
    from .intake_paid_order import PENDING_LINE, review_note
    from .financial_rules import PresetChart

    if not review_note(documents):
        return
    lines = payload.entries if payload is not None else voucher.entries
    settlement, _ = PresetChart(db).parent("2241")
    if any(line.credit > 0 and (line.summary == PENDING_LINE
            or (settlement and line.account_id == settlement.id and not line.sub_account))
            for line in lines):
        raise HTTPException(409, "请先核对实际付款人、用途和结算归属，修改电商订单待核对分录，再复核入账")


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
    _verify_order_settlement(db, voucher, documents)
    _verify_bank_receipt(db, voucher)
    review.fingerprint = _fingerprint(db, voucher, documents)
    review.reviewer_id = reviewer_id
    review.reviewed_at = datetime.now()
    db.commit()
    return review


def ensure_postable(db: Session, voucher: models.Voucher,
                    payload: schemas.VoucherCreate | None = None) -> None:
    """仅拦截有智能收集来源的凭证；旧 CW 凭证保持原过账规则。"""
    from .transaction_service import ensure_postable as transaction_guard
    transaction_guard(db,voucher,payload)
    from .voucher_corrections import guard as correction_guard
    correction_guard(db,voucher)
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
    _verify_order_settlement(db, voucher, documents, payload)
    _verify_bank_receipt(db, voucher, payload)
    if review.fingerprint != _fingerprint(db, voucher, documents, payload):
        raise HTTPException(409, "凭证或原件在复核后发生变化，请重新核对")
