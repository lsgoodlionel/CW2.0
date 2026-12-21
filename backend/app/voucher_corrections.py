"""已入账凭证的差额调整草稿；原凭证、交易和旧审批保持不变。"""
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from sqlalchemy import or_, select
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
    from .voucher_revision import REPLACEMENT
    return bool(db.scalar(select(models.VoucherLink.id).where(models.VoucherLink.target_id==voucher_id,
        models.VoucherLink.relation_type.in_((RELATION, REPLACEMENT))).limit(1)))


def create(db, origin, user, reason, confirmed):
    if not auth_svc.user_has(user, 'voucher', 'create') or not auth_svc.user_has(user, 'voucher', 'edit'):
        raise HTTPException(403, '创建更正草稿需要本企业凭证创建和编辑权限')
    if not confirmed or len(reason.strip()) < 8: raise HTTPException(422, '请确认差额调整方式并填写至少8字更正原因')
    from .transaction_service import lock
    lock(db)
    db.scalar(select(models.Tenant).where(models.Tenant.id == origin.tenant_id).with_for_update())
    origin = db.scalar(select(models.Voucher).where(models.Voucher.id == origin.id).with_for_update().execution_options(populate_existing=True))
    if origin.status != 'posted': raise HTTPException(409, '未入账凭证请先撤回并更正，不创建已入账调整')
    from .voucher_revision import KIND as REVISION_KIND
    if db.scalar(select(models.WorkflowInstance.id).where(
        models.WorkflowInstance.biz_id == origin.id, models.WorkflowInstance.biz_type == REVISION_KIND,
        models.WorkflowInstance.status == 'pending',
    ).limit(1)) is not None:
        raise HTTPException(409, '原凭证已有统一更正申请，请在审批中心处理')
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



DISCARD_ACTION = '作废空白更正调整草稿'


def empty_adjustment_link(db, voucher):
    from .intake_guard import IntakePostingReview
    from .intake_models import IntakeDocument
    from .transaction_models import ExternalTransaction, TransactionDocument

    if (voucher.status != 'draft' or voucher.entries or voucher.attachments
        or voucher.total_debit or voucher.total_credit or voucher.workflow_instance_id):
        return None
    links = list(db.scalars(select(models.VoucherLink).where(
        or_(models.VoucherLink.source_id == voucher.id, models.VoucherLink.target_id == voucher.id),
    )))
    if len(links) != 1 or links[0].source_id != voucher.id or links[0].relation_type != RELATION:
        return None
    used = (
        select(models.WorkflowInstance.id).where(models.WorkflowInstance.biz_id == voucher.id,
            models.WorkflowInstance.biz_type.in_(('voucher', 'transaction_review', 'voucher_counterparty'))),
        select(ExternalTransaction.id).where(ExternalTransaction.voucher_id == voucher.id),
        select(IntakeDocument.id).where(IntakeDocument.voucher_id == voucher.id),
        select(IntakePostingReview.id).where(IntakePostingReview.voucher_id == voucher.id),
        select(models.ExpenseClaim.id).where(models.ExpenseClaim.voucher_id == voucher.id),
        select(models.ContractVoucherLink.id).where(models.ContractVoucherLink.voucher_id == voucher.id),
        select(TransactionDocument.id).where(TransactionDocument.business_ref == str(voucher.id),
            TransactionDocument.kind == 'subscription_revenue'),
    )
    return None if any(db.scalar(stmt.limit(1)) is not None for stmt in used) else links[0]


def discard_empty(db, voucher, actor):
    """Clear an unused legacy adjustment, retaining a searchable audit event on its origin."""
    from .transaction_service import lock

    lock(db)
    db.scalar(select(models.Tenant.id).where(models.Tenant.id == voucher.tenant_id).with_for_update())
    current = db.scalar(select(models.Voucher).where(
        models.Voucher.id == voucher.id, models.Voucher.tenant_id == voucher.tenant_id,
    ).with_for_update().execution_options(populate_existing=True))
    if not current:
        raise HTTPException(404, '凭证不存在')
    link = empty_adjustment_link(db, current)
    if not link:
        raise HTTPException(409, '只允许作废没有分录、附件、审批或其他关联的空白更正草稿，原凭证仍受保护')
    origin = origin_for(db, current)
    db.add(models.OperationLog(action_type='voucher', action=DISCARD_ACTION,
        operator=actor.username if actor else '', entity_id=str(origin.id), method='DELETE',
        path=f'/api/vouchers/{current.id}', status_code=204,
        summary=f'{current.voucher_no} 未填分录；原凭证 {origin.voucher_no}；创建原因：{link.note}'))
    db.delete(link)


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


