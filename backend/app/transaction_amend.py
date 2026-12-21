"""未入账交易凭证撤回修改；保留旧审批，不撤销已登记账务。"""
from fastapi import HTTPException
from sqlalchemy import select
from . import models, auth_svc, transaction_service as svc
from .tenant import tenant_get


def state(db, voucher, user):
    from .transaction_review import sources, pending
    rows = sources(db, voucher)
    from .voucher_revision import source, internal, list_staged
    generated = bool(rows or source(db, voucher)[1])
    from .voucher_corrections import empty_adjustment_link, origin_for
    origin = origin_for(db, voucher)
    inst = tenant_get(db, models.WorkflowInstance, voucher.workflow_instance_id) if voucher.workflow_instance_id else None
    can_revise = generated and voucher.status == 'posted' and auth_svc.user_has(user, 'voucher', 'edit') and not internal(db, voucher.id)
    return dict(is_transaction=bool(rows), is_generated=generated, is_correction=bool(origin), origin_id=origin.id if origin else None, status=voucher.status,
        workflow_status=inst.status if inst else None, workflow_id=inst.id if inst else None,
        can_revise=can_revise, staged_files=list_staged(db, voucher.id, user.id) if can_revise else [],
        can_discard_empty=bool(origin and auth_svc.user_has(user, 'voucher', 'delete') and empty_adjustment_link(db, voucher)),
        can_amend=bool((rows or origin) and voucher.status == 'draft' and auth_svc.user_has(user, 'voucher', 'edit')),
        needs_withdrawal=bool(inst or pending(db, voucher.id) or any(r.reviewed_at for r in rows)),
        explanation='未入账凭证可撤回修改，旧来源核对及业务审批保留，保存后重新核对和提交。'
            if voucher.status == 'draft' else '已入账凭证可在原凭证编辑拟更正内容并提交审批。涉及记账的变动会保留关联的冲销和更正记录。')


def withdraw(db, voucher, user, reason, confirmed):
    if not auth_svc.user_has(user, 'voucher', 'edit'): raise HTTPException(403, '需要本企业凭证编辑权限')
    if not confirmed or len(reason.strip()) < 8: raise HTTPException(422, '请明确确认撤回修改，并填写至少8字修改原因')
    svc.lock(db)
    db.scalar(select(models.Tenant).where(models.Tenant.id == voucher.tenant_id).with_for_update())
    voucher = db.scalar(select(models.Voucher).where(models.Voucher.id == voucher.id,
        models.Voucher.tenant_id == voucher.tenant_id).with_for_update().execution_options(populate_existing=True))
    from .transaction_review import sources
    rows = sources(db, voucher)
    from .voucher_corrections import origin_for
    if not rows and not origin_for(db,voucher): raise HTTPException(409, '本入口仅办理交易接口凭证或关联更正草稿')
    if voucher.status != 'draft': raise HTTPException(409, '已入账凭证不能撤回覆盖；审批已结束，请通过红字冲销或更正凭证处理')
    instances = list(db.scalars(select(models.WorkflowInstance).where(
        models.WorkflowInstance.biz_type.in_(('transaction_review', 'voucher')),
        models.WorkflowInstance.biz_id == voucher.id)))
    linked = tenant_get(db, models.WorkflowInstance, voucher.workflow_instance_id) if voucher.workflow_instance_id else None
    if linked and (linked.biz_type != 'voucher' or linked.biz_id != voucher.id):
        raise HTTPException(409, '业务审批关联不一致，请先核对审批记录')
    if not linked and not any(r.reviewed_at or r.voucher_fingerprint for r in rows) and not any(i.status == 'pending' for i in instances):
        return dict(existing=True, message='凭证已处于可修改草稿状态', voucher_id=voucher.id)
    from .transaction_review import employee_for
    employee=employee_for(db,user)
    if any(i.status=='pending' and (not employee or i.applicant_employee_id!=employee.id) for i in instances) and not auth_svc.user_has(user,'approval','edit'):
        raise HTTPException(403,'只能撤回本人发起的审批；管理他人待办需要审批管理权限')
    from .transaction_lifecycle import record
    for row in rows:
        record(db, row, 'amend_requested', voucher, user, reason.strip(),
            previous_approval_ids=[i.id for i in instances], note='旧审批结果保留；未完成任务撤销；修改后重新核对入账')
    for inst in instances:
        if inst.status != 'pending': continue
        inst.status = 'cancelled'
        for task in inst.tasks:
            if task.result == 'pending':
                task.result = 'cancelled'; task.comment = '撤回修改：' + reason.strip(); task.acted_at = svc.now()
    db.add(models.OperationLog(action_type='voucher',action='撤回修改',operator=user.username,entity_id=voucher.id,
        method='POST',path=f'/api/vouchers/{voucher.id}/withdraw-for-edit',summary=reason.strip(),status_code=200))
    voucher.workflow_instance_id = None
    for row in rows:
        row.reviewed_at = None; row.reviewer_id = None; row.voucher_fingerprint = ''; row.state = 'draft'
    db.flush()
    return dict(existing=False, message='已撤回为可修改草稿，旧核对和审批留痕保留；保存后重新核对并提交审批', voucher_id=voucher.id)
