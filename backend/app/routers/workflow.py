"""审批流程 API:流程定义设计、发起实例、审批待办。"""
from ..voucher_corrections import COUNTERPARTY_CHANGE
from ..voucher_revision import KIND as VOUCHER_REVISION
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, or_, func, delete
from sqlalchemy.orm import Session, selectinload

from ..database import get_db
from ..intake_guard import ensure_postable
from .. import models, schemas, workflow_svc
from ..schemas_read import ApproverCheckOut, WorkflowMetaOut
from ..tenant import tenant_get
from ..auth_mw import current_user

router = APIRouter(prefix="/api/workflow", tags=["workflow"])

APPROVER_TYPES = {
    "employee": "指定员工", "role": "按角色", "department_head": "部门负责人", "any": "任一管理层",
    "finance":"企业会计主管/审核岗","voucher_authority":"企业管理层/股东授权岗",
}
BIZ_TYPES = {"general": "通用", "expense_apply": "费用申请", "expense": "费用报销",
             "contract": "合同", "tax": "税务申报", "voucher": "凭证入账财务审核","voucher_large":"大额凭证分级授权","transaction_review":"交易来源核对",COUNTERPARTY_CHANGE:"凭证往来单位更正",VOUCHER_REVISION:"交易凭证更正"}
STATUS_LABEL = {"pending": "审批中", "approved": "已通过", "rejected": "已驳回", "cancelled": "已撤销"}


def _emp_names(db: Session) -> dict[int, str]:
    return {e.id: e.name for e in db.scalars(select(models.Employee)).all()}


# ---------- 流程定义 ----------
@router.get("/definitions", response_model=list[schemas.WorkflowDefOut])
def list_definitions(biz_type: str | None = None, db: Session = Depends(get_db)):
    stmt = (select(models.WorkflowDefinition)
            .order_by(models.WorkflowDefinition.id)
            .options(selectinload(models.WorkflowDefinition.steps)))
    if biz_type:
        stmt = stmt.where(models.WorkflowDefinition.biz_type == biz_type)
    names = _emp_names(db)
    out = []
    for d in db.scalars(stmt).all():
        item = schemas.WorkflowDefOut.model_validate(d)
        for s, so in zip(d.steps, item.steps):
            so.approver_name = names.get(s.approver_employee_id, "") if s.approver_employee_id else ""
        _definition_context(db, d, item)
        out.append(item)
    return out


def _definition_context(db, definition, item):
    from ..workflow_presets import MARKER
    from ..voucher_approval import PRESET
    instances = list(db.scalars(select(models.WorkflowInstance).where(
        models.WorkflowInstance.definition_id == definition.id,
        models.WorkflowInstance.tenant_id == definition.tenant_id).order_by(models.WorkflowInstance.id)))
    item.instance_ids = [i.id for i in instances]
    item.pending_instances = sum(i.status == 'pending' for i in instances)
    item.source_label = ('按单来源核对记录' if definition.biz_type == 'transaction_review'
        else '系统预设' if definition.note in (MARKER, PRESET) else '企业自定义/历史流程')
    # Only identify an exact system copy, including state/steps/roles; preserve every row and audit reference.
    if item.source_label == '系统预设':
        def signature(d):
            return (d.biz_type, d.note, d.is_active, tuple((s.step_no, s.name, s.approver_type,
                s.approver_employee_id, s.approver_role) for s in d.steps))
        for prior in db.scalars(select(models.WorkflowDefinition).where(
                models.WorkflowDefinition.id < definition.id,
                models.WorkflowDefinition.biz_type == definition.biz_type).order_by(models.WorkflowDefinition.id)):
            if signature(prior) == signature(definition):
                item.redundant_system_of = prior.id
                break


