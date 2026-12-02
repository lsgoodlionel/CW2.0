"""人工确认后，将收集原件归属到指定的 CW 报销单。"""
import hashlib
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import attach_svc, models
from .intake_grouping import invoice_identity
from .intake_service import attachment_kind
from .intake_models import IntakeDocument
from .intake_vouchers import _load_documents
from .tenant import get_current_tenant, tenant_get


def attach_to_claim(db: Session, document_ids: list[int], claim_id: int) -> models.ExpenseClaim:
    """只补原件，不修改报销明细、状态或凭证分录；同目标重试不重复建附件。"""
    documents = _load_documents(db, document_ids)
    tenant_id = get_current_tenant() or 1
    claim = tenant_get(db, models.ExpenseClaim, claim_id)
    if claim is None or claim.tenant_id != tenant_id:
        raise HTTPException(404, "目标报销单不存在")
    if claim.voucher_id is not None:
        voucher = tenant_get(db, models.Voucher, claim.voucher_id)
        if voucher is None or voucher.tenant_id != tenant_id:
            raise HTTPException(409, "报销单关联凭证异常，请人工核对")
    for document in documents:
        if document.voucher_id is not None and document.voucher_id != claim.voucher_id:
            raise HTTPException(409, "收集文件已归属凭证")
        if document.expense_claim_id not in (None, claim.id):
            raise HTTPException(409, "收集文件已归属其他报销单")
        if not Path(document.stored_path).is_file():
            raise HTTPException(409, "收集原件缺失，请先恢复原件")

    # 同一发票号码及购销方税号重复上传时，不允许跨业务对象再次归属。
    identities = {identity for document in documents
                  if (identity := invoice_identity(document)) is not None}
    if identities:
        other_documents = db.scalars(select(IntakeDocument).where(
            IntakeDocument.tenant_id == tenant_id,
            IntakeDocument.id.not_in([document.id for document in documents]),
        )).all()
        if any(invoice_identity(other) in identities and
               (other.voucher_id is not None or
                other.expense_claim_id not in (None, claim.id))
               for other in other_documents):
            raise HTTPException(409, "发票号码及购销方税号已归属其他业务对象，请人工核查")

    for document in documents:
        source = Path(document.stored_path)
        content = source.read_bytes()
        if hashlib.sha256(content).hexdigest() != document.sha256:
            raise HTTPException(409, "收集原件内容与登记哈希不一致，请人工核查")
        if claim.voucher_id is not None:
            document.voucher_id = claim.voucher_id
        existing_attachments = db.scalars(select(models.Attachment).where(
            models.Attachment.tenant_id == tenant_id,
            models.Attachment.expense_claim_id == claim.id,
            models.Attachment.original_name == document.original_name,
            models.Attachment.size_bytes == document.size_bytes)).all()
        if document.expense_claim_id == claim.id:
            # 备份恢复会改变文件路径，以内容哈希识别同一已归属附件。
            if any(path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == document.sha256
                   for item in existing_attachments if (path := Path(item.stored_path))):
                continue
        # 固定来源路径用于幂等重试；附件独立存储，删除附件不会删除收集原件。
        target_dir = attach_svc.upload_root() / f"claim_{claim.id}"
        target_dir.mkdir(parents=True, exist_ok=True)
        copied = target_dir / f"intake_{document.id}_{document.sha256}{source.suffix}"
        existing = db.scalar(select(models.Attachment).where(
            models.Attachment.tenant_id == tenant_id,
            models.Attachment.expense_claim_id == claim.id,
            models.Attachment.stored_path == str(copied)))
        if existing is not None:
            if not copied.is_file():
                copied.write_bytes(content)
            continue
        copied.write_bytes(content)
        attachment = attach_svc.make_attachment(
            kind=attachment_kind(document.document_type),
            original_name=document.original_name, stored_path=copied,
            mime_type=document.mime_type, size_bytes=document.size_bytes,
            expense_claim_id=claim.id, voucher_id=claim.voucher_id,
        )
        attachment.tenant_id = tenant_id
        db.add(attachment)
        document.expense_claim_id = claim.id
        document.voucher_id = claim.voucher_id
        document.status = "assigned"
    db.commit()
    db.refresh(claim)
    return claim
