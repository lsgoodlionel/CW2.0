"""已入账凭证的差额调整草稿；原凭证、交易和旧审批保持不变。"""
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from sqlalchemy import select
from . import models, auth_svc
from .tenant import tenant_get

RELATION = 'correction'


def origin_for(db, voucher):
    link = db.scalar(select(models.VoucherLink).where(models.VoucherLink.source_id == voucher.id,
        models.VoucherLink.relation_type == RELATION))
    if not link: return None
    origin = tenant_get(db, models.Voucher, link.target_id)
    if not origin or origin.status != 'posted': raise HTTPException(409, '更正原凭证缺失或不再是已入账状态')
    return origin


def has_adjustment(db,voucher_id):
    return bool(db.scalar(select(models.VoucherLink.id).where(models.VoucherLink.target_id==voucher_id,
        models.VoucherLink.relation_type==RELATION).limit(1)))


def create(db, origin, user, reason, confirmed):
    if not auth_svc.user_has(user, 'voucher', 'create') or not auth_svc.user_has(user, 'voucher', 'edit'):
        raise HTTPException(403, '创建更正草稿需要本企业凭证创建和编辑权限')
    if not confirmed or len(reason.strip()) < 8: raise HTTPException(422, '请确认差额调整方式并填写至少8字更正原因')
    from .transaction_service import lock
    lock(db)
    db.scalar(select(models.Tenant).where(models.Tenant.id == origin.tenant_id).with_for_update())
    origin = db.scalar(select(models.Voucher).where(models.Voucher.id == origin.id).with_for_update().execution_options(populate_existing=True))
    if origin.status != 'posted': raise HTTPException(409, '未入账凭证请先撤回并更正，不创建已入账调整')
    old = db.scalar(select(models.Voucher).join(models.VoucherLink, models.VoucherLink.source_id == models.Voucher.id).where(
        models.VoucherLink.target_id == origin.id, models.VoucherLink.relation_type == RELATION, models.Voucher.status == 'draft'))
    if old: return old
    from .routers.vouchers import _next_voucher_no
    today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
    voucher = models.Voucher(voucher_no=_next_voucher_no(db, today), voucher_date=today, status='draft',
        note=f'更正调整 {origin.voucher_no}：{reason.strip()}', customer_id=origin.customer_id, total_debit=0, total_credit=0)
    db.add(voucher); db.flush()
    db.add(models.VoucherLink(source_id=voucher.id, target_id=origin.id, relation_type=RELATION, note=reason.strip()))
    db.add(models.OperationLog(action_type='voucher',action='创建更正调整草稿',operator=user.username,entity_id=str(voucher.id),
        method='POST',path=f'/api/vouchers/{origin.id}/correction-draft',summary=f'原凭证#{origin.id}；差额调整；'+reason.strip(),status_code=201))
    db.flush(); return voucher


def stamp(db, voucher):
    origin = origin_for(db, voucher)
    if not origin: return ''
    def data(v):
        attachments=[]
        for a in db.scalars(select(models.Attachment).where(models.Attachment.voucher_id == v.id)):
            path=Path(a.stored_path)
            if not path.is_file(): raise HTTPException(409, '更正依据附件缺失，请恢复后重新核对')
            attachments.append((a.id,a.kind,hashlib.sha256(path.read_bytes()).hexdigest()))
        return [v.id,v.voucher_no,str(v.voucher_date),v.note,v.customer_id,v.required_attachment_kinds,
            [(e.account_id,e.sub_account,format(Decimal(e.debit),'.2f'),format(Decimal(e.credit),'.2f'),e.summary) for e in v.entries],attachments]
    # Existing source checks retain refund dependencies, monthly allocation and raw bill verification.
    from .transaction_service import ensure_postable
    ensure_postable(db, origin)
    from .transaction_config import company
    c=company(db)
    return hashlib.sha256(json.dumps([data(origin),data(voucher),str(c.large_voucher_threshold)],ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def capture(db,voucher,user):
    if not origin_for(db,voucher): return
    db.add(models.OperationLog(action_type='voucher',action='更正审批依据',operator=user.username,entity_id=str(voucher.id),
        method='POST',path=f'/api/vouchers/{voucher.id}/submit',summary=stamp(db,voucher),status_code=200))
    db.flush()


def guard(db,voucher):
    if not origin_for(db,voucher): return
    if not voucher.entries or not voucher.total_debit or voucher.total_debit != voucher.total_credit:
        raise HTTPException(409,'请填写本次差额调整的平衡分录，不能直接复制原单金额再次入账')
    from .transaction_review import sources
    from .transaction_config import checked
    original=origin_for(db,voucher)
    for row in sources(db,original):
        funds=checked(db,row.connection_id).settings_json.get('funds_account_id')
        delta=sum((Decimal(e.debit)-Decimal(e.credit) for e in voucher.entries if e.account_id==funds),Decimal(0))
        if delta:raise HTTPException(409,'更正调整不能另记原流水资金；实际新增收付须使用对应真实流水及原单依据')
    current=stamp(db,voucher)
    if voucher.workflow_instance_id:
        saved=db.scalar(select(models.OperationLog).where(models.OperationLog.entity_id==str(voucher.id),
            models.OperationLog.action=='更正审批依据').order_by(models.OperationLog.id.desc()))
        if not saved or saved.summary != current: raise HTTPException(409,'更正分录、原单或附件在提交后变化，请撤回并重新提交审核')
