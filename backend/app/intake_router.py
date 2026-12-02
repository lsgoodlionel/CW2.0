"""需接入 CW main.py 的受权智能收集路由。"""
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import auth_svc
from .auth_mw import current_user
from .config import settings
from .database import get_db
from .intake_models import IntakeDocument
from .intake_service import ingest
from .tenant import tenant_get

router = APIRouter(prefix="/api/intake", tags=["intake"])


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


@router.get("/documents")
def list_documents(db: Session = Depends(get_db), user=Depends(current_user)):
    _guard(user, "view")
    documents = db.scalars(select(IntakeDocument).order_by(
        IntakeDocument.created_at.desc(), IntakeDocument.id.desc()).limit(100)).all()
    return [_out(document) for document in documents]
