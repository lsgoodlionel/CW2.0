"""需接入 CW main.py 的受权智能收集路由。"""
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Literal, get_args

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import auth_svc
from .auth_mw import current_user
from .config import is_saas, settings
from .database import get_db
from .intake_models import IntakeBatch, IntakeDocument
from .intake_authorization import MARKER as AUTHORIZATION_MARKER, TYPE as AUTHORIZATION_TYPE
from .intake_authorization_router import router as authorization_router
from .intake_service import ingest
from .intake_grouping import is_red, group_documents
from .intake_matching import find_target_candidates
from .intake_vouchers import _load_documents, attach_to_voucher, create_draft, same_voucher_documents
from .intake_draft_proposal import draft_proposal
from .intake_scenes import scene_options
from .intake_prepaid import ServiceSchedule, schedule
from .intake_claims import attach_to_claim
from .intake_batch import create_batch, add_document, finish_batch, run_grouping_task, batch_status, list_batches
from .intake_llm import suggest_account
from .intake_feedback import FeedbackReviewIn, review_model_suggestion
from .intake_guard import review_voucher
from .intake_guard import IntakePostingReview, WRITE_OFF_MARKER, WRITE_OFF_NOTE, write_off_stamp
from . import models
from .schemas import VoucherCreate
from .tenant import get_current_tenant, tenant_get

router = APIRouter(prefix="/api/intake", tags=["intake"])
router.include_router(authorization_router)


class DocumentSelection(BaseModel):
    document_ids: list[int] = Field(min_length=1, max_length=100)


class UploadSelection(DocumentSelection):
    # 只由上传入口显式开启。原有手动调用仍仅处理选中的同批原件。
    include_related: bool = Field(default=False, strict=True)


