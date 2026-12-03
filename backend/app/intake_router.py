"""需接入 CW main.py 的受权智能收集路由。"""
from pathlib import Path
from datetime import date
from typing import Literal, get_args

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import auth_svc
from .auth_mw import current_user
from .config import is_saas, settings
from .database import get_db
from .intake_models import IntakeBatch, IntakeDocument
from .intake_service import ingest
from .intake_grouping import is_red, group_documents
from .intake_matching import find_target_candidates
from .intake_vouchers import _load_documents, attach_to_voucher, create_draft
from .intake_draft_proposal import draft_proposal
from .intake_scenes import scene_options
from .intake_prepaid import ServiceSchedule, schedule
from .intake_claims import attach_to_claim
from .intake_batch import create_batch, add_document, finish_batch, run_grouping_task, batch_status, list_batches
from .intake_llm import suggest_account
from .intake_feedback import FeedbackReviewIn, review_model_suggestion
from .intake_guard import review_voucher
from .intake_guard import IntakePostingReview
from . import models
from .schemas import VoucherCreate
from .tenant import get_current_tenant, tenant_get

router = APIRouter(prefix="/api/intake", tags=["intake"])


class DocumentSelection(BaseModel):
    document_ids: list[int] = Field(min_length=1, max_length=100)


class AttachSelection(DocumentSelection):
    voucher_id: int


class AttachClaimSelection(DocumentSelection):
    expense_claim_id: int


class DraftSelection(DocumentSelection):
    voucher: VoucherCreate


class ProposalSelection(DocumentSelection):
    tax_choices: dict[int, Literal["gross", "deduct"]] = Field(default_factory=dict, max_length=100)
    confirmed_date: date | None = None
    gross_expense_confirmed: bool = Field(default=False, strict=True)
    business_context: str = Field(default="未说明", max_length=40)


class BatchCreate(BaseModel):
    idempotency_key: str | None = None


class AccountContext(BaseModel):
    business_context: Literal[
        "未说明", "已经付款", "尚未付款", "费用报销", "采购全额预付未交付", "办公用品本期已领用未付款不抵扣", "单税种已计提并缴清", "管理差旅报销", "公务用车报销", "业务招待报销", "服务已经完成",
        "预收服务已经完成", "仅开票尚未履约", "银行手续费", "银行利息",
        "银行利息已入账", "材料已验收且已付款", "材料已验收尚未付款",
        "商品已验收且已付款", "商品已验收尚未付款", "退款或红冲",
        "银行回单业务已核实",
    ] = "未说明"


def _guard(user, action: str) -> None:
    if user is None or getattr(user, "is_super_admin", False):
        return
    if not auth_svc.user_has(user, "voucher", action):
        raise HTTPException(status_code=403, detail="无权操作智能收集资料")


def _tenant_id() -> int:
    tenant_id = get_current_tenant()
    if tenant_id is None and is_saas():
        raise HTTPException(status_code=400, detail="请先选择账套")
    return tenant_id or 1


def _document(db: Session, document_id: int) -> IntakeDocument:
    document = tenant_get(db, IntakeDocument, document_id)
    if document is None or document.tenant_id != _tenant_id():
        raise HTTPException(status_code=404, detail="收集资料不存在")
    return document


def _out(document: IntakeDocument, duplicate: bool = False) -> dict:
    return {
        "id": document.id, "status": document.status,
        "is_red": is_red(document), "document_type": document.document_type, "original_name": document.original_name,
        "extracted_fields": document.extracted_fields, "warnings": document.warnings,
        "duplicate": duplicate, "voucher_id": document.voucher_id,
        "expense_claim_id": document.expense_claim_id,
        "batch_id": document.batch_id,
    }


@router.post("/documents", status_code=201)
async def upload_document(file: UploadFile = File(...), batch_id: int | None = None,
                          db: Session = Depends(get_db),
                          user=Depends(current_user)):
    _guard(user, "create")
    if batch_id is not None:
        batch = tenant_get(db, IntakeBatch, batch_id)
        if batch is None or batch.tenant_id != _tenant_id():
            raise HTTPException(status_code=404, detail="收集批次不存在")
        if batch.status != "open":
            raise HTTPException(status_code=409, detail="收集批次已结束")
    content = await file.read(settings.max_upload_bytes + 1)
    if len(content) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="文件超过大小上限")
    if not content:
        raise HTTPException(status_code=400, detail="空文件")
    try:
        document, duplicate = ingest(db, content, file.filename or "document")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if batch_id is not None and not duplicate:
        add_document(db, batch_id, document.id)
    return _out(document, duplicate)


