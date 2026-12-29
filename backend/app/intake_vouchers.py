"""将人工确认的收集原件绑定到 CW 凭证，或创建待审核草稿。"""
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from . import attach_svc, models, schemas
from .intake_service import attachment_kind
from .intake_models import IntakeDocument
from .intake_guard import IntakePostingReview
from .tenant import get_current_tenant, tenant_get
from .voucher_attachments import dump_required_attachment_kinds
from .routers.vouchers import _build_entries, _next_voucher_no, _validate_accounts, _validate_customer


def _load_documents(db: Session, document_ids: list[int], *, lock: bool = True) -> list[IntakeDocument]:
    ids = list(dict.fromkeys(document_ids))
    if not ids or len(ids) != len(document_ids):
        raise HTTPException(400, "请选择不重复的收集文件")
    tenant_id = get_current_tenant() or 1
    query = select(IntakeDocument).where(
        IntakeDocument.tenant_id == tenant_id, IntakeDocument.id.in_(ids)
    ).order_by(IntakeDocument.id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    documents = db.scalars(query).all()
    if len(documents) != len(ids):
        raise HTTPException(404, "收集文件不存在")
    return documents


def _attach(db: Session, documents: list[IntakeDocument], voucher: models.Voucher) -> None:
    for document in documents:
        if document.voucher_id == voucher.id:
            continue
        if document.expense_claim_id is not None:
            raise HTTPException(409, "收集文件已归属报销单")
        if document.voucher_id is not None:
            raise HTTPException(409, "收集文件已归属其他凭证")
        if not Path(document.stored_path).is_file():
            raise HTTPException(409, "收集原件缺失，请先恢复原件")
        kind = attachment_kind(document.document_type)
        attachment = attach_svc.make_attachment(
            kind=kind, original_name=document.original_name,
            stored_path=Path(document.stored_path), mime_type=document.mime_type,
            size_bytes=document.size_bytes, voucher_id=voucher.id,
        )
        attachment.tenant_id = document.tenant_id
        claimed = db.execute(update(IntakeDocument).where(
            IntakeDocument.tenant_id == voucher.tenant_id,
            IntakeDocument.id == document.id,
            IntakeDocument.voucher_id.is_(None),
            IntakeDocument.expense_claim_id.is_(None),
            IntakeDocument.status != "assigned",
        ).values(voucher_id=voucher.id, status="assigned"))
        if claimed.rowcount != 1:
            raise HTTPException(409, "原件归属已变化，请刷新后核对")
        db.add(attachment)


def attach_to_voucher(db: Session, document_ids: list[int], voucher_id: int,
                      *, draft_only: bool = False) -> models.Voucher:
    """人工确认补件，始终保留凭证的状态和分录。"""
    documents = _load_documents(db, document_ids)
    voucher = db.scalar(select(models.Voucher).where(
        models.Voucher.id == voucher_id, models.Voucher.tenant_id == documents[0].tenant_id,
    ).with_for_update().execution_options(populate_existing=True))
    if voucher is None:
        raise HTTPException(404, "目标凭证不存在")
    new_documents = [doc for doc in documents if doc.voucher_id != voucher.id]
    if draft_only:
        if voucher.status != "draft" or voucher.workflow_instance_id is not None:
            raise HTTPException(409, "目标凭证已提交审批或已入账，请按原凭证流程补件")
        if any(doc.status == "assigned" for doc in new_documents):
            raise HTTPException(409, "部分原件已有归属，请从原业务核对")
        from .intake_reconcile import verify_sources
        verify_sources(documents)
    _attach(db, documents, voucher)
    if draft_only and new_documents:
        review = db.scalar(select(IntakePostingReview).where(
            IntakePostingReview.tenant_id == voucher.tenant_id, IntakePostingReview.voucher_id == voucher.id,
        ))
        if review is None:
            db.add(IntakePostingReview(tenant_id=voucher.tenant_id, voucher_id=voucher.id, fingerprint=""))
        else:
            review.fingerprint = ""
            review.reviewed_at = None
            review.reviewer_id = None
    db.commit()
    db.refresh(voucher)
    return voucher


def same_voucher_documents(db: Session, voucher_id: int, documents: list[IntakeDocument]) -> bool:
    linked_ids = set(db.scalars(select(IntakeDocument.id).where(
        IntakeDocument.tenant_id == documents[0].tenant_id,
        IntakeDocument.voucher_id == voucher_id,
    )))
    return linked_ids == {document.id for document in documents}


def create_draft(db: Session, document_ids: list[int],
                 payload: schemas.VoucherCreate, *, reversal_of: int | None = None) -> models.Voucher:
    """显式分录经财务确认后制成草稿；重试返回原草稿。"""
    if payload.status != "draft":
        raise HTTPException(400, "智能制证仅允许生成草稿")
    documents = _load_documents(db, document_ids)
    if any(document.expense_claim_id is not None for document in documents):
        raise HTTPException(409, "收集文件已归属报销单，请刷新后核对")
    linked = {document.voucher_id for document in documents if document.voucher_id is not None}
    if linked:
        if len(linked) == 1 and all(document.voucher_id in linked for document in documents):
            voucher = tenant_get(db, models.Voucher, next(iter(linked)))
            expected_lines = [
                (entry.account_id, entry.sub_account, entry.debit, entry.credit, entry.summary)
                for entry in payload.entries
            ]
            actual_lines = [
                (entry.account_id, entry.sub_account, entry.debit, entry.credit, entry.summary)
                for entry in voucher.entries
            ] if voucher is not None else []
            if (voucher is not None and voucher.status == "draft"
                    and voucher.voucher_date == payload.voucher_date
                    and voucher.note == payload.note
                    and voucher.customer_id == payload.customer_id
                    and (not payload.voucher_no or voucher.voucher_no == payload.voucher_no)
                    and (voucher.required_attachment_kinds or "") == dump_required_attachment_kinds(payload.required_attachment_kinds, waived=payload.bank_receipt_waived)
                    and actual_lines == expected_lines
                    and same_voucher_documents(db, voucher.id, documents)):
                return voucher
        raise HTTPException(409, "收集文件已有归属，请刷新后核对")

    if any(document.status == "assigned" or not Path(document.stored_path).is_file() for document in documents):
        raise HTTPException(409, "原件缺失或归属已变化，请重新核对")
    # 从预填编辑器直接提交时，也校验这组原件的待初审记录。
    from .intake_pre_vouchers import SNAPSHOT
    pending_groups = [set(record["document_ids"]) for document in documents
                      for record in (document.extracted_fields or {}).get(SNAPSHOT, {}).values()
                      if record.get("status") == "pending"]
    if any(group <= set(document_ids) for group in pending_groups):
        from .intake_reconcile import reconcile
        plans = reconcile(db, documents[0].tenant_id, document_ids, False)
        if any(row.get("pre_voucher") and set(row["document_ids"]) in pending_groups for row in plans):
            raise HTTPException(409, "请先在预凭证待初审中核对并确认原件关联")
    from .intake_perspective import assert_identity
    assert_identity(db, documents)
    _validate_accounts(db, payload)
    _validate_customer(db, payload.customer_id)
    account_ids = {entry.account_id for entry in payload.entries}
    active_ids = set(db.scalars(select(models.Account.id).where(
        models.Account.id.in_(account_ids),
        models.Account.tenant_id == (get_current_tenant() or 1),
        models.Account.is_active.is_(True))).all())
    if account_ids != active_ids:
        raise HTTPException(400, "分录含已停用科目")

    total_debit = sum((entry.debit for entry in payload.entries), Decimal("0"))
    voucher = models.Voucher(
        tenant_id=get_current_tenant() or 1,
        voucher_no=payload.voucher_no or _next_voucher_no(db, payload.voucher_date),
        voucher_date=payload.voucher_date, note=payload.note,
        customer_id=payload.customer_id, status="draft",
        required_attachment_kinds=dump_required_attachment_kinds(payload.required_attachment_kinds, waived=payload.bank_receipt_waived),
        total_debit=total_debit, total_credit=total_debit,
    )
    _build_entries(db, voucher, payload)
    db.add(voucher)
    db.flush()
    if reversal_of is not None:
        db.add(models.VoucherLink(tenant_id=voucher.tenant_id, source_id=voucher.id,
                                  target_id=reversal_of, relation_type="reversal", note="智能收集全额红冲"))
    db.add(IntakePostingReview(tenant_id=get_current_tenant() or 1,
                               voucher_id=voucher.id, fingerprint=""))
    _attach(db, documents, voucher)
    db.commit()
    db.refresh(voucher)
    return voucher