class AttachSelection(DocumentSelection):
    voucher_id: int
    draft_only: bool = Field(default=False, strict=True)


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
    visible = {k: v for k, v in (document.extracted_fields or {}).items()
               if k not in (AUTHORIZATION_MARKER, WRITE_OFF_MARKER, "_split_review", "_settlement_operations", "_settlement_plan", "_manual_relation", "_pre_vouchers", "_pre_voucher_review", "manifest_rows")}
    if isinstance(visible.get("agent_account"), dict):
        visible["agent_account"] = {"value": "****" + str(visible["agent_account"].get("value", ""))[-4:]}
    return {
        "id": document.id, "status": document.status,
        "is_red": is_red(document), "document_type": document.document_type, "original_name": document.original_name,
        "extracted_fields": visible, "warnings": document.warnings,
        "duplicate": duplicate, "voucher_id": document.voucher_id,
        "expense_claim_id": document.expense_claim_id,
        "pre_voucher_history": [
            {key: saved.get(key) for key in ("number", "status", "document_ids", "reason", "reviewed_at")}
            for saved in (document.extracted_fields or {}).get("_pre_vouchers", {}).values()
        ],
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
    """补识别未归属原件；封批只停止上传，新增识别证据保留来源并重建分组快照。"""
    import hashlib
    from copy import deepcopy
    from .intake_ocr_layout import merge_located_amount
    from .intake_service import detect_file_type, recognize, validation_warnings

    _guard(user, "edit")
    doc = _document(db, document_id)
    if doc.batch_id:
        batch = db.scalar(select(IntakeBatch).where(
            IntakeBatch.id == doc.batch_id, IntakeBatch.tenant_id == _tenant_id()).with_for_update())
        if not batch:
            raise HTTPException(404, "收集批次不存在")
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
    fields.pop(AUTHORIZATION_MARKER, None)
    fields.pop("_split_review", None)
    fields.pop("_settlement_operations", None)
    fields.pop("_settlement_plan", None)
    for key, item in incoming.items():
        if key not in fields:
            fields[key] = item
            continue
        old = fields[key]
        located = merge_located_amount(key, old, item)
        if located is not None:
            fields[key] = located
            continue
        if key == "description":
            from .intake_description import merge
            combined = merge(old, item)
            if combined is not None:
                fields[key] = combined
                continue
        for candidate in [item, *item.get("conflicts", [])]:
            if all(candidate["value"] != x["value"] for x in [old, *old.get("conflicts", [])]):
                old.setdefault("conflicts", []).append({k: v for k, v in candidate.items() if k != "conflicts"})
    if doc_type != "unknown":
        doc.document_type = doc_type
    doc.extracted_fields = fields
    doc.warnings = list(dict.fromkeys([*warnings, *validation_warnings(fields)]))
    doc.status = "needs_review"
    db.add(models.OperationLog(tenant_id=_tenant_id(), action_type="other", action="补识别收集原件",
        method="POST", path=f"/api/intake/documents/{doc.id}/recognize", entity_id=str(doc.id),
        summary="未归属原件补识别，原文件哈希保持；不同字段保留冲突", status_code=200))
    if doc.batch_id and batch.status == "finished":
        batch.grouping_status = "queued"
    db.commit()
    if doc.batch_id and batch.status == "finished":
        run_grouping_task(db, batch.id)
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
    voucher = attach_to_voucher(db, payload.document_ids, payload.voucher_id, draft_only=payload.draft_only)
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
    from .intake_reconcile import verify_sources
    documents = _load_documents(db, payload.document_ids)
    verify_sources(documents)
    if all(not document.voucher_id for document in documents):
        from .intake_claim_group import _attachment_issue
        from .intake_supplements import support_group_issue
        if issue := (support_group_issue(db, documents) or _attachment_issue(db, _tenant_id(), documents)):
            raise HTTPException(409, issue)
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
    from .intake_prefill import review_document
    documents = _load_documents(db, payload.document_ids, lock=False)
    result["documents"] = [review_document(document) for document in documents]
    from .intake_checklist import build as build_checklist
    result["reimbursement_checklist"] = build_checklist(documents)
    if any(not item["available"] for item in result["documents"]):
        result["missing"].append("部分收集原件已缺失，请恢复或重新收集后制证")
        result["ready_to_save"] = False
    result["scene_options"] = scene_options(db, documents)
    return result


@router.post("/groups/perspective")
def perspective_preview(payload: DocumentSelection, db: Session = Depends(get_db), user=Depends(current_user)):
    _guard(user, "view")
    from .intake_perspective import group_perspective
    return group_perspective(db, _load_documents(db, payload.document_ids))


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
        if (existing is not None and existing.status == "draft"
                and same_voucher_documents(db, existing.id, documents)):
            return {"voucher_id": existing.id, "status": "draft", "warnings": ["已存在同一原件草稿"]}
    if any(document.voucher_id or document.expense_claim_id for document in documents):
        raise HTTPException(409, "部分原件已归属其他凭证或报销单")
    from .intake_reconcile import verify_sources
    verify_sources(documents)
    from .financial_automation import prepare_defaults
    prepare_defaults(db, _tenant_id(), '/api/intake/groups/auto-draft')
    proposal = draft_proposal(db, payload.document_ids, payload.business_context, payload.gross_expense_confirmed,
                          payload.tax_choices, payload.confirmed_date)
    if not proposal["ready_to_save"]:
        raise HTTPException(409, {"message": "自动制证条件不足，请在草稿页补齐",
                                  "missing": proposal["missing"]})
    if proposal.get("origin_voucher_id") is not None or proposal.get("settlement_operations"):
        return {**_save_reconciled_draft(db, payload.document_ids, proposal), "warnings": proposal["warnings"]}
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
    from .contract_accounting import calculate, FIELD_NAMES, OPERATIONS
    from .intake_grouping import field
    evidence=[]
    for document in db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id==voucher.tenant_id,
            IntakeDocument.voucher_id==voucher_id)):
        operation=field(document,'contract_operation')
        if operation not in OPERATIONS:continue
        try:
            result=calculate(operation,{key:field(document,key) for key in FIELD_NAMES})
            evidence.append(dict(document_id=document.id,title=OPERATIONS[operation],**result))
        except ValueError:
            evidence.append(dict(document_id=document.id,title=OPERATIONS[operation],error='当前原件计算字段不完整，请核对原文后重新匹配'))
    from .intake_guard import pending_order_review
    result = {"is_intake_voucher": marker is not None,
              "reviewed_at": marker.reviewed_at if marker else None, "contract_evidence": evidence}
    if marker and (note := pending_order_review(db, voucher)):
        result["paid_order_review"] = note
    return result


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
    expected_prepare_advance: bool | None = None


