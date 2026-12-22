"""附件 API:上传(发票/回单)、下载、删除。文件存本地卷,元数据入库。"""
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy.orm import Session
from sqlalchemy import select

from ..database import get_db
from ..config import settings
from .. import models, schemas, attach_svc, auth_svc
from ..auth_mw import current_user
from ..tenant import tenant_get

router = APIRouter(prefix="/api", tags=["attachments"])

ALLOWED_KINDS = attach_svc.ALLOWED_KINDS


def _att_module(att: models.Attachment) -> str:
    """按附件真实归属实体推断其所属权限模块。"""
    if att.contract_id:
        return "contract"
    if att.tax_filing_id:
        return "tax"
    if att.expense_application_id:
        return "expense_apply"
    if att.expense_claim_id:
        return "expense"
    return "voucher"


def _guard_att(att: models.Attachment, user, action: str) -> None:
    """按附件归属模块校验当前用户权限(超管放行);无权限抛 403。"""
    if user is None or getattr(user, "is_super_admin", False):
        return
    if not auth_svc.user_has(user, _att_module(att), action):
        raise HTTPException(status_code=403, detail="无权访问该附件")


def _guard_voucher_attachment_change(db, voucher):
    if voucher is None:
        return
    from ..transaction_service import lock
    from ..voucher_revision import locked_original
    lock(db)
    voucher = locked_original(db, voucher.id)
    if voucher is None:
        raise HTTPException(404, '凭证不存在')
    if voucher.status == 'posted':
        raise HTTPException(409, '已入账凭证原件须保留，请在原凭证更正中补充资料或调整显示')
    if voucher.workflow_instance_id:
        instance = tenant_get(db, models.WorkflowInstance, voucher.workflow_instance_id)
        if instance and instance.status == 'pending':
            raise HTTPException(409, '审批中的凭证须先撤回才能修改附件')


async def read_upload(file: UploadFile, kind: str) -> bytes:
    """校验类型/大小并返回文件字节。"""
    if kind not in ALLOWED_KINDS:
        raise HTTPException(status_code=400, detail=f"kind 必须是 {ALLOWED_KINDS} 之一")
    content = await file.read()
    if len(content) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="文件超过大小上限")
    if not content:
        raise HTTPException(status_code=400, detail="空文件")
    return content


@router.post(
    "/vouchers/{voucher_id}/attachments",
    response_model=schemas.AttachmentOut, status_code=201,
)
async def upload_attachment(
    voucher_id: int,
    kind: str = Form("other"),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    voucher = tenant_get(db, models.Voucher, voucher_id)
    if voucher is None:
        raise HTTPException(status_code=404, detail="凭证不存在")
    content = await read_upload(file, kind)
    _guard_voucher_attachment_change(db, voucher)
    stored = attach_svc.store_bytes(str(voucher_id), file.filename or "", content)
    attachment = attach_svc.make_attachment(
        kind=kind, original_name=file.filename or stored.name, stored_path=stored,
        mime_type=file.content_type or "", size_bytes=len(content),
        voucher_id=voucher_id)
    db.add(attachment)
    db.commit()
    db.refresh(attachment)
    return attachment


@router.get("/attachments/{attachment_id}/download")
def download_attachment(attachment_id: int, db: Session = Depends(get_db),
                        user=Depends(current_user)):
    attachment = tenant_get(db, models.Attachment, attachment_id)
    if attachment is None:
        raise HTTPException(status_code=404, detail="附件不存在")
    _guard_att(attachment, user, "view")
    path = Path(attachment.stored_path)
    if not path.exists():
        raise HTTPException(status_code=410, detail="文件已丢失")
    return FileResponse(
        path, media_type=attachment.mime_type, filename=attachment.original_name
    )


@router.get("/attachments/{attachment_id}/preview")
def preview_attachment(attachment_id: int, db: Session = Depends(get_db),
                       user=Depends(current_user)):
    """在线预览:以 inline 方式返回,浏览器直接渲染图片/PDF。"""
    attachment = tenant_get(db, models.Attachment, attachment_id)
    if attachment is None:
        raise HTTPException(status_code=404, detail="附件不存在")
    _guard_att(attachment, user, "view")
    path = Path(attachment.stored_path)
    if not path.exists():
        raise HTTPException(status_code=410, detail="文件已丢失")
    return FileResponse(
        path,
        media_type=attachment.mime_type or "application/octet-stream",
        content_disposition_type="inline",
    )


def _preview_source(attachment_id, db, user):
    attachment = tenant_get(db, models.Attachment, attachment_id)
    if attachment is None:
        raise HTTPException(404, '附件不存在')
    _guard_att(attachment, user, 'view')
    path = Path(attachment.stored_path)
    if not path.is_file():
        raise HTTPException(410, '文件已丢失')
    return attachment, path


@router.get('/attachments/{attachment_id}/preview-data')
def structured_preview(attachment_id: int, entry_index: int | None = None,
                       db: Session = Depends(get_db), user=Depends(current_user)):
    from ..attachment_preview import data
    attachment, path = _preview_source(attachment_id, db, user)
    return JSONResponse(data(path, attachment.original_name, entry_index), headers={
        'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff'})


@router.get('/attachments/{attachment_id}/preview-entry')
def preview_archive_entry(attachment_id: int, entry_index: int,
                          db: Session = Depends(get_db), user=Depends(current_user)):
    from ..attachment_preview import binary_member
    attachment, path = _preview_source(attachment_id, db, user)
    if Path(attachment.original_name).suffix.lower() != '.zip':
        raise HTTPException(415, '此附件不是ZIP')
    raw, mime = binary_member(path, entry_index)
    return Response(raw, media_type=mime, headers={'Cache-Control':'no-store',
        'X-Content-Type-Options':'nosniff', 'Content-Disposition':'inline',
        'Content-Security-Policy':"sandbox; default-src 'none'"})


@router.patch("/attachments/{attachment_id}", response_model=schemas.AttachmentOut)
def update_attachment_kind(
    attachment_id: int, kind: str = Form(...), db: Session = Depends(get_db),
    user=Depends(current_user)
):
    """变更已上传附件的类型。"""
    attachment = tenant_get(db, models.Attachment, attachment_id)
    if attachment is None:
        raise HTTPException(status_code=404, detail="附件不存在")
    _guard_att(attachment, user, "edit")
    _guard_voucher_attachment_change(db, attachment.voucher)
    if kind not in ALLOWED_KINDS:
        raise HTTPException(status_code=400, detail=f"kind 必须是 {ALLOWED_KINDS} 之一")
    attachment.kind = kind
    db.commit()
    db.refresh(attachment)
    return attachment


@router.delete("/attachments/{attachment_id}", status_code=204)
def delete_attachment(attachment_id: int, db: Session = Depends(get_db),
                      user=Depends(current_user)):
    attachment = tenant_get(db, models.Attachment, attachment_id)
    if attachment is None:
        raise HTTPException(status_code=404, detail="附件不存在")
    _guard_att(attachment, user, "delete")
    _guard_voucher_attachment_change(db, attachment.voucher)
    path = Path(attachment.stored_path)
    # 官方整日账单可由同企业多份凭证引用；仅删除最后一个文件引用，避免破坏其他凭证。
    shared=db.scalar(select(models.Attachment.id).where(models.Attachment.stored_path==str(path),models.Attachment.id!=attachment.id).execution_options(skip_tenant=True).limit(1))
    db.delete(attachment)
    db.commit()
    if not shared and path.exists():path.unlink(missing_ok=True)
