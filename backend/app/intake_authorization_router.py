"""人工核验与撤销。审批人只对当时看到的原件、字段和本账套负责。"""
from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import auth_svc, models
from .auth_mw import current_user
from .database import get_db
from .intake_authorization import MARKER, TYPE, fingerprint, form_issue, verified
from .intake_models import IntakeDocument
from .intake_reconcile import verify_sources
from .tenant import get_current_tenant

router = APIRouter()


class AuthorizationDecision(BaseModel):
    decision: Literal["verify", "revoke"]
    review_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    signed_original_checked: StrictBool = False


def _load(db, user, document_id):
    tenant = get_current_tenant()
    if not tenant or user is None or not getattr(user, "id", None) or not all(
            auth_svc.user_has(user, module, action)
            for module, action in (("voucher", "view"), ("expense", "view"), ("expense", "approve"))):
        raise HTTPException(403, "请由有本账套报销审批、报销查看和凭证查看权限的人员核验委托书")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant).with_for_update())
    doc = db.scalar(select(IntakeDocument).where(IntakeDocument.tenant_id == tenant, IntakeDocument.id == document_id,
                                                IntakeDocument.document_type == TYPE).with_for_update())
    if not company or not doc:
        raise HTTPException(404, "未找到本企业或委托代领原件")
    if doc.expense_claim_id or (doc.voucher_id and not db.scalar(select(models.Voucher.id).where(
            models.Voucher.tenant_id == tenant, models.Voucher.id == doc.voucher_id,
            models.Voucher.status == "draft").with_for_update())):
        raise HTTPException(409, "已归属报销单或已入账，请按原业务核查，不能在此改写授权")
    return company, doc


def _token(doc, company):
    return sha256(json.dumps([fingerprint(doc, company), doc.voucher_id, doc.extracted_fields.get(MARKER)],
                             sort_keys=True).encode()).hexdigest()


@router.get("/documents/{document_id}/authorization")
def authorization_status(document_id: int, db: Session = Depends(get_db), user=Depends(current_user)):
    company, doc = _load(db, user, document_id)
    marker = doc.extracted_fields.get(MARKER) or {}
    state = "verified" if verified(doc, company) else (
        "revoked" if marker.get("state") == "revoked" else "stale" if marker else "pending")
    return {"verified": state == "verified", "issue": form_issue(doc, company),
            "review_state": state, "reviewed_at": marker.get("reviewed_at"),
            "review_source": "本账套报销审批人员的人工核验记录" if marker else "上传原件提取的候选信息",
            "review_token": _token(doc, company), "can_create": auth_svc.user_has(user, "voucher", "create"),
            "fields": {key: value["value"] for key, value in doc.extracted_fields.items()
                       if key != MARKER and isinstance(value, dict) and "value" in value}}


@router.post("/documents/{document_id}/authorization")
def decide_authorization(document_id: int, payload: AuthorizationDecision,
                         db: Session = Depends(get_db), user=Depends(current_user)):
    company, doc = _load(db, user, document_id)
    if _token(doc, company) != payload.review_token:
        raise HTTPException(409, "原件、授权状态或企业信息已变化，请重新核对")
    if payload.decision == "verify":
        if not payload.signed_original_checked:
            raise HTTPException(422, "须人工核对原件、委托人签名或盖章及代领权限")
        if issue := form_issue(doc, company):
            raise HTTPException(409, issue)
        verify_sources([doc])
    state = "verified" if payload.decision == "verify" else "revoked"
    marker = {"state": state, "reviewer_id": user.id, "reviewed_at": datetime.now(timezone.utc).isoformat(),
              "fingerprint": fingerprint(doc, company)}
    doc.extracted_fields = {**doc.extracted_fields, MARKER: marker}
    db.commit()
    return {"verified": state == "verified", "document_id": document_id}