def _advance_selected(db, tenant, user, row):
    from .intake_expense_defaults import overview
    return (row.get("action") == "draft" and not row["issues"]
            and (row.get("proposal") or {}).get("auto_basis") == "paid_order"
            and user is not None and auth_svc.user_has(user, "expense", "create")
            and overview(db, tenant)["ready"])


def _can_match_claim(user):
    return user is None or user.is_super_admin or auth_svc.user_has(user, "expense", "view")


@router.post("/groups/reconcile")
def reconcile_preview(payload: DocumentSelection, db: Session = Depends(get_db), user=Depends(current_user)):
    from .intake_reconcile import reconcile
    _guard(user, "view")
    from .intake_checklist import build as build_checklist
    tenant = _tenant_id()
    rows = reconcile(db, tenant, payload.document_ids, _can_match_claim(user))
    ids = sorted({key for row in rows for key in row["document_ids"]})
    originals = {doc.id: doc for doc in _load_documents(db, ids, lock=False)} if ids else {}
    for row in rows:
        row["reimbursement_checklist"] = build_checklist([originals[key] for key in row["document_ids"]])
        row["prepare_advance"] = _advance_selected(db, tenant, user, row)
    return rows


def _lock_intake_tenant(db, tenant):
    if db.get_bind().dialect.name == "sqlite":
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
    else:
        db.scalar(select(models.CompanyInfo.id).where(
            models.CompanyInfo.tenant_id == tenant).order_by(models.CompanyInfo.id).limit(1).with_for_update())


class PreVoucherDecision(DocumentSelection):
    token: str = Field(min_length=64, max_length=64)
    decision: Literal["confirm", "reject"]
    reason: str = Field(min_length=3, max_length=300)


@router.post("/pre-vouchers/review")
def review_pre_voucher(payload: PreVoucherDecision, db: Session = Depends(get_db), user=Depends(current_user)):
    from datetime import datetime, timezone
    from . import models
    from .intake_pre_vouchers import REVIEW, SNAPSHOT, _fingerprint
    from .intake_reconcile import reconcile, verify_sources
    _guard(user, "view")
    _guard(user, "create")
    reason = payload.reason.strip()
    if len(reason) < 3:
        raise HTTPException(422, "请记录至少三个字的初审依据")
    tenant = _tenant_id()
    _lock_intake_tenant(db, tenant)
    docs = _load_documents(db, payload.document_ids)
    number = _fingerprint([tenant, sorted(d.sha256 for d in docs)])[:20]
    owner = docs[0]
    reviewed = dict((owner.extracted_fields or {}).get(REVIEW, {}))
    if reviewed.get(number) == payload.token and payload.decision == "reject":
        return {"status": "rejected", "number": "预-"+number}
    if payload.decision == "confirm" and all(
            (d.extracted_fields or {}).get("_manual_relation", {}).get("pre_token") == payload.token for d in docs):
        return {"status": "confirmed", "number": "预-"+number}
    rows = reconcile(db, tenant, payload.document_ids, _can_match_claim(user))
    row = next((r for r in rows if sorted(r["document_ids"]) == sorted(payload.document_ids)
                and (r.get("pre_voucher") or {}).get("token") == payload.token), None)
    if not row:
        raise HTTPException(409, "预凭证原件、竞争候选或依据已变化，请刷新再核对")
    pre = row["pre_voucher"]
    source_ids = sorted({i for i, _ in pre["sources"]})
    verify_sources(docs + (_load_documents(db, source_ids) if source_ids else []))
    snapshots = dict(owner.extracted_fields.get(SNAPSHOT, {}))
    snapshots[pre["number"]] = {**pre, "document_ids": row["document_ids"], "evidence": row["evidence"],
                                "issues": row["issues"], "status": payload.decision, "reason": reason,
                                "reviewed_at": datetime.now(timezone.utc).isoformat(), "reviewer_id": getattr(user, "id", None)}
    owner.extracted_fields = {**owner.extracted_fields, SNAPSHOT: snapshots}
    if payload.decision == "reject":
        reviewed[number] = payload.token
        owner.extracted_fields = {**owner.extracted_fields, REVIEW: reviewed}
    else:
        marker = dict(group_id=pre["number"], hashes=sorted(d.sha256 for d in docs), reason=payload.reason,
                      actor_id=getattr(user, "id", None), pre_token=payload.token,
                      created_at=datetime.now(timezone.utc).isoformat())
        for doc in docs:
            doc.extracted_fields = {**doc.extracted_fields, "_manual_relation": marker}
    db.add(models.OperationLog(tenant_id=tenant, action_type="other", action="预凭证初审", method="POST",
           path="/api/intake/pre-vouchers/review", summary=pre["number"]+" "+payload.decision,
           detail=payload.reason, status_code=200))
    db.commit()
    return {"status": "confirmed" if payload.decision == "confirm" else "rejected", "number": pre["number"]}