@router.post("/definitions", response_model=schemas.WorkflowDefOut, status_code=201)
def create_definition(payload: schemas.WorkflowDefIn, db: Session = Depends(get_db)):
    if payload.biz_type == 'transaction_review': raise HTTPException(409, '来源核对按凭证生成，请从交易核对页申请')
    d = models.WorkflowDefinition(name=payload.name, biz_type=payload.biz_type,
                                  note=payload.note, is_active=payload.is_active)
    for i, s in enumerate(payload.steps, start=1):
        d.steps.append(models.WorkflowStep(
            step_no=i, name=s.name, approver_type=s.approver_type,
            approver_employee_id=s.approver_employee_id, approver_role=s.approver_role))
    db.add(d)
    db.commit()
    return list_one(d.id, db)


@router.put("/definitions/{def_id}", response_model=schemas.WorkflowDefOut)
def update_definition(def_id: int, payload: schemas.WorkflowDefIn, db: Session = Depends(get_db)):
    d = tenant_get(db, models.WorkflowDefinition, def_id)
    if d is None:
        raise HTTPException(status_code=404, detail="流程不存在")
    if payload.biz_type=='transaction_review':raise HTTPException(409,'不能把共享模板改为按单来源核对记录')
    if d.biz_type=='transaction_review':raise HTTPException(409,'来源核对流程按凭证生成并保留轨迹，请在审批中心处理，不编辑为入账审批模板')
    if d.biz_type in {'voucher','voucher_large'} and db.scalar(select(models.WorkflowInstance.id).where(models.WorkflowInstance.definition_id==d.id,models.WorkflowInstance.status=='pending').limit(1)):
        raise HTTPException(409,'凭证流程存在进行中审批，请先结束/撤销，或新建流程版本，不修改在途审核依据')
    d.name, d.biz_type, d.note, d.is_active = payload.name, payload.biz_type, payload.note, payload.is_active
    d.steps.clear()
    for i, s in enumerate(payload.steps, start=1):
        d.steps.append(models.WorkflowStep(
            step_no=i, name=s.name, approver_type=s.approver_type,
            approver_employee_id=s.approver_employee_id, approver_role=s.approver_role))
    db.commit()
    return list_one(def_id, db)


@router.delete("/definitions/{def_id}", status_code=204)
def delete_definition(def_id: int, db: Session = Depends(get_db)):
    d = tenant_get(db, models.WorkflowDefinition, def_id)
    if d is None:
        raise HTTPException(status_code=404, detail="流程不存在")
    if db.scalar(select(models.WorkflowInstance.id).where(models.WorkflowInstance.definition_id==d.id).limit(1)):
        raise HTTPException(409,'流程已有审批记录，不能删除历史依据；请停用或新建流程版本')
    db.delete(d)
    db.commit()


def list_one(def_id: int, db: Session) -> schemas.WorkflowDefOut:
    d = db.scalar(select(models.WorkflowDefinition)
                  .where(models.WorkflowDefinition.id == def_id)
                  .options(selectinload(models.WorkflowDefinition.steps)))
    names = _emp_names(db)
    item = schemas.WorkflowDefOut.model_validate(d)
    for s, so in zip(d.steps, item.steps):
        so.approver_name = names.get(s.approver_employee_id, "") if s.approver_employee_id else ""
    _definition_context(db, d, item)
    return item


# ---------- 实例 / 审批 ----------
def _instance_out(db: Session, inst: models.WorkflowInstance) -> schemas.InstanceOut:
    names = _emp_names(db)
    item = schemas.InstanceOut.model_validate(inst)
    item.applicant_name = names.get(inst.applicant_employee_id, "") if inst.applicant_employee_id else ""
    for t, to in zip(inst.tasks, item.tasks):
        to.approver_name = names.get(t.approver_employee_id, "") if t.approver_employee_id else ""
    item.steps = _build_step_chain(db, inst, names)
    if inst.biz_type in {"voucher", "voucher_large"} and inst.biz_id:
        from ..intake_guard import pending_order_review
        voucher = tenant_get(db, models.Voucher, inst.biz_id)
        if voucher:
            item.paid_order_review = pending_order_review(db, voucher)
    if inst.biz_type=='voucher' and inst.biz_id:
        from ..voucher_corrections import RELATION,stamp
        item.correction_origin_id=db.scalar(select(models.VoucherLink.target_id).where(
            models.VoucherLink.source_id==inst.biz_id,models.VoucherLink.relation_type==RELATION))
        if item.correction_origin_id and inst.status=='pending':
            voucher=tenant_get(db,models.Voucher,inst.biz_id)
            try:item.correction_fingerprint=stamp(db,voucher)
            except HTTPException as exc:item.correction_review_issue=str(exc.detail)
    return item


