"""交易来源核对待办；独立于业务审批，核对通过不自动过账。"""
from sqlalchemy import select
from fastapi import HTTPException
from . import models, auth_svc, company_staff, transaction_service as svc
from .tenant import tenant_get, get_current_tenant
from .transaction_models import ExternalTransaction
from .config import is_saas

BIZ = 'transaction_review'


def reviewer_permissions(user):
    return all(auth_svc.user_has(user,module,action) for module,action in (
        ('voucher','view'),('approval','view'),('approval','approve')))


def sources(db, voucher):
    return list(db.scalars(select(ExternalTransaction).where(
        ExternalTransaction.tenant_id==voucher.tenant_id, ExternalTransaction.voucher_id==voucher.id)
        .order_by(ExternalTransaction.occurred_at, ExternalTransaction.id)))


def employee_for(db, user):
    if not user or auth_svc.platform_operator(user):return None
    member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.tenant_id==get_current_tenant(),
        models.TenantMembership.user_id==user.id, models.TenantMembership.is_active.is_(True)))
    if is_saas() and not member:return None
    ident=member.employee_id if member and member.employee_id is not None else user.employee_id
    emp=tenant_get(db,models.Employee,ident) if ident else None
    return emp if emp and emp.status=='active' else None


def candidates(db):
    out=[]
    query=select(models.User,models.TenantMembership).join(models.TenantMembership,
        (models.TenantMembership.user_id==models.User.id)&(models.TenantMembership.tenant_id==get_current_tenant()),isouter=not is_saas()).where(models.User.is_active.is_(True))
    if is_saas():query=query.where(models.TenantMembership.is_active.is_(True),models.User.is_super_admin.is_(False))
    users=db.execute(query).all()
    for emp in company_staff.candidates(db):
        if not company_staff.titles(emp)&company_staff.TITLES['auditor']:continue
        if any('出纳' in title for title in company_staff.titles(emp)):continue
        for user,member in users:
            if member and not member.is_active:continue
            bound=member.employee_id if member and member.employee_id is not None else user.employee_id
            if bound==emp.id and ((member and member.is_tenant_admin) or reviewer_permissions(user)):
                out.append(dict(id=emp.id,name=emp.name));break
    return out


def pending(db, voucher_id):
    return db.scalar(select(models.WorkflowInstance).where(models.WorkflowInstance.biz_type==BIZ,
        models.WorkflowInstance.biz_id==voucher_id,models.WorkflowInstance.status=='pending').order_by(models.WorkflowInstance.id))


def context(db, voucher, user):
    rows=sources(db,voucher)
    if not rows:return dict(is_transaction_voucher=False,transactions=[],issues=[])
    issues=[];stamp=''
    try:stamp=svc.fingerprint(db,voucher)
    except HTTPException as exc:issues.append(str(exc.detail))
    try:svc.ensure_postable(db,voucher);reviewed=True
    except HTTPException:reviewed=False
    for row in rows:
        p=svc.proposal(db,row)
        issues.extend(p.get('review_issues',[]))
        issues.extend(v for v in p.get('issues',[]) if v!='已关联凭证，不再重复生成')
    inst=pending(db,voucher.id)
    task=next((t for t in inst.tasks if t.result=='pending'),None) if inst else None
    emp=employee_for(db,user)
    options=candidates(db)
    company=svc.cfg.company(db)
    selected=next((e.id for role in ('auditor','accountant') if (e:=company_staff.resolve(db,company,role)) and e.id in {v['id'] for v in options}),None)
    assigned=tenant_get(db,models.Employee,task.approver_employee_id) if task and task.approver_employee_id else None
    from .voucher_approval import preview
    from .transaction_customer import state as customer_state
    return dict(customer_resolution=customer_state(db,voucher),entry_processing=preview(db,voucher,user),is_transaction_voucher=True,voucher_id=voucher.id,voucher_no=voucher.voucher_no,voucher_total=str(voucher.total_debit),reviewed=reviewed,
        fingerprint=stamp,issues=list(dict.fromkeys(issues)),review_href=f'/approvals?review_voucher_id={voucher.id}',
        transaction_href=f'/vouchers?transactions=1&review_voucher_id={voucher.id}',
        transactions=[dict(id=r.id,transaction_no=r.transaction_no,kind=r.kind) for r in rows],
        reviewers=options,default_reviewer_id=selected,instance_id=inst.id if inst else None,
        assigned_name=assigned.name if assigned else '',can_request=auth_svc.user_has(user,'voucher','edit'),
        can_decide=bool(task and emp and emp.id==task.approver_employee_id and emp.id in {e['id'] for e in options}
            and reviewer_permissions(user)),
        guidance='来源核对与入账授权可连续处理：仅核对则保留草稿；明确勾选入账同意且符合预设同人财务审核时复用核对，大额授权和企业自定义步骤仍流转给指定人员。显式出纳任职不能兼任本流程稽核。')


