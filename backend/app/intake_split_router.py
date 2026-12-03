"""核对分割单、原发票与结算凭据，确认只适用于本账套这组原件。"""
from datetime import datetime, timezone
import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import auth_svc, models
from .auth_mw import current_user
from .database import get_db
from .intake_grouping import field
from .intake_models import IntakeDocument
from .intake_reconcile import verify_sources
from .intake_split import MARKER, SPLIT, _fingerprint, _issue, _verified, split_groups
from .tenant import get_current_tenant

router = APIRouter()


class SplitReview(BaseModel):
    decision: Literal["verify", "revoke"]
    review_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_checked: StrictBool = False


def _review(db, user, document_id):
    tenant = get_current_tenant()
    if not tenant or user is None or not getattr(user, "id", None) or not all(
            auth_svc.user_has(user, module, action)
            for module, action in (("voucher", "view"), ("expense", "view"), ("expense", "approve"))):
        raise HTTPException(403, "请由有本账套报销审批、报销查看及凭证查看权限的人员核对分割资料")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant).with_for_update())
    sheet = db.scalar(select(IntakeDocument).where(IntakeDocument.tenant_id == tenant,
        IntakeDocument.id == document_id, IntakeDocument.document_type == SPLIT).with_for_update())
    if not company or not sheet:
        raise HTTPException(404, "本企业信息或分割单不存在")
    if sheet.expense_claim_id or (sheet.voucher_id and not db.scalar(select(models.Voucher.id).where(
            models.Voucher.tenant_id == tenant, models.Voucher.id == sheet.voucher_id,
            models.Voucher.status == "draft").with_for_update())):
        raise HTTPException(409, "资料已归属报销单或已入账，请核对原业务")
    pool = db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id == tenant)
                      .order_by(IntakeDocument.id).limit(5001)).all()
    if len(pool) > 5000:
        raise HTTPException(409, "本账套原件超过自动核对上限，请核对原业务")
    candidates = [group for group in split_groups(db, pool) if sheet in group]
    if len(candidates) != 1 or len(candidates[0]) > 100:
        raise HTTPException(409, "分割单关联不唯一，请核对编号")
    docs = db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id == tenant,
        IntakeDocument.id.in_([d.id for d in candidates[0]])).order_by(IntakeDocument.id)
        .with_for_update().execution_options(populate_existing=True)).all()
    issue = _issue(docs, company)
    if any(d.voucher_id != sheet.voucher_id or d.expense_claim_id for d in docs):
        issue = "有原件已归属其他凭证或报销单，请核对原业务"
    marker = sheet.extracted_fields.get(MARKER) or {}
    stamp = _fingerprint(docs, company)
    token = hashlib.sha256(json.dumps([stamp, marker, sheet.voucher_id], sort_keys=True).encode()).hexdigest()
    return company, sheet, docs, issue, stamp, token


@router.get("/documents/{document_id}/split-review")
def split_status(document_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    company, sheet, docs, issue, _, token = _review(db, user, document_id)
    return {"verified": bool(_verified(docs, company)), "issue": issue,
            "review_token": token, "can_create": auth_svc.user_has(user, "voucher", "create"),
            "documents": [{"id": d.id, "kind": d.document_type} for d in docs],
            "fields": {k: field(sheet, k) for k in sheet.extracted_fields if k != MARKER}}


@router.post("/documents/{document_id}/split-review")
def review_split(document_id: int, payload: SplitReview, db: Session = Depends(get_db), user=Depends(current_user)):
    company, sheet, docs, issue, stamp, token = _review(db, user, document_id)
    if token != payload.review_token:
        raise HTTPException(409, "分割单、结算依据或账套状态已变化，请重新核对")
    confirm = payload.decision == "verify"
    if confirm:
        if issue:
            raise HTTPException(409, issue)
        if not payload.evidence_checked:
            raise HTTPException(422, "请核对签署原件、实际受益、审批、独立交易原则及全部分摊依据")
        verify_sources(docs)
    marker = {"verified": confirm, "reviewed_at": datetime.now(timezone.utc).isoformat(),
              "reviewer_id": user.id, "fingerprint": stamp}
    sheet.extracted_fields = {**sheet.extracted_fields, MARKER: marker}
    db.commit()
    return {"verified": confirm, "document_id": document_id}