def _build_step_chain(db: Session, inst: models.WorkflowInstance,
                      names: dict[int, str]) -> list[schemas.InstanceStepOut]:
    """合并「流程定义的全部步骤」与「实际审批任务」,得到含后续审批人的完整链。"""
    steps = db.scalars(
        select(models.WorkflowStep)
        .where(models.WorkflowStep.definition_id == inst.definition_id)
        .order_by(models.WorkflowStep.step_no)).all()
    # 每一步取最后一条任务(同一步可能被驳回后重来)
    task_by_step: dict[int, models.WorkflowTask] = {}
    for t in sorted(inst.tasks, key=lambda x: x.id):
        task_by_step[t.step_no] = t

    chain: list[schemas.InstanceStepOut] = []
    reached_end = inst.status in ("approved", "rejected", "cancelled")
    for s in steps:
        task = task_by_step.get(s.step_no)
        approver_label = APPROVER_TYPES.get(s.approver_type, s.approver_type)
        if task is not None:
            if task.result == "approved":
                state = "approved"
            elif task.result == "rejected":
                state = "rejected"
            else:
                # 有待办任务:整单已结束(被前面驳回)则视为未进行,否则为当前步
                state = "skipped" if inst.status in ("rejected", "cancelled") else "current"
            approver_name = (names.get(task.approver_employee_id, "")
                             if task.approver_employee_id else "")
            chain.append(schemas.InstanceStepOut(
                step_no=s.step_no, name=s.name or f"第{s.step_no}步",
                approver_type=s.approver_type,
                approver_name=approver_name or f"({approver_label})",
                state=state, comment=task.comment, acted_at=task.acted_at,
                is_current=(state == "current")))
        else:
            # 尚未生成任务的后续步骤:预计审批人 + 待审批/未进行
            expect_id = workflow_svc.resolve_approver(db, s, inst.applicant_employee_id)
            expect_name = names.get(expect_id, "") if expect_id else ""
            state = "skipped" if reached_end else "upcoming"
            chain.append(schemas.InstanceStepOut(
                step_no=s.step_no, name=s.name or f"第{s.step_no}步",
                approver_type=s.approver_type,
                approver_name=(f"{expect_name}(预计)" if expect_name
                               else f"预计:{approver_label}"),
                state=state))
    return chain


@router.post("/instances", response_model=schemas.InstanceOut, status_code=201)
def submit_instance(payload: schemas.InstanceSubmit, db: Session = Depends(get_db)):
    if payload.biz_type in {'voucher', 'voucher_large', 'transaction_review', COUNTERPARTY_CHANGE, VOUCHER_REVISION}:raise HTTPException(409,'请由原凭证的对应入口发起审批')
    d = db.scalar(select(models.WorkflowDefinition)
                  .where(models.WorkflowDefinition.id == payload.definition_id)
                  .options(selectinload(models.WorkflowDefinition.steps)))
    if d is None:
        raise HTTPException(status_code=400, detail="流程定义不存在")
    if d.biz_type in {'voucher', 'voucher_large', 'transaction_review', COUNTERPARTY_CHANGE, VOUCHER_REVISION}:
        raise HTTPException(409, "请由原凭证的对应入口发起审批")
    if not d.steps:
        raise HTTPException(status_code=400, detail="流程未配置步骤")
    inst = workflow_svc.create_instance(db, payload, d)
    db.commit()
    return get_instance(inst.id, db)


