"""凭证入账流转：预设财务审核、大额授权；明示同意后才复用来源核对。"""
from decimal import Decimal
from sqlalchemy import select
from fastapi import HTTPException
from . import models, schemas, workflow_svc, auth_svc, company_staff
from .tenant import tenant_get, get_current_tenant

PRESET = '系统预设凭证入账控制：责任岗位自动匹配，同人复用须本人明示同意'


def ensure_defaults(db):
    db.scalar(select(models.Tenant).where(models.Tenant.id==get_current_tenant()).with_for_update())
    changed=0
    for kind,name,steps in (
        ('voucher','凭证入账财务审核（系统预设）',[('原件、分录及入账授权','finance')]),
        ('voucher_large','大额凭证分级授权（系统预设）',[('原件、分录及入账授权','finance'),('大额事项管理授权','voucher_authority')]),
    ):
        if db.scalar(select(models.WorkflowDefinition.id).where(models.WorkflowDefinition.biz_type==kind).limit(1)):continue
        d=models.WorkflowDefinition(name=name,biz_type=kind,is_active=True,note=PRESET)
        d.steps=[models.WorkflowStep(step_no=i,name=title,approver_type=role) for i,(title,role) in enumerate(steps,1)]
        db.add(d);changed+=1
    db.flush();return changed


def resolve(db,kind):
    from .transaction_review import candidates,reviewer_permissions
    if kind=='finance':
        valid={p['id'] for p in candidates(db)}
        company=db.scalar(select(models.CompanyInfo).order_by(models.CompanyInfo.id))
        if not company:return None
        for role in ('accountant','auditor'):
            employee=company_staff.resolve(db,company,role)
            if employee and employee.id in valid:return employee.id
        return None  # 不按姓名/首条人员猜定审批人。
    from .config import is_saas
    for employee in db.scalars(select(models.Employee).where(models.Employee.status=='active').order_by(models.Employee.id)):
        roles={employee.role_type}|{p.role_type for p in employee.positions}
        if not roles & {'management','shareholder'}:continue
        q=select(models.User,models.TenantMembership).join(models.TenantMembership,
            (models.TenantMembership.user_id==models.User.id)&(models.TenantMembership.tenant_id==get_current_tenant()),isouter=not is_saas()).where(models.User.is_active.is_(True))
        for user,member in db.execute(q):
            if auth_svc.platform_operator(user) or (member and not member.is_active) or (is_saas() and not member):continue
            bound=member.employee_id if member and member.employee_id is not None else user.employee_id
            if bound==employee.id and ((member and member.is_tenant_admin) or reviewer_permissions(user)):return employee.id
    return None


def definition(db,voucher):
    def active(kind):
        definitions=list(db.scalars(select(models.WorkflowDefinition).where(models.WorkflowDefinition.biz_type==kind,models.WorkflowDefinition.is_active.is_(True)).order_by(models.WorkflowDefinition.id)))
        return next((d for d in definitions if d.note!=PRESET),definitions[0] if definitions else None)
    regular=active('voucher')
    if not regular or not regular.steps:raise HTTPException(409,'凭证入账预设流程已被停用或清空，请在审批管理→流程设计启用；系统不会覆盖企业停用设置')
    company=db.scalar(select(models.CompanyInfo).order_by(models.CompanyInfo.id))
    threshold=Decimal(str(company.large_voucher_threshold or 0)) if company else Decimal(0)
    pristine=regular.note==PRESET and len(regular.steps)==1 and regular.steps[0].approver_type=='finance'
    if pristine and threshold>0 and abs(voucher.total_debit)>=threshold:
        large=active('voucher_large')
        if not large or not large.steps:raise HTTPException(409,'已达到大额审批阈值，请启用大额凭证分级授权流程')
        return large
    return regular


def preview(db,voucher,user):
    from .transaction_review import sources,employee_for,reviewer_permissions
    rows=sources(db,voucher);employee=employee_for(db,user)
    try:d=definition(db,voucher)
    except HTTPException:d=None
    first=d.steps[0] if d and d.steps else None
    target=workflow_svc.resolve_approver(db,first,None) if first else resolve(db,'finance')
    default_finance=not d or (d.note==PRESET and first and first.approver_type=='finance')
    matching=bool(rows and employee and target==employee.id and reviewer_permissions(user) and default_finance)
    reuse=bool(matching
        and all(r.reviewed_at and r.reviewer_id==user.id for r in rows))
    approver=tenant_get(db,models.Employee,target) if target else None
    return dict(can_confirm_posting=reuse,can_confirm_posting_on_review=matching,approver_name=approver.name if approver else '待补有效任职与账号',status='posted' if voucher.status=='posted' else 'pending_approval' if voucher.workflow_instance_id else 'draft',definition_name=d.name if d else '按企业人员与审批自动匹配预设',
        explanation='来源核对检查原账单、分录、税额和归期；入账审核确认是否准予入账。预设同一财务审核人可在明确同意入账时复用本次核对，其他人员/大额授权/企业自定义步骤仍须办理。历史“不自动过账”核对不会被追认为入账同意。')