@router.post("/batches", status_code=201)
def new_batch(payload: BatchCreate, db: Session = Depends(get_db),
              user=Depends(current_user)):
    _guard(user, "create")
    batch = create_batch(db, payload.idempotency_key)
    return batch_status(db, batch.id)


@router.get("/batches")
def get_batches(db: Session = Depends(get_db), user=Depends(current_user)):
    _guard(user, "view")
    return list_batches(db)


@router.get("/batches/{batch_id}")
def get_batch(batch_id: int, db: Session = Depends(get_db),
              user=Depends(current_user)):
    _guard(user, "view")
    return batch_status(db, batch_id)


@router.get("/batches/{batch_id}/groups")
def get_batch_groups(batch_id: int, db: Session = Depends(get_db),
                     user=Depends(current_user)):
    _guard(user, "view")
    return batch_status(db, batch_id)["groups"]


@router.post("/batches/{batch_id}/finish")
def close_batch(batch_id: int, db: Session = Depends(get_db),
                user=Depends(current_user)):
    _guard(user, "create")
    finish_batch(db, batch_id)
    return batch_status(db, batch_id)


@router.post("/batches/{batch_id}/retry-grouping")
def retry_batch_grouping(batch_id: int, db: Session = Depends(get_db),
                         user=Depends(current_user)):
    _guard(user, "create")
    run_grouping_task(db, batch_id)
    return batch_status(db, batch_id)


@router.get("/documents/{document_id}")
def get_document(document_id: int, db: Session = Depends(get_db),
                 user=Depends(current_user)):
    _guard(user, "view")
    document = _document(db, document_id)
    return _out(document)


@router.post("/documents/{document_id}/recognize")
def recognize_again(document_id: int, db: Session = Depends(get_db),
                    user=Depends(current_user)):
    """补识别未归属原件；保留旧证据，差异转冲突，封批快照不可修改。"""
    import hashlib
    from copy import deepcopy
    from .intake_service import detect_file_type, recognize, validation_warnings

    _guard(user, "edit")
    doc = _document(db, document_id)
    if doc.batch_id:
        batch = db.scalar(select(IntakeBatch).where(
            IntakeBatch.id == doc.batch_id, IntakeBatch.tenant_id == _tenant_id()).with_for_update())
        if not batch or batch.status != "open":
            raise HTTPException(409, "批次已结束，不能修改识别快照")
    db.refresh(doc, with_for_update=True)
    if doc.voucher_id or doc.expense_claim_id or doc.status == "assigned":
        raise HTTPException(409, "原件已经归属，不能修改识别快照")
    path = Path(doc.stored_path)
    if not path.is_file() or path.stat().st_size > settings.max_upload_bytes:
        raise HTTPException(409, "原件缺失或超出大小限制")
    raw = path.read_bytes()
    kind = detect_file_type(raw)
    if not kind or hashlib.sha256(raw).hexdigest() != doc.sha256:
        raise HTTPException(409, "原件校验失败")
    incoming, doc_type, warnings = recognize(path, kind)
    if not incoming:
        raise HTTPException(422, "未识别到新字段，保留原结果")
    fields = deepcopy(doc.extracted_fields)
    for key, item in incoming.items():
        if key not in fields:
            fields[key] = item
            continue
        old = fields[key]
        for candidate in [item, *item.get("conflicts", [])]:
            if all(candidate["value"] != x["value"] for x in [old, *old.get("conflicts", [])]):
                old.setdefault("conflicts", []).append({k: v for k, v in candidate.items() if k != "conflicts"})
    if doc_type != "unknown":
        doc.document_type = doc_type
    doc.extracted_fields = fields
    doc.warnings = list(dict.fromkeys([*warnings, *validation_warnings(fields)]))
    doc.status = "needs_review"
    db.commit()
    return _out(doc)