@router.get("/instances", response_model=list[schemas.InstanceOut])
def list_instances(
    biz_type: str | None = None, status: str | None = None,
    biz_id: int | None = None, db: Session = Depends(get_db),
    definition_id: int | None = None,
):
    stmt = (select(models.WorkflowInstance).order_by(models.WorkflowInstance.id.desc())
            .options(selectinload(models.WorkflowInstance.tasks)))
    if definition_id is not None:
        definition = tenant_get(db, models.WorkflowDefinition, definition_id)
        if definition is None:
            raise HTTPException(404, "流程定义不存在")
        stmt = stmt.where(models.WorkflowInstance.definition_id == definition.id,
                          models.WorkflowInstance.tenant_id == definition.tenant_id)
    if biz_type:
        stmt = stmt.where(models.WorkflowInstance.biz_type == biz_type)
    if status:
        stmt = stmt.where(models.WorkflowInstance.status == status)
    if biz_id is not None:
        stmt = stmt.where(models.WorkflowInstance.biz_id == biz_id)
    return [_instance_out(db, i) for i in db.scalars(stmt).all()]


@router.get("/instances/{inst_id}", response_model=schemas.InstanceOut)
def get_instance(inst_id: int, db: Session = Depends(get_db)):
    inst = db.scalar(select(models.WorkflowInstance)
                     .where(models.WorkflowInstance.id == inst_id)
                     .options(selectinload(models.WorkflowInstance.tasks)))
    if inst is None:
        raise HTTPException(status_code=404, detail="流程实例不存在")
    return _instance_out(db, inst)


@router.get("/my-tasks", response_model=list[schemas.InstanceOut])
def my_tasks(employee_id: int = Query(...), pending: bool = True, db: Session = Depends(get_db)):
    """某员工的待办(待其审批的实例)。"""
    tq = select(models.WorkflowTask.instance_id).where(
        models.WorkflowTask.approver_employee_id == employee_id)
    if pending:
        tq = tq.where(models.WorkflowTask.result == "pending")
    inst_ids = set(db.scalars(tq).all())
    if not inst_ids:
        return []
    stmt = (select(models.WorkflowInstance)
            .where(models.WorkflowInstance.id.in_(inst_ids),
                   models.WorkflowInstance.status == "pending")
            .order_by(models.WorkflowInstance.id.desc())
            .options(selectinload(models.WorkflowInstance.tasks)))
    return [_instance_out(db, i) for i in db.scalars(stmt).all()]


@router.post("/tasks/{task_id}/approve", response_model=schemas.InstanceOut)
def approve_task(task_id: int, payload: schemas.TaskAction, db: Session = Depends(get_db),user=Depends(current_user)):
    return _act(task_id, True, payload.comment, db, user, payload.confirmed_correction,
                payload.correction_fingerprint, confirmed_paid_order=payload.confirmed_paid_order)


@router.post("/tasks/{task_id}/reject", response_model=schemas.InstanceOut)
def reject_task(task_id: int, payload: schemas.TaskAction, db: Session = Depends(get_db),user=Depends(current_user)):
    return _act(task_id, False, payload.comment, db,user)