def continue_entry(db,voucher,user,confirmed_posting=False,expected_fingerprint=None):
    from . import transaction_service as tx
    from .intake_guard import ensure_postable
    from .transaction_review import sources,employee_for
    tx.lock(db);db.scalar(select(models.Tenant).where(models.Tenant.id==voucher.tenant_id).with_for_update())
    voucher=db.scalar(select(models.Voucher).where(models.Voucher.id==voucher.id).with_for_update().execution_options(populate_existing=True))
    if voucher.status=='posted':return dict(status='posted',existing=True,message='凭证已入账，不重复处理',voucher_id=voucher.id)
    if voucher.status!='draft':raise HTTPException(409,'仅草稿凭证可以继续入账流程')
    ensure_postable(db,voucher)
    rows=sources(db,voucher)
    if expected_fingerprint is not None and rows and tx.fingerprint(db,voucher)!=expected_fingerprint:raise HTTPException(409,'凭证或原件已变化，请刷新后重新核对')
    source_id=db.scalar(select(models.WorkflowInstance.id).where(models.WorkflowInstance.biz_type=='transaction_review',models.WorkflowInstance.biz_id==voucher.id,models.WorkflowInstance.status=='approved').order_by(models.WorkflowInstance.id.desc()).limit(1))
    basis=f'来源核对单#{source_id}' if source_id else '历史有效来源核对'
    reuse_comment=f'{basis}；指纹{tx.fingerprint(db,voucher)[:12]}；本人已核当前原件/分录并明确同意财务入账，复用核对，不替代后续授权' if rows else ''
    if voucher.workflow_instance_id:
        old=tenant_get(db,models.WorkflowInstance,voucher.workflow_instance_id)
        if old and old.status=='pending':
            d=definition(db,voucher)
            if d.id!=old.definition_id:raise HTTPException(409,'审批模板或金额阈值已变化，请撤销旧审批并按最新规则重新提交')
            task=db.scalar(select(models.WorkflowTask).where(models.WorkflowTask.instance_id==old.id,models.WorkflowTask.step_no==d.steps[0].step_no))
            if confirmed_posting and task and task.result=='pending' and preview(db,voucher,user)['can_confirm_posting']:
                workflow_svc.act(db,task,True,reuse_comment)
                if old.status=='approved':
                    ensure_postable(db,voucher);voucher.status='posted'
                    from .routers.expense import sync_claim_for_voucher
                    sync_claim_for_voucher(db,voucher)
                db.add(models.OperationLog(action_type='voucher',action='继续财务入账审核',operator=user.username,entity_id=voucher.id,method='POST',path=f'/api/vouchers/{voucher.id}/transaction-review/continue',summary='明确同意入账，复用有效核对；保留其他步骤',status_code=200))
                db.flush()
            return dict(status='posted' if voucher.status=='posted' else 'pending_approval',existing=True,message='已完成财务入账，凭证已入账' if voucher.status=='posted' else '已在入账审批中，其他审核或大额授权请处理现有待办',voucher_id=voucher.id,instance_id=old.id)
        raise HTTPException(409,'凭证已有审批历史，请按撤回或调整流程处理')
    ensure_defaults(db);d=definition(db,voucher)
    employee=employee_for(db,user)
    targets=[workflow_svc.resolve_approver(db,s,employee.id if employee else None) for s in d.steps]
    if any(not ident or not tenant_get(db,models.Employee,ident) or tenant_get(db,models.Employee,ident).status!='active' for ident in targets):
        raise HTTPException(409,'预设流程已具备，但审批人员尚未匹配：请在企业信息→人员与审批设置会计主管/审核，并绑定有效账号；大额流程另需有审批权限的管理层/股东')
    reusable=confirmed_posting and preview(db,voucher,user)['can_confirm_posting']
    inst=workflow_svc.create_instance(db,schemas.InstanceSubmit(definition_id=d.id,biz_type='voucher',biz_id=voucher.id,
        title=f'{voucher.voucher_no} 入账审核 · {voucher.note}'[:200],applicant_employee_id=employee.id if employee else None),d)
    voucher.workflow_instance_id=inst.id
    if reusable:
        task=db.scalar(select(models.WorkflowTask).where(models.WorkflowTask.instance_id==inst.id,models.WorkflowTask.step_no==d.steps[0].step_no))
        workflow_svc.act(db,task,True,reuse_comment)
        if inst.status=='approved':
            ensure_postable(db,voucher);voucher.status='posted'
            from .routers.expense import sync_claim_for_voucher
            sync_claim_for_voucher(db,voucher)
    posted=voucher.status=='posted'
    action = '提交入账审批'
    operation = 'submit'
    if rows:
        action = '核对后连续入账' if posted else '核对后提交入账审批'
        operation = 'transaction-review/continue'
    db.add(models.OperationLog(action_type='voucher',action=action,method='POST',path=f'/api/vouchers/{voucher.id}/{operation}',entity_id=voucher.id,operator=user.username,
        summary='明确入账同意且预设同一审核人，复用来源核对' if reusable else '仅提交入账审核；未自动过账',status_code=200))
    db.flush()
    return dict(status='posted' if posted else 'pending_approval',existing=False,voucher_id=voucher.id,instance_id=inst.id,
        message='本次来源核对与财务入账审核已连续完成，凭证已入账' if posted else '已提交入账审批，待指定人员完成审核')