@router.post("/groups/reconcile/apply")
def reconcile_apply(payload: ReconcileApply, db: Session = Depends(get_db), user=Depends(current_user)):
    from .intake_reconcile import reconcile, verify_sources
    _guard(user, "view")
    tenant = _tenant_id()
    _lock_intake_tenant(db, tenant)
    docs = _load_documents(db, payload.document_ids)
    if payload.claim_id and _can_match_claim(user):
        db.scalar(select(models.ExpenseClaim).where(models.ExpenseClaim.tenant_id == tenant,
                  models.ExpenseClaim.id == payload.claim_id).with_for_update())
    rows = reconcile(db, tenant, payload.document_ids, _can_match_claim(user))
    if (len(rows) != 1 or rows[0].get("token") != payload.token
            or rows[0]["claim_id"] != payload.claim_id or set(rows[0]["document_ids"]) != set(payload.document_ids)):
        raise HTTPException(409, "归属、金额或可用规则已变化，请重新核对")
    advance = _advance_selected(db, tenant, user, rows[0])
    if payload.expected_prepare_advance is not None and payload.expected_prepare_advance != advance:
        raise HTTPException(409, "报销政策或申请权限已变化，请重新预览")
    verify_sources(docs)
    if rows[0]["action"] == "claim":
        return confirm_claim_attachment(AttachClaimSelection(document_ids=payload.document_ids,
                                        expense_claim_id=payload.claim_id), db, user)
    _guard(user, "create")
    if rows[0]["action"] == "supplement":
        _guard(user, "edit")
        from .intake_supplements import attach_existing
        voucher_id = attach_existing(db, docs, rows[0]["target_voucher_id"])
        db.commit()
        return dict(voucher_id=voucher_id, status="draft", existing=True, supplemented=True)
    from .intake_expense_defaults import prepare as prepare_expense
    if advance:
        claim_drafts = prepare_expense(db, tenant, rows, {doc.id: doc for doc in docs}, user, paid_only=True)
        if not claim_drafts:
            raise HTTPException(409, "报销人员或原件未通过校验，请核对后重新处理")
        db.commit()
        return claim_drafts[0]
    return _save_reconciled_draft(db, payload.document_ids, rows[0]["proposal"])