def _act(task_id: int, approve: bool, comment: str, db: Session,user=None,confirmed_correction=False,correction_fingerprint="", *, confirmed_paid_order=False) -> schemas.InstanceOut:
    task = db.scalar(select(models.WorkflowTask).where(
        models.WorkflowTask.id == task_id).with_for_update().execution_options(populate_existing=True))
    if task is None:
        raise HTTPException(status_code=404, detail="待办不存在")
    if task.result != "pending":
        raise HTTPException(status_code=409, detail="该待办已处理")
    inst = db.scalar(select(models.WorkflowInstance).where(
        models.WorkflowInstance.id == task.instance_id
    ).with_for_update().execution_options(populate_existing=True))
    if inst is None or inst.status != 'pending':
        raise HTTPException(409, '该审批已结束或撤销')
    if inst and inst.biz_type=='transaction_review':raise HTTPException(409,'请打开本单交易核对页核原账单及分录后处理，不从通用通过按钮跳过核对')
    if inst and inst.biz_type not in {'voucher',COUNTERPARTY_CHANGE,VOUCHER_REVISION}:
        from ..workflow_presets import MARKER
        definition=tenant_get(db,models.WorkflowDefinition,inst.definition_id)
        if definition and definition.note==MARKER:
            from ..transaction_review import employee_for
            employee=employee_for(db,user) if isinstance(user,models.User) else None
            if not employee or employee.id!=task.approver_employee_id:raise HTTPException(403,'系统预设审批须由当前账号实际绑定的指定人员处理')
    if inst and inst.biz_type in {'voucher',COUNTERPARTY_CHANGE,VOUCHER_REVISION}:
        from ..transaction_review import employee_for,reviewer_permissions,candidates
        employee=employee_for(db,user)
        if not employee or employee.id!=task.approver_employee_id or not reviewer_permissions(user):raise HTTPException(403,'凭证入账审批须由当前登录账号实际绑定的指定人员处理')
        from ..voucher_approval import definition
        voucher=tenant_get(db,models.Voucher,inst.biz_id)
        if inst.biz_type == VOUCHER_REVISION:
            from ..voucher_revision import definition as revision_definition
            flow = revision_definition(db, inst.counterparty_change)
        else:
            flow = definition(db, voucher) if voucher else None
        if not voucher or not flow or flow.id != inst.definition_id:
            raise HTTPException(409,'凭证审批规则或阈值已变化，请撤销后按最新规则重新提交')
        if approve and inst.biz_type == VOUCHER_REVISION and (
            not confirmed_correction or len(comment.strip()) < 8 or
            correction_fingerprint != inst.counterparty_change['fingerprint']
        ):
            raise HTTPException(422, '请核对更正明细和归期，勾选确认并填写审核依据')
        step=db.scalar(select(models.WorkflowStep).where(models.WorkflowStep.definition_id==inst.definition_id,models.WorkflowStep.step_no==task.step_no))
        if step and step.approver_type=='finance' and employee.id not in {p['id'] for p in candidates(db)}:raise HTTPException(403,'当前人员已不具备有效财务审核任职')
        if step and step.approver_type=='voucher_authority' and not ({employee.role_type}|{p.role_type for p in employee.positions}) & {'management','shareholder'}:raise HTTPException(403,'当前人员已不具备管理层/股东授权任职')
    if approve and inst and inst.biz_type in {"voucher", "voucher_large"} and inst.biz_id:
        from ..intake_guard import pending_order_review
        v = tenant_get(db, models.Voucher, inst.biz_id)
        if v and pending_order_review(db, v):
            if not confirmed_paid_order or not comment.strip():
                raise HTTPException(422, "请确认已核对电商订单付款人、用途和归属，并填写核对依据")
            comment = "已核对电商订单付款人、用途与结算归属：" + comment.strip()
    if approve and inst and inst.biz_type=='voucher' and inst.biz_id:
        from ..voucher_corrections import origin_for,stamp,guard
        v=tenant_get(db,models.Voucher,inst.biz_id)
        if v and origin_for(db,v):
            if not confirmed_correction or len(comment.strip())<8:raise HTTPException(422,'更正审核须明确确认已核原单、差额及归期，并填写至少8字审核依据')
            if not correction_fingerprint or correction_fingerprint!=stamp(db,v):raise HTTPException(409,'更正核对依据已变化，请刷新并重新核对')
            guard(db,v)
    workflow_svc.act(db, task, approve, comment)
    inst = tenant_get(db, models.WorkflowInstance, task.instance_id)
    try:
        if inst is not None and inst.status == "approved":
            _on_approved(db, inst, user)
        elif inst is not None and inst.status == "rejected":
            _revert_biz(db, inst)
        db.commit()
    except Exception:
        db.rollback()
        for path in db.info.pop('voucher_revision_new_files', []):
            path.unlink(missing_ok=True)
        raise
    db.info.pop('voucher_revision_new_files', None)
    return get_instance(task.instance_id, db)