@router.get("/documents/{document_id}/preview")
def preview_document(document_id: int, db: Session = Depends(get_db),
                     user=Depends(current_user)):
    _guard(user, "view")
    document = _document(db, document_id)
    path = Path(document.stored_path)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="原件不存在")
    return FileResponse(path, media_type=document.mime_type,
                        content_disposition_type="inline")


@router.get("/documents")
def list_documents(db: Session = Depends(get_db), user=Depends(current_user)):
    _guard(user, "view")
    documents = db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == _tenant_id()).order_by(
        IntakeDocument.created_at.desc(), IntakeDocument.id.desc()).limit(100)).all()
    return [_out(document) for document in documents]


@router.post("/groups/preview")
def preview_groups(payload: DocumentSelection, db: Session = Depends(get_db),
                   user=Depends(current_user)):
    _guard(user, "view")
    try:
        groups = group_documents(db, payload.document_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return [{
        "document_ids": group.document_ids,
        "reasons": group.reasons,
        "warnings": group.warnings,
        "candidates": [candidate.__dict__ for candidate in find_target_candidates(db, group)],
    } for group in groups]


@router.post("/groups/attach")
def confirm_attachment(payload: AttachSelection, db: Session = Depends(get_db),
                       user=Depends(current_user)):
    _guard(user, "edit")
    voucher = attach_to_voucher(db, payload.document_ids, payload.voucher_id)
    return {"voucher_id": voucher.id, "status": voucher.status}


@router.post("/groups/attach-claim")
def confirm_claim_attachment(payload: AttachClaimSelection, db: Session = Depends(get_db),
                             user=Depends(current_user)):
    _guard(user, "edit")
    _tenant_id()
    if user is not None and not getattr(user, "is_super_admin", False):
        if not auth_svc.user_has(user, "expense", "edit"):
            raise HTTPException(403, "无权修改费用报销单")
    claim = attach_to_claim(db, payload.document_ids, payload.expense_claim_id)
    return {"expense_claim_id": claim.id, "status": claim.status,
            "voucher_id": claim.voucher_id}


@router.post("/groups/draft", status_code=201)
def confirm_draft(payload: DraftSelection, db: Session = Depends(get_db),
                  user=Depends(current_user)):
    _guard(user, "create")
    voucher = create_draft(db, payload.document_ids, payload.voucher)
    return {"voucher_id": voucher.id, "status": voucher.status}


@router.post("/prepaid-schedule")
def preview_prepaid(payload: ServiceSchedule, db: Session = Depends(get_db),
                    user=Depends(current_user)):
    _guard(user, "view")
    return schedule(db, _tenant_id(), payload)


@router.post("/groups/draft-proposal")
def preview_draft_proposal(payload: ProposalSelection, db: Session = Depends(get_db),
                           user=Depends(current_user)):
    _guard(user, "view")
    if payload.business_context not in get_args(AccountContext.model_fields["business_context"].annotation):
        raise HTTPException(422, "业务场景不受支持")
    result = draft_proposal(db, payload.document_ids, payload.business_context, payload.gross_expense_confirmed,
                            payload.tax_choices, payload.confirmed_date)
    result["scene_options"] = scene_options(db, _load_documents(db, payload.document_ids))
    return result


@router.post("/groups/auto-draft", status_code=201)
def create_auto_draft(payload: ProposalSelection, db: Session = Depends(get_db),
                      user=Depends(current_user)):
    """证据完整时自动保存待复核草稿；过账仍走独立人工复核守卫。"""
    _guard(user, "create")
    if payload.business_context not in get_args(AccountContext.model_fields["business_context"].annotation):
        raise HTTPException(422, "业务场景不受支持")
    documents = _load_documents(db, payload.document_ids)
    linked = {document.voucher_id for document in documents}
    if len(linked) == 1 and None not in linked:
        existing = tenant_get(db, models.Voucher, next(iter(linked)))
        if existing is not None and existing.status == "draft":
            return {"voucher_id": existing.id, "status": "draft", "warnings": ["已存在同一原件草稿"]}
    if any(document.voucher_id or document.expense_claim_id for document in documents):
        raise HTTPException(409, "部分原件已归属其他凭证或报销单")
    proposal = draft_proposal(db, payload.document_ids, payload.business_context, payload.gross_expense_confirmed,
                          payload.tax_choices, payload.confirmed_date)
    if not proposal["ready_to_save"]:
        raise HTTPException(409, {"message": "自动制证条件不足，请在草稿页补齐",
                                  "missing": proposal["missing"]})
    voucher = VoucherCreate(voucher_date=proposal["voucher_date"], note=proposal["note"],
                            customer_id=proposal["customer_id"], status="draft",
                            entries=proposal["entries"])
    saved = create_draft(db, payload.document_ids, voucher)
    return {"voucher_id": saved.id, "status": saved.status,
            "warnings": proposal["warnings"]}


@router.post("/documents/{document_id}/account-suggestion")
def account_suggestion(document_id: int, payload: AccountContext | None = None,
                       db: Session = Depends(get_db),
                       user=Depends(current_user)):
    _guard(user, "view")
    suggestion = suggest_account(db, document_id,
                                 payload.business_context if payload else "未说明")
    return suggestion.__dict__ if suggestion else {"status": "needs_review"}


@router.post("/account-suggestions/{feedback_id}/review")
def review_account_suggestion(feedback_id: int, payload: FeedbackReviewIn,
                              db: Session = Depends(get_db), user=Depends(current_user)):
    _guard(user, "edit")
    return review_model_suggestion(db, _tenant_id(), feedback_id, payload,
                                   getattr(user, "id", None))


@router.post("/vouchers/{voucher_id}/review")
def confirm_voucher_review(voucher_id: int, db: Session = Depends(get_db),
                           user=Depends(current_user)):
    _guard(user, "edit")
    review = review_voucher(db, voucher_id, getattr(user, "id", None))
    return {"voucher_id": review.voucher_id, "reviewed_at": review.reviewed_at}


@router.get("/vouchers/{voucher_id}/review-state")
def voucher_review_state(voucher_id: int, db: Session = Depends(get_db),
                         user=Depends(current_user)):
    _guard(user, "view")
    voucher = tenant_get(db, models.Voucher, voucher_id)
    if voucher is None or voucher.tenant_id != _tenant_id():
        raise HTTPException(status_code=404, detail="凭证不存在")
    marker = db.scalar(select(IntakePostingReview).where(
        IntakePostingReview.tenant_id == voucher.tenant_id,
        IntakePostingReview.voucher_id == voucher_id))
    return {"is_intake_voucher": marker is not None,
            "reviewed_at": marker.reviewed_at if marker else None}


class ReversalConfirmation(BaseModel):
    preview_token: str = Field(min_length=64, max_length=64)
    confirmed_full_reversal: Literal[True]


@router.get("/documents/{document_id}/reversal")
def preview_reversal(document_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    from .intake_reversal import reversal_plan
    _guard(user, "view")
    origin, draft, token = reversal_plan(db, _document(db, document_id))
    return {"origin_id": origin.id, "origin_no": origin.voucher_no, "preview_token": token,
            "origin_date": origin.voucher_date, "date": draft.voucher_date,
            "entries": [dict(line.model_dump(mode="json"), account=old.account.code+" "+old.account.name)
                        for line, old in zip(draft.entries, origin.entries)]}


@router.post("/documents/{document_id}/reversal", status_code=201)
def confirm_reversal(document_id: int, confirmation: ReversalConfirmation,
                     db: Session = Depends(get_db), user=Depends(current_user)):
    from .intake_reversal import reversal_plan
    _guard(user, "view")
    _guard(user, "create")
    _tenant_id()
    red = _load_documents(db, [document_id])[0]
    origin, payload, token = reversal_plan(db, red)
    if token != confirmation.preview_token:
        raise HTTPException(409, "凭证或原件已变化，请重新预览")
    draft = create_draft(db, [document_id], payload, reversal_of=origin.id)
    return {"voucher_id": draft.id, "status": draft.status}

class ReconcileApply(DocumentSelection):
    token: str = Field(pattern=r"^[0-9a-f]{64}$")
    claim_id: int | None = None


def _can_match_claim(user):
    return user is None or user.is_super_admin or auth_svc.user_has(user, "expense", "view")


@router.post("/groups/reconcile")
def reconcile_preview(payload: DocumentSelection, db: Session = Depends(get_db), user=Depends(current_user)):
    from .intake_reconcile import reconcile
    _guard(user, "view")
    return reconcile(db, _tenant_id(), payload.document_ids, _can_match_claim(user))


@router.post("/groups/reconcile/apply")
def reconcile_apply(payload: ReconcileApply, db: Session = Depends(get_db), user=Depends(current_user)):
    from .intake_reconcile import reconcile, verify_sources
    _guard(user, "view")
    tenant = _tenant_id()
    docs = _load_documents(db, payload.document_ids)
    if payload.claim_id and _can_match_claim(user):
        db.scalar(select(models.ExpenseClaim).where(models.ExpenseClaim.tenant_id == tenant,
                  models.ExpenseClaim.id == payload.claim_id).with_for_update())
    rows = reconcile(db, tenant, payload.document_ids, _can_match_claim(user))
    if (len(rows) != 1 or rows[0].get("token") != payload.token
            or rows[0]["claim_id"] != payload.claim_id or set(rows[0]["document_ids"]) != set(payload.document_ids)):
        raise HTTPException(409, "归属、金额或可用规则已变化，请重新核对")
    verify_sources(docs)
    if rows[0]["action"] == "claim":
        return confirm_claim_attachment(AttachClaimSelection(document_ids=payload.document_ids,
                                        expense_claim_id=payload.claim_id), db, user)
    _guard(user, "create")
    return _save_reconciled_draft(db, payload.document_ids, rows[0]["proposal"])


def _save_reconciled_draft(db, ids, proposal):
    if not proposal["ready_to_save"] or proposal["missing"]:
        raise HTTPException(409, "原件或分录尚需核对")
    voucher = VoucherCreate(voucher_date=proposal["voucher_date"], note=proposal["note"],
        customer_id=proposal["customer_id"], status="draft", entries=proposal["entries"])
    return {"voucher_id": create_draft(db, ids, voucher).id, "status": "draft"}


@router.post("/groups/complete-upload")
def complete_upload(payload: DocumentSelection, db: Session = Depends(get_db), user=Depends(current_user)):
    """只保存本次上传完整覆盖的唯一组。跨批次和证据不足的原件转入核对。"""
    from .intake_reconcile import reconcile, verify_sources
    _guard(user, "view")
    _guard(user, "create")
    tenant = _tenant_id()
    ids = payload.document_ids
    # SQLite 忽略 FOR UPDATE，在读取归属前先取得写事务。
    # PostgreSQL 按账套串行分配凭证号，防止同一组分批上传时反向等待原件锁。
    if db.get_bind().dialect.name == "sqlite":
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
    else:
        db.scalar(select(models.CompanyInfo.id).where(
            models.CompanyInfo.tenant_id == tenant).order_by(models.CompanyInfo.id).limit(1).with_for_update())
    docs = _load_documents(db, ids)
    review = {"status": "review", "document_ids": ids}
    linked = {doc.voucher_id for doc in docs}
    if any(doc.expense_claim_id for doc in docs):
        return review
    if linked != {None}:
        if len(linked) == 1:
            voucher = tenant_get(db, models.Voucher, next(iter(linked)))
            if voucher and voucher.status == "draft":
                return {"status": "draft", "voucher_id": voucher.id, "existing": True}
        return review
    rows = reconcile(db, tenant, ids, _can_match_claim(user))
    if len(rows) != 1:
        return review
    row = rows[0]
    if not row["open_prefill"] or row["action"] == "claim":
        return review
    prefill = {"status": "prefill", "document_ids": row["document_ids"],
               "business_context": row["context"], "issues": row["issues"]}
    if (row["action"] != "draft" or row["issues"] or set(ids) != set(row["document_ids"])
            or len({doc.batch_id for doc in docs}) != 1):
        return prefill
    verify_sources(docs)
    result = _save_reconciled_draft(db, ids, row["proposal"])
    return {**result, "existing": False, "document_ids": ids,
            "matched_rule": row["proposal"]["matched_rule"], "evidence": row["evidence"]}