def _save_reconciled_draft(db, ids, proposal):
    from .intake_perspective import assert_identity
    assert_identity(db, _load_documents(db, ids))
    if not proposal["ready_to_save"] or proposal["missing"]:
        raise HTTPException(409, "原件或分录尚需核对")
    voucher = VoucherCreate(voucher_date=proposal["voucher_date"], note=proposal["note"],
        customer_id=proposal["customer_id"], status="draft", entries=proposal["entries"])
    if proposal.get("settlement_operations"):
        from .settlement_operations import save
        return save(db, ids, proposal)
    origin_id = proposal.get("origin_voucher_id")
    if origin_id is None:
        return {"voucher_id": create_draft(db, ids, voucher).id, "status": "draft"}
    # 锁定整张原凭证。保存草稿及其核销关联同成同败，不允许按余额推测或二次核销。
    tenant = _tenant_id()
    connection = db.connection()
    if connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    origin = db.scalar(select(models.Voucher).where(
        models.Voucher.tenant_id == tenant, models.Voucher.id == origin_id
    ).with_for_update().execution_options(populate_existing=True))
    entry = db.scalar(select(models.VoucherEntry).where(
        models.VoucherEntry.tenant_id == tenant, models.VoucherEntry.voucher_id == origin_id,
        models.VoucherEntry.id == proposal.get("source_entry_id")
    ).with_for_update().execution_options(populate_existing=True))
    if (not origin or origin.status != "posted" or origin.voucher_date > voucher.voucher_date or not entry
            or origin.total_credit != origin.total_debit or origin.total_credit != entry.credit + entry.debit
            or sum(line.debit for line in voucher.entries) != origin.total_credit
            or not any(line.account_id == entry.account_id and line.sub_account == entry.sub_account
                       and line.debit == entry.credit and line.credit == entry.debit for line in voucher.entries)):
        raise HTTPException(409, "原凭证或核销分录已改变，请重新核对原期明细及金额")
    link = models.VoucherLink
    if db.scalar(select(link.id).where(link.tenant_id == tenant,
                 link.relation_type.in_(("write_off", "reversal")),
                 (link.source_id == origin_id) | (link.target_id == origin_id)).limit(1)):
        raise HTTPException(409, "原凭证已有核销或冲销关联，请查原业务")
    with Session(bind=connection, join_transaction_mode="create_savepoint") as work:
        saved_id = create_draft(work, ids, voucher).id
    stamp = write_off_stamp(origin, entry)
    for doc in _load_documents(db, ids):
        doc.extracted_fields = {**doc.extracted_fields, WRITE_OFF_MARKER: stamp}
    db.add(link(tenant_id=tenant, source_id=saved_id, target_id=origin_id,
                relation_type="write_off", note=WRITE_OFF_NOTE))
    db.commit()
    db.expire_all()
    return {"voucher_id": saved_id, "status": "draft", "origin_voucher_id": origin_id}


def _review_step(row, docs):
    from .intake_grouping import field
    if any(doc.document_type == AUTHORIZATION_TYPE for doc in docs):
        return "打开委托书核对签名或盖章、范围、报销单号、金额、期限和代理人账号，由报销审批人员核验后重新匹配。"
    if row["action"] == "claim":
        return "已匹配报销单。请在归属核对中确认补到报销单，避免另做费用凭证。"
    issues = "；".join(row["issues"])
    if any(field(d, "payment_method") == "个人支付" for d in docs):
        return "订单注明个人支付：请确认实际垫付人员并关联报销及审批记录；不把个人银行卡当作企业银行账户。"
    if "银行存款明细" in issues:
        return "本企业收付方向已核对，但银行明细尚不唯一。请在企业信息补本方开户行全称和账号，或核对会计科目中的账户明细；与原件一致的一次设置可供后续自动匹配，不要猜基本户或一般户。"
    if "明细未唯一匹配" in issues or "明细已停用、重名或未配置" in issues:
        return "请在会计科目核对该往来单位/业务对应的唯一启用明细，或在已批准账套规则中指定明细。已有同名往来明细可自动带入，无需逐张重选；不要用历史分录替代本次业务依据。"
    if "补传" in issues or "请补" in issues:
        return ""
    if any(term in issues for term in ("重复", "冲突", "多笔", "已有归属", "红冲", "旧账")):
        return "先查原凭证和已关联附件，确认同一笔业务后补件，不要重复入账。"
    if "报销" in issues and "付款、验收或报销" not in issues:
        return "核对报销单号、销方税号、票号和金额，个人垫付请关联报销单。"
    kinds = {doc.document_type for doc in docs}
    if "acceptance" in kinds and "invoice" not in kinds:
        return "请补同订单的采购发票。已付款另补银行回单，未付款请核对验收单结算状态。"
    if "invoice" in kinds and "payment" in kinds:
        return "核对收付款双方、金额及共同业务编号。采购入库还需同订单的合格验收单。"
    if "invoice" in kinds:
        if "销项" in issues:
            return "请核对履约日期及结算方式，已收款请补收款回单。"
        return "已付款补银行回单，个人垫付关联报销单，采购入库补验收单；未付请核对业务日期和应付依据。"
    if "payment" in kinds:
        return "核对收付方向、交易日期和流水。购销款补对应发票，报销付款核对报销单，银行收费或结息核对本方账户。"
    return "请核对原件类型、编号和归属，补齐同笔业务的相关附件后重新匹配。"