def _on_approved(db: Session, inst: models.WorkflowInstance, actor=None) -> None:
    """审批通过后使关联业务单据生效。"""
    if not inst.biz_id:
        return
    if inst.biz_type == VOUCHER_REVISION:
        from ..voucher_revision import apply
        apply(db, inst, actor)
    elif inst.biz_type == COUNTERPARTY_CHANGE:
        from ..voucher_corrections import apply_counterparty
        apply_counterparty(db, inst)
    elif inst.biz_type == "contract":
        c = tenant_get(db, models.Contract, inst.biz_id)
        if c and c.workflow_instance_id == inst.id:
            c.status = "active"
    elif inst.biz_type == "tax":
        f = tenant_get(db, models.TaxFiling, inst.biz_id)
        if f and f.workflow_instance_id == inst.id:
            f.status = "filed"
    elif inst.biz_type == "voucher":
        v = tenant_get(db, models.Voucher, inst.biz_id)
        if v and v.workflow_instance_id == inst.id:
            ensure_postable(db, v)
            v.status = "posted"     # 过账入账,进入报表与账簿
            from .expense import sync_claim_for_voucher
            sync_claim_for_voucher(db, v)


@router.post("/tasks/{task_id}/reassign", response_model=schemas.InstanceOut)
def reassign_task(task_id: int, payload: schemas.TaskReassign, db: Session = Depends(get_db)):
    """改派当前待办处理人:指定员工;不传则按流程步骤配置自动重新匹配。"""
    task = tenant_get(db, models.WorkflowTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="待办不存在")
    inst=tenant_get(db,models.WorkflowInstance,task.instance_id)
    if inst and inst.biz_type in {'transaction_review',COUNTERPARTY_CHANGE,VOUCHER_REVISION}:raise HTTPException(409,'交易核对需要有效财务任职和账号，请撤销后在交易核对页重新指派')
    if task.result != "pending":
        raise HTTPException(status_code=409, detail="仅未处理的待办可改派")
    if payload.employee_id is not None:
        if tenant_get(db, models.Employee, payload.employee_id) is None:
            raise HTTPException(status_code=400, detail="员工不存在")
        task.approver_employee_id = payload.employee_id
    else:
        inst = tenant_get(db, models.WorkflowInstance, task.instance_id)
        step = db.scalar(select(models.WorkflowStep).where(
            models.WorkflowStep.definition_id == inst.definition_id,
            models.WorkflowStep.step_no == task.step_no))
        approver = workflow_svc.resolve_approver(db, step, inst.applicant_employee_id) if step else None
        if not approver:
            raise HTTPException(status_code=400,
                                detail="仍未匹配到审批人,请先在人员管理设置管理层/股东,或直接指定处理人")
        task.approver_employee_id = approver
    db.commit()
    return get_instance(task.instance_id, db)


def _revert_biz(db: Session, inst: models.WorkflowInstance) -> None:
    """撤销/删除流程实例后,把关联的费用申请/报销单退回草稿并解绑,便于改人后重交。"""
    if inst.biz_type == "expense" and inst.biz_id:
        claim = tenant_get(db, models.ExpenseClaim, inst.biz_id)
        if claim and claim.workflow_instance_id == inst.id:
            claim.workflow_instance_id = None
            claim.status = "draft"
    elif inst.biz_type == "expense_apply" and inst.biz_id:
        app = tenant_get(db, models.ExpenseApplication, inst.biz_id)
        if app and app.workflow_instance_id == inst.id:
            app.workflow_instance_id = None
            app.status = "draft"
    elif inst.biz_type == "contract" and inst.biz_id:
        c = tenant_get(db, models.Contract, inst.biz_id)
        if c and c.workflow_instance_id == inst.id:
            c.workflow_instance_id = None   # 保持 draft,待修改后重新提交
    elif inst.biz_type == "tax" and inst.biz_id:
        f = tenant_get(db, models.TaxFiling, inst.biz_id)
        if f and f.workflow_instance_id == inst.id:
            f.workflow_instance_id = None   # 保持 pending
    elif inst.biz_type == "voucher" and inst.biz_id:
        v = tenant_get(db, models.Voucher, inst.biz_id)
        if v and v.workflow_instance_id == inst.id:
            v.workflow_instance_id = None   # 保持 draft,不入账