COUNTERPARTY_CHANGE = 'voucher_counterparty'


def submit_counterparty(db, voucher, user, customer_id, reason):
    """Start a separate approval on the original voucher number."""
    from . import schemas, voucher_approval, workflow_svc
    from .transaction_review import employee_for
    from .transaction_service import lock

    if not auth_svc.user_has(user, 'voucher', 'edit'):
        raise HTTPException(403, '需要凭证编辑权限')
    lock(db)
    original = db.scalar(select(models.Voucher).where(
        models.Voucher.id == voucher.id, models.Voucher.tenant_id == voucher.tenant_id
    ).with_for_update().execution_options(populate_existing=True))
    customer = tenant_get(db, models.Customer, customer_id)
    if not original or original.status != 'posted':
        raise HTTPException(409, '仅已入账凭证可申请更正往来单位')
    if not customer or customer.tenant_id != original.tenant_id or not customer.is_active:
        raise HTTPException(422, '请选择本企业有效的往来单位')
    if original.customer_id == customer.id or len(reason.strip()) < 8:
        raise HTTPException(422, '请选择不同往来单位并填写至少8字原因')
    from .voucher_revision import KIND as REVISION_KIND, latest
    if latest(db, original.id):
        raise HTTPException(409, '请使用原凭证的统一更正入口')
    pending = db.scalar(select(models.WorkflowInstance.id).where(
        models.WorkflowInstance.biz_type.in_((COUNTERPARTY_CHANGE, REVISION_KIND)),
        models.WorkflowInstance.biz_id == original.id,
        models.WorkflowInstance.status == 'pending',
    ).limit(1))
    if pending is not None:
        raise HTTPException(409, '此凭证已有待审批的往来单位更正')
    definition = voucher_approval.definition(db, original)
    employee = employee_for(db, user)
    applicant = employee.id if employee else None
    if any(not workflow_svc.resolve_approver(db, step, applicant) for step in definition.steps):
        raise HTTPException(409, '审批人员尚未配置，请检查企业人员与审批设置')
    previous = tenant_get(db, models.Customer, original.customer_id) if original.customer_id else None
    instance = workflow_svc.create_instance(db, schemas.InstanceSubmit(
        definition_id=definition.id, biz_type=COUNTERPARTY_CHANGE, biz_id=original.id,
        title=f'{original.voucher_no} · 往来单位更正', applicant_employee_id=applicant,
    ), definition)
    instance.counterparty_change = {
        'old_id': original.customer_id, 'old_name': previous.name if previous else '未填写',
        'new_id': customer.id, 'new_name': customer.name, 'reason': reason.strip(),
    }
    db.flush()
    return instance


def apply_counterparty(db, instance):
    change = instance.counterparty_change
    voucher = db.scalar(select(models.Voucher).where(
        models.Voucher.id == instance.biz_id, models.Voucher.tenant_id == instance.tenant_id,
    ).with_for_update().execution_options(populate_existing=True))
    if not change or not voucher or voucher.status != 'posted' or voucher.customer_id != change['old_id']:
        raise HTTPException(409, '原凭证往来单位或状态已变化，请重新核对')
    customer = db.scalar(select(models.Customer).where(
        models.Customer.id == change['new_id'], models.Customer.tenant_id == instance.tenant_id,
    ).with_for_update().execution_options(populate_existing=True))
    if not customer or not customer.is_active or customer.name != change['new_name']:
        raise HTTPException(409, '拟更正的往来单位已变化，请重新核对')
    from .transaction_review import sources
    from .transaction_service import fingerprint

    rows = sources(db, voucher)
    prior_stamp = None
    if rows and all(row.reviewed_at and row.voucher_fingerprint for row in rows):
        try:
            prior_stamp = fingerprint(db, voucher)
        except HTTPException:
            pass  # A counterparty approval cannot revalidate changed source evidence.
    voucher.customer_id = customer.id
    if prior_stamp and all(row.voucher_fingerprint == prior_stamp for row in rows):
        new_stamp = fingerprint(db, voucher)
        for row in rows:
            row.voucher_fingerprint = new_stamp
        instance.counterparty_change = {
            **change, 'previous_source_fingerprint': prior_stamp, 'source_fingerprint': new_stamp,
        }