def _finish_group(db, row, members, selected, include_related, overlap, user):
    from .intake_reconcile import verify_sources

    keys = row["document_ids"]
    issues = list(row["issues"])
    from .intake_perspective import group_perspective
    perspective = group_perspective(db, members)
    if perspective["blocking"]:
        issues.extend(perspective["issues"])
    readonly = {"status": "review", "document_ids": keys, "issues": issues,
                "evidence": row["evidence"], "next_step": _review_step(row, members),
                "prior_voucher_ids": row.get("prior_voucher_ids", [])}
    if pre := row.get("pre_voucher"):
        from .intake_pre_vouchers import SNAPSHOT
        owner = min(members, key=lambda d: d.id)
        saved = dict((owner.extracted_fields or {}).get(SNAPSHOT, {}))
        saved[pre["number"]] = {**pre, "document_ids": keys, "evidence": row["evidence"], "issues": issues}
        owner.extracted_fields = {**owner.extracted_fields, SNAPSHOT: saved}
        return {**readonly, "status": "prefill" if row["open_prefill"] else "review",
                "business_context": row["context"], "pre_voucher_number": pre["number"],
                "next_step": "已生成预凭证，请在待初审分类核对原件"}
    if overlap:
        issues.append("原件同时出现在多组业务，请先确认唯一归属")
        return readonly
    if row["action"] == "supplement" and not issues:
        from .intake_supplements import attach_existing
        try:
            _guard(user, "edit")
        except HTTPException:
            issues.append("补入原凭证需要凭证编辑权限，请交财务人员处理")
            return readonly
        with Session(bind=db.connection(), join_transaction_mode="create_savepoint") as group:
            voucher_id = attach_existing(group, _load_documents(group, keys), row["target_voucher_id"])
            group.commit()
        return dict(status="draft", voucher_id=voucher_id, existing=True, supplemented=True,
                    document_ids=keys, evidence=row["evidence"])
    if not row["open_prefill"] or row["action"] == "claim":
        return readonly
    readonly.update(status="prefill", business_context=row["context"])
    if row["action"] != "draft" or issues:
        return readonly
    extra = set(keys) - selected
    if extra or len({doc.batch_id for doc in members}) > 1:
        # 原件关系已明确确认并持久化时，补识别任一成员可继续处理原整组。
        # 自动新扩充的成员没有该确认标记，仍受“只向前补件”的边界保护。
        group_id = row.get("manual_group_id")
        confirmed_group = bool(group_id) and all(
            isinstance(marker := (d.extracted_fields or {}).get("_manual_relation"), dict)
            and marker.get("group_id") == group_id and d.sha256 in marker.get("hashes", []) for d in members)
        # 补传仅可向前找已收集的原件。拒绝吸入并发新增、已归属或待重识别的资料。
        economic_extra = extra - set(row.get("support_ids", []))
        if ((not confirmed_group and (not include_related or
                (economic_extra and max(economic_extra) >= max(selected.intersection(keys)))))
                or any(d.status not in ("needs_review", "recognized", "unassigned")
                       or d.expense_claim_id or d.voucher_id for d in members)):
            issues.append("关联到其他原件，请核对全部附件后再制证")
            return readonly
    verify_sources(members)
    # create_draft 会 commit。子会话仅提交当前组的 SAVEPOINT，外层仍持有账套锁。
    with Session(bind=db.connection(), join_transaction_mode="create_savepoint") as group:
        from .intake_expense_defaults import prepare as prepare_expense
        originals = _load_documents(group, keys)
        if _advance_selected(group, _tenant_id(), user, row):
            claims = prepare_expense(group, _tenant_id(), [row], {doc.id: doc for doc in originals}, user, paid_only=True)
            if not claims:
                issues.append("报销人员或原件未通过校验，请核对后重新处理")
                return readonly
            group.commit()
            return claims[0]
        result = _save_reconciled_draft(group, keys, row["proposal"])
    return {**result, "existing": False, "document_ids": keys,
            "matched_rule": row["proposal"].get("matched_rule"), "evidence": row["evidence"],
            "related_ids": sorted(extra)}


