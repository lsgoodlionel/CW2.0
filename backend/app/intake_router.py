"""需接入 CW main.py 的受权智能收集路由。"""
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import auth_svc
from .auth_mw import current_user
from .config import settings
from .database import get_db
from .intake_models import IntakeDocument
from .intake_service import ingest
from .intake_grouping import group_documents
from .intake_matching import find_target_candidates
from .intake_vouchers import attach_to_voucher, create_draft
from .schemas import VoucherCreate
from .tenant import tenant_get

router = APIRouter(prefix="/api/intake", tags=["intake"])


class DocumentSelection(BaseModel):
    document_ids: list[int] = Field(min_length=1, max_length=100)


class AttachSelection(DocumentSelection):
    voucher_id: int


class DraftSelection(DocumentSelection):
    voucher: VoucherCreate


def _guard(user, action: str) -> None:
    if user is None or getattr(user, "is_super_admin", False):
        return
    if not auth_svc.user_has(user, "voucher", action):
        raise HTTPException(status_code=403, detail="无权操作智能收集资料")


def _out(document: IntakeDocument, duplicate: bool = False) -> dict:
    return {
        "id": document.id, "status": document.status,
        "document_type": document.document_type, "original_name": document.original_name,
        "extracted_fields": document.extracted_fields, "warnings": document.warnings,
        "duplicate": duplicate, "voucher_id": document.voucher_id,
    }


@router.post("/documents", status_code=201)
async def upload_document(file: UploadFile = File(...), db: Session = Depends(get_db),
                          user=Depends(current_user)):
    _guard(user, "create")
    content = await file.read(settings.max_upload_bytes + 1)
    if len(content) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="文件超过大小上限")
    if not content:
        raise HTTPException(status_code=400, detail="空文件")
    try:
        document, duplicate = ingest(db, content, file.filename or "document")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _out(document, duplicate)


@router.get("/documents/{document_id}")
def get_document(document_id: int, db: Session = Depends(get_db),
                 user=Depends(current_user)):
    _guard(user, "view")
    document = tenant_get(db, IntakeDocument, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="收集资料不存在")
    return _out(document)


@router.get("/documents/{document_id}/preview")
def preview_document(document_id: int, db: Session = Depends(get_db),
                     user=Depends(current_user)):
    _guard(user, "view")
    document = tenant_get(db, IntakeDocument, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="收集资料不存在")
    path = Path(document.stored_path)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="原件不存在")
    return FileResponse(path, media_type=document.mime_type,
                        content_disposition_type="inline")


@router.get("/documents")
def list_documents(db: Session = Depends(get_db), user=Depends(current_user)):
    _guard(user, "view")
    documents = db.scalars(select(IntakeDocument).order_by(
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


@router.post("/groups/draft", status_code=201)
def confirm_draft(payload: DraftSelection, db: Session = Depends(get_db),
                  user=Depends(current_user)):
    _guard(user, "create")
    voucher = create_draft(db, payload.document_ids, payload.voucher)
    return {"voucher_id": voucher.id, "status": voucher.status}