@router.post("/instances/{inst_id}/cancel", response_model=schemas.InstanceOut)
def cancel_instance(inst_id: int, db: Session = Depends(get_db)):
    """撤销审批:仅进行中(pending)可撤销;关联单据退回草稿以便修改后重新提交。"""
    inst = db.scalar(select(models.WorkflowInstance).where(
        models.WorkflowInstance.id == inst_id
    ).with_for_update().execution_options(populate_existing=True))
    if inst is None:
        raise HTTPException(status_code=404, detail="审批单不存在")
    if inst.status != "pending":
        raise HTTPException(status_code=400, detail="仅进行中的审批可撤销")
    inst.status = "cancelled"
    _revert_biz(db, inst)
    db.commit()
    return get_instance(inst_id, db)


@router.delete("/instances/{inst_id}", status_code=204)
def delete_instance(inst_id: int, db: Session = Depends(get_db)):
    """删除审批实例(连同待办);关联单据解绑退回草稿。用于清理错误发起的流程。"""
    inst = tenant_get(db, models.WorkflowInstance, inst_id)
    if inst is None:
        raise HTTPException(status_code=404, detail="审批单不存在")
    if inst.biz_type in {'transaction_review','voucher',COUNTERPARTY_CHANGE,VOUCHER_REVISION}:raise HTTPException(409,'凭证审批保留审核轨迹，请在凭证编辑页撤回未入账记录，不直接删除')
    _revert_biz(db, inst)
    db.execute(delete(models.WorkflowTask).where(models.WorkflowTask.instance_id == inst_id))
    db.delete(inst)
    db.commit()


@router.get("/presets")
def workflow_presets(db:Session=Depends(get_db)):
    from ..workflow_presets import catalog
    return {"presets":catalog(db)}


@router.get("/meta", response_model=WorkflowMetaOut)
def workflow_meta():
    return {"approver_types": APPROVER_TYPES, "biz_types": BIZ_TYPES, "status": STATUS_LABEL}


@router.get("/approver-check", response_model=ApproverCheckOut)
def approver_check(db: Session = Depends(get_db)):
    """审批人就绪自检:是否有可审批的『管理层/股东』员工、启用流程里哪些步骤解析不到审批人。"""
    approver_count = db.scalar(
        select(func.count(func.distinct(models.EmployeePosition.employee_id)))
        .where(models.EmployeePosition.role_type.in_(workflow_svc.APPROVER_ROLES))) or 0
    names = _emp_names(db)
    defs = db.scalars(
        select(models.WorkflowDefinition)
        .where(models.WorkflowDefinition.is_active.is_(True))
        .order_by(models.WorkflowDefinition.id)
        .options(selectinload(models.WorkflowDefinition.steps))).all()
    problems: list[dict] = []
    for d in defs:
        missing = []
        for s in d.steps:
            approver_id = workflow_svc.resolve_approver(db, s, None)
            if not approver_id or approver_id not in names:
                missing.append({"step_no": s.step_no, "name": s.name or f"第{s.step_no}步",
                                "approver_type": s.approver_type,
                                "approver_type_label": APPROVER_TYPES.get(s.approver_type, s.approver_type)})
        if missing:
            problems.append({"id": d.id, "name": d.name, "biz_type": d.biz_type,
                             "biz_type_label": BIZ_TYPES.get(d.biz_type, d.biz_type),
                             "missing_steps": missing})
    return {"approver_count": approver_count, "has_approver": approver_count > 0,
            "ready": not problems, "problems": problems}