def request(db,voucher,user,employee_id=None):
    svc.lock(db);db.scalar(select(models.Tenant).where(models.Tenant.id==voucher.tenant_id).with_for_update())
    voucher=db.scalar(select(models.Voucher).where(models.Voucher.id==voucher.id).with_for_update().execution_options(populate_existing=True))
    if voucher.status!='draft' or voucher.workflow_instance_id:raise HTTPException(409,'仅未提交业务审批的草稿可申请交易来源核对')
    if not sources(db,voucher):raise HTTPException(409,'该凭证没有交易接口来源')
    old=pending(db,voucher.id)
    if old:return dict(instance_id=old.id,existing=True)
    state=context(db,voucher,user);target=employee_id or state['default_reviewer_id']
    if state['reviewed']:return dict(instance_id=None,reviewed=True,existing=True)
    if target not in {e['id'] for e in state['reviewers']}:raise HTTPException(409,'请在企业信息“人员与审批”设定审核/会计主管，并在用户管理绑定本企业有效账号及凭证查看、审批查看和审批审核权限')
    definition=models.WorkflowDefinition(name='交易接口凭证来源核对',biz_type=BIZ,is_active=False)
    definition.steps.append(models.WorkflowStep(step_no=1,name='核对原账单与已保存分录',approver_type='employee',approver_employee_id=target))
    db.add(definition);db.flush()
    applicant=employee_for(db,user)
    inst=models.WorkflowInstance(definition_id=definition.id,biz_type=BIZ,biz_id=voucher.id,
        title=(voucher.voucher_no+' 交易来源核对 · '+voucher.note)[:200],applicant_employee_id=applicant.id if applicant else None,status='pending',current_step_no=1)
    db.add(inst);db.flush()
    db.add(models.WorkflowTask(instance_id=inst.id,step_no=1,step_name='核对原账单与已保存分录',approver_employee_id=target,result='pending'))
    db.add(models.OperationLog(action_type='voucher',action='申请交易来源核对',method='POST',path=f'/api/vouchers/{voucher.id}/transaction-review/request',entity_id=voucher.id,operator=user.username,summary='指定审核人员核对来源；不提交过账',status_code=200))
    db.commit();return dict(instance_id=inst.id,existing=False)


def guard_direct(db,voucher,actor_id,assigned_review_id=None):
    inst=pending(db,voucher.id)
    if not inst:return
    user=db.get(models.User,actor_id);emp=employee_for(db,user)
    task=next((t for t in inst.tasks if t.result=='pending'),None)
    if assigned_review_id!=inst.id or not emp or not task or task.approver_employee_id!=emp.id:
        raise HTTPException(409,'已指派交易来源核对，请由指定人员在审批管理的交易核对页处理')


def decide(db,voucher,user,payload):
    if payload.approved and getattr(payload,'confirmed_posting',False) and not getattr(payload,'continue_after_review',False):raise HTTPException(422,'同意本次入账时须勾选连续办理；仅核对请取消入账同意')
    if not payload.approved and len(payload.comment.strip())<8:raise HTTPException(422,'退回核对须填写至少8字具体原因')
    svc.lock(db);db.scalar(select(models.Tenant).where(models.Tenant.id==voucher.tenant_id).with_for_update())
    voucher=db.scalar(select(models.Voucher).where(models.Voucher.id==voucher.id).with_for_update().execution_options(populate_existing=True))
    inst=tenant_get(db,models.WorkflowInstance,payload.instance_id)
    if not inst or inst.biz_type!=BIZ or inst.biz_id!=voucher.id:raise HTTPException(404,'核对待办不存在')
    task=next((t for t in inst.tasks if t.step_no==1),None);emp=employee_for(db,user)
    if not emp or not task or task.approver_employee_id!=emp.id or emp.id not in {e['id'] for e in candidates(db)} or not reviewer_permissions(user):
        raise HTTPException(403,'只能由当前指派且仍具备本企业审核任职及权限的人员处理')
    if task.result=='approved' and inst.status=='approved':
        try:svc.ensure_postable(db,voucher);valid=True
        except HTTPException:valid=False
        return dict(reviewed=valid,existing=True)
    if task.result!='pending' or inst.status!='pending':raise HTTPException(409,'待办已结束，请刷新')
    if voucher.status!='draft' or voucher.workflow_instance_id:raise HTTPException(409,'凭证已进入业务审批或过账，不再修改来源复核')
    if payload.approved:
        if not payload.fingerprint or svc.fingerprint(db,voucher)!=payload.fingerprint:raise HTTPException(409,'已保存凭证、原件或规则发生变化，请刷新核对页后重新核实')
        from .transaction_customer import confirm_on_review
        confirm_on_review(db,voucher,user,getattr(payload,'confirmed_customer',False),getattr(payload,'customer_stamp',''))
        for row in sources(db,voucher):svc.review(db,row,user.id,confirmed_business=payload.confirmed_sales_treatment,commit=False,assigned_review_id=inst.id)
    from .workflow_svc import act
    act(db,task,payload.approved,payload.comment)
    db.add(models.OperationLog(action_type='voucher',action='交易来源核对通过' if payload.approved else '交易来源核对退回',method='POST',path=f'/api/vouchers/{voucher.id}/transaction-review/decision',entity_id=voucher.id,operator=user.username,summary=payload.comment or '仅来源复核，不自动过账',status_code=200))
    continuation=None
    if payload.approved and getattr(payload,'continue_after_review',False):
        db.flush()
        try:
            with db.begin_nested():
                from .voucher_approval import continue_entry
                continuation=continue_entry(db,voucher,user,getattr(payload,'confirmed_posting',False),svc.fingerprint(db,voucher))
        except HTTPException as exc:continuation=dict(status='needs_attention',message=str(exc.detail),voucher_id=voucher.id)
    db.commit();return dict(reviewed=payload.approved,existing=False,continuation=continuation)