@router.post("/groups/complete-upload")
def complete_upload(payload: UploadSelection, db: Session = Depends(get_db), user=Depends(current_user)):
    """互不重叠的强证据组分别保存待复核草稿。已完成的组在重试时只返回原草稿。"""
    from .intake_reconcile import reconcile
    _guard(user, "view")
    _guard(user, "create")
    tenant = _tenant_id()
    ids = payload.document_ids
    _lock_intake_tenant(db, tenant)
    docs = _load_documents(db, ids)
    from .financial_automation import prepare_defaults
    defaults = prepare_defaults(db, tenant, '/api/intake/groups/complete-upload')
    from .intake_counterparties import prepare as prepare_counterparties
    prepared_customers = prepare_counterparties(db, tenant, docs, user)
    items, pending, linked, claimed_groups = [], [], defaultdict(list), defaultdict(list)
    for doc in docs:
        if doc.expense_claim_id and _can_match_claim(user) and (claim:=tenant_get(db,models.ExpenseClaim,doc.expense_claim_id)) and claim.status=='draft':
            claimed_groups[claim.id].append(doc.id)
        elif doc.expense_claim_id or (not doc.voucher_id and doc.status == "assigned"):
            items.append(dict(status="review", document_ids=[doc.id], issues=["原件已有归属，请核对原业务"]))
        elif doc.voucher_id:
            linked[doc.voucher_id].append(doc.id)
        else:
            pending.append(doc.id)
    for ident, keys in claimed_groups.items():
        items.append(dict(status="claim_draft", existing=True, expense_claim_id=ident, document_ids=keys,
                          next_step="已找到原报销草稿。请核对实际垫付、用途及审批。"))
    for ident, keys in linked.items():
        voucher = tenant_get(db, models.Voucher, ident)
        if voucher and voucher.tenant_id == tenant and voucher.status == "draft":
            items.append(dict(status="draft", voucher_id=ident, existing=True, document_ids=keys))
        else:
            items.append(dict(status="review", document_ids=keys, issues=["已关联凭证，请先核对旧账"]))
    selected = set(pending)
    can_claim = _can_match_claim(user)
    rows = reconcile(db, tenant, pending, can_claim) if pending else []
    scope = {key for row in rows for key in row["document_ids"]}
    if scope - selected:
        # 初次规划只用于找到补件范围；锁定完整组后重建计划，防止并发补传抢占归属。
        db.expire_all()
        docs = _load_documents(db, sorted(scope | selected))
        rows = reconcile(db, tenant, pending, can_claim)
    by_id = {doc.id: doc for doc in docs}
    used = Counter(key for row in rows for key in row["document_ids"])
    origins = Counter((r.get("proposal") or {}).get("origin_voucher_id") for r in rows)
    multi = len(items) + len(rows) > 1
    for row in rows:
        keys = row["document_ids"]
        origin_id = (row.get("proposal") or {}).get("origin_voucher_id")
        if origin_id and origins[origin_id] > 1:
            items.append(dict(status="review", document_ids=keys, issues=["多组业务对应同一原凭证，请核对核销归属"]))
            continue
        if (not (selected.intersection(keys) or selected.intersection(i for i, _ in (row.get("pre_voucher") or {}).get("sources", []))) or not set(keys) <= by_id.keys() or len(keys) > 100):
            items.append(dict(status="review", document_ids=keys, issues=["归组范围已变化或过大，请重新核对"]))
            continue
        try:
            items.append(_finish_group(db, row, [by_id[key] for key in keys], selected,
                                       getattr(payload, "include_related", False),
                                       any(used[key] > 1 for key in keys), user))
        except (HTTPException, IntegrityError, ValidationError) as exc:
            if isinstance(exc, HTTPException) and (not multi or exc.status_code not in (400, 404, 409, 422)):
                raise
            detail = (exc.detail if isinstance(exc, HTTPException) and isinstance(exc.detail, str)
                      else "业务归属或凭证编号已变化，请刷新后重试")
            if isinstance(exc, ValidationError):
                detail = "草稿分录字段校验未通过，请核对摘要、金额和科目明细"
            items.append(dict(status="review", document_ids=keys, issues=[detail]))
    from .intake_expense_defaults import prepare as prepare_expense
    claim_drafts=prepare_expense(db,tenant,[row for row in rows if not row.get('pre_voucher') and (getattr(payload,'include_related',False) or set(row['document_ids'])<=selected)],by_id,user)
    if any(item.get("supplemented") for item in items):
        supplements = {item["voucher_id"]: item for item in items if item.get("supplemented")}
        merged = []
        for item in items:
            supplement = supplements.get(item.get("voucher_id"))
            if supplement is not None and supplement is not item and item.get("existing"):
                supplement["document_ids"] = sorted(set(supplement["document_ids"] + item["document_ids"]))
            else:
                merged.append(item)
        items = merged
    claimed={key for item in claim_drafts for key in item['document_ids']}
    items=[item for item in items if not claimed.intersection(item['document_ids'])]+claim_drafts
    if (any(i.get('pre_voucher_number') for i in items) or defaults['created'] or prepared_customers or claim_drafts
            or any(item["status"] == "claim_draft" and not item.get("existing") for item in items)
            or any(item["status"] == "draft" and (not item["existing"] or item.get("supplemented")) for item in items)):
        db.commit()
        db.expire_all()
    if len(items) == 1:
        return {**items[0], "prepared_customers": prepared_customers}
    count = sum(item["status"] == "draft" for item in items)
    return {"status": "batch" if count else "review", "items": items, "document_ids": ids,
            "draft_count": count, "review_count": len(items) - count, "prepared_customers": prepared_customers}


@router.get('/expense-policy')
def expense_policy(db: Session = Depends(get_db), user=Depends(current_user)):
    _guard(user,'view')
    from .intake_expense_defaults import overview
    return overview(db,_tenant_id())


@router.get('/settlement-catalog')
def settlement_catalog(db: Session = Depends(get_db), user=Depends(current_user)):
    from .settlement_catalog import catalog
    _guard(user, 'view')
    return catalog(db, _tenant_id())


from .settlement_allocation import AllocationPreview


@router.post('/allocation-preview')
def allocation_preview(payload: AllocationPreview, user=Depends(current_user)):
    from .settlement_allocation import allocate
    _guard(user, 'view')
    _tenant_id()
    return allocate(payload)


from .intake_split_router import router as split_router
router.include_router(split_router)


from .settlement_operations_router import router as settlement_operations_router
router.include_router(settlement_operations_router)


from .intake_bulk_router import router as bulk_router
router.include_router(bulk_router)


from .intake_manual_groups import router as manual_groups_router
router.include_router(manual_groups_router)
