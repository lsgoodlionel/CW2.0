"""费用报销 API:申请单 CRUD + 提交审批(复用流程引擎)+ 通过后生成凭证。"""
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Form
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session, selectinload

from ..database import get_db
from ..schemas_read import ActiveWorkflowOut, ExpenseMetaOut
from .. import models, schemas, workflow_svc, subaccounts_svc, attach_svc, approval_doc
from ..intake_guard import IntakePostingReview, _verify_documents
from ..intake_models import IntakeDocument
from ..tenant import tenant_get
from .attachments import read_upload

router = APIRouter(prefix="/api/expense", tags=["expense"])

STATUS_LABEL = {"draft": "草稿", "pending": "审批中", "approved": "已通过",
                "rejected": "已驳回", "voucher_draft": "凭证待复核/过账",
                "paid": "凭证已过账"}


def _claim_no(db: Session, d: date) -> str:
    prefix = f"BX-{d:%Y%m}-"
    n = db.scalar(select(func.count(models.ExpenseClaim.id)).where(
        func.extract("year", models.ExpenseClaim.created_at) == d.year)) or 0
    return f"{prefix}{n + 1:03d}"


def _sync_status(db: Session, claim: models.ExpenseClaim) -> None:
    """以凭证真实状态为准；草稿不可标记为已过账。"""
    if claim.voucher_id:
        voucher = tenant_get(db, models.Voucher, claim.voucher_id)
        claim.status = ("voucher_draft" if voucher and voucher.status == "draft"
                        else "paid" if voucher and voucher.status == "posted"
                        else "voucher_missing")
        return
    if claim.workflow_instance_id:
        inst = tenant_get(db, models.WorkflowInstance, claim.workflow_instance_id)
        if inst:
            claim.status = inst.status  # pending/approved/rejected
    elif claim.status not in ("draft",):
        claim.status = "draft"


def sync_claim_for_voucher(db: Session, voucher: models.Voucher) -> None:
    """凭证过账/退回草稿时同步其报销单的持久状态。"""
    claims = db.scalars(select(models.ExpenseClaim).where(
        models.ExpenseClaim.tenant_id == voucher.tenant_id,
        models.ExpenseClaim.voucher_id == voucher.id)).all()
    for claim in claims:
        claim.status = "paid" if voucher.status == "posted" else "voucher_draft"


def _out(db: Session, claim: models.ExpenseClaim) -> schemas.ExpenseClaimOut:
    _sync_status(db, claim)
    item = schemas.ExpenseClaimOut.model_validate(claim)
    emp = tenant_get(db, models.Employee, claim.applicant_employee_id) if claim.applicant_employee_id else None
    unit = tenant_get(db, models.OrgUnit, claim.org_unit_id) if claim.org_unit_id else None
    item.applicant_name = emp.name if emp else ""
    item.org_unit_name = unit.name if unit else ""
    if claim.voucher_id:
        v = tenant_get(db, models.Voucher, claim.voucher_id)
        item.voucher_no = v.voucher_no if v else ""
        item.voucher_status = v.status if v else None
    if claim.application_id:
        app = tenant_get(db, models.ExpenseApplication, claim.application_id)
        item.application_no = app.apply_no if app else ""
    if claim.contract_id:
        ct = tenant_get(db, models.Contract, claim.contract_id)
        item.contract_no = ct.contract_no if ct else ""
    for it, io in zip(claim.items, item.items):
        acc = tenant_get(db, models.Account, it.account_id) if it.account_id else None
        io.account_name = acc.name if acc else ""
    if claim.workflow_instance_id:
        from .workflow import _instance_out
        inst = db.scalar(select(models.WorkflowInstance)
                         .where(models.WorkflowInstance.id == claim.workflow_instance_id)
                         .options(selectinload(models.WorkflowInstance.tasks)))
        if inst:
            item.workflow = _instance_out(db, inst)
    return item


def _load(db: Session, claim_id: int) -> models.ExpenseClaim:
    claim = db.scalar(select(models.ExpenseClaim)
                      .where(models.ExpenseClaim.id == claim_id)
                      .options(selectinload(models.ExpenseClaim.items),
                     selectinload(models.ExpenseClaim.attachments)))
    if claim is None:
        raise HTTPException(status_code=404, detail="报销单不存在")
    return claim


@router.get("/claims", response_model=list[schemas.ExpenseClaimOut])
def list_claims(status: str | None = None, applicant_employee_id: int | None = None,
                db: Session = Depends(get_db)):
    stmt = (select(models.ExpenseClaim).order_by(models.ExpenseClaim.id.desc())
            .options(selectinload(models.ExpenseClaim.items),
                     selectinload(models.ExpenseClaim.attachments)))
    if applicant_employee_id:
        stmt = stmt.where(models.ExpenseClaim.applicant_employee_id == applicant_employee_id)
    claims = db.scalars(stmt).all()
    out = [_out(db, c) for c in claims]
    if status:
        out = [claim for claim in out if claim.status == status]
    db.commit()  # 持久化同步后的状态
    return out


@router.get("/claims/{claim_id}", response_model=schemas.ExpenseClaimOut)
def get_claim(claim_id: int, db: Session = Depends(get_db)):
    claim = _load(db, claim_id)
    out = _out(db, claim)
    db.commit()
    return out


def _apply_items(db: Session, claim: models.ExpenseClaim, items) -> None:
    claim.items.clear()
    total = Decimal("0")
    for it in items:
        amt = Decimal(str(it.amount))
        total += amt
        claim.items.append(models.ExpenseItem(
            category=it.category, account_id=it.account_id,
            sub_account=it.sub_account, amount=amt, note=it.note))
    claim.total_amount = total


@router.post("/claims", response_model=schemas.ExpenseClaimOut, status_code=201)
def create_claim(payload: schemas.ExpenseClaimIn, db: Session = Depends(get_db)):
    claim = models.ExpenseClaim(
        claim_no=_claim_no(db, date.today()),
        applicant_employee_id=payload.applicant_employee_id,
        org_unit_id=payload.org_unit_id, application_id=payload.application_id,
        contract_id=payload.contract_id,
        reason=payload.reason, note=payload.note, status="draft")
    _apply_items(db, claim, payload.items)
    db.add(claim)
    db.commit()
    return get_claim(claim.id, db)


@router.put("/claims/{claim_id}", response_model=schemas.ExpenseClaimOut)
def update_claim(claim_id: int, payload: schemas.ExpenseClaimIn, db: Session = Depends(get_db)):
    claim = _load(db, claim_id)
    if claim.status not in ("draft", "rejected"):
        raise HTTPException(status_code=400, detail="仅草稿或被驳回的报销单可编辑")
    claim.applicant_employee_id = payload.applicant_employee_id
    claim.org_unit_id = payload.org_unit_id
    claim.application_id = payload.application_id
    claim.contract_id = payload.contract_id
    claim.reason = payload.reason
    claim.note = payload.note
    _apply_items(db, claim, payload.items)
    claim.workflow_instance_id = None
    claim.status = "draft"
    db.commit()
    return get_claim(claim_id, db)


@router.delete("/claims/{claim_id}", status_code=204)
def delete_claim(claim_id: int, db: Session = Depends(get_db)):
    claim = _load(db, claim_id)
    db.delete(claim)
    db.commit()


@router.post("/claims/{claim_id}/submit", response_model=schemas.ExpenseClaimOut)
def submit_claim(claim_id: int, db: Session = Depends(get_db)):
    """提交审批:按 expense 类型的启用流程发起实例。"""
    claim = _load(db, claim_id)
    if claim.status not in ("draft", "rejected"):
        raise HTTPException(status_code=400, detail="该报销单已提交")
    definition = db.scalar(select(models.WorkflowDefinition)
                           .where(models.WorkflowDefinition.biz_type == "expense",
                                  models.WorkflowDefinition.is_active.is_(True))
                           .order_by(models.WorkflowDefinition.id)
                           .options(selectinload(models.WorkflowDefinition.steps)))
    if definition is None or not definition.steps:
        raise HTTPException(status_code=400,
                            detail="未配置'费用报销'审批流程,请先在审批流程页新建")
    sub = schemas.InstanceSubmit(
        definition_id=definition.id, biz_type="expense", biz_id=claim.id,
        title=f"{claim.claim_no} 报销 {claim.total_amount} 元 · {claim.reason}",
        applicant_employee_id=claim.applicant_employee_id)
    inst = workflow_svc.create_instance(db, sub, definition)
    claim.workflow_instance_id = inst.id
    claim.status = "pending"
    db.commit()
    return get_claim(claim_id, db)


@router.post("/claims/{claim_id}/make-voucher", response_model=schemas.ExpenseClaimOut)
def make_voucher(claim_id: int, credit_account_code: str = Query("1002"),
                 db: Session = Depends(get_db)):
    """审批通过后生成记账凭证:借 各费用科目 / 贷 银行存款(默认1002)。"""
    claim = _load(db, claim_id)
    _sync_status(db, claim)
    if claim.status != "approved":
        raise HTTPException(status_code=400, detail="仅审批通过的报销单可生成凭证")
    if claim.voucher_id:
        raise HTTPException(status_code=409, detail="已生成凭证")
    source_documents = db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == claim.tenant_id,
        IntakeDocument.expense_claim_id == claim.id,
    ).order_by(IntakeDocument.id).with_for_update()).all()
    if source_documents:
        if any(document.voucher_id is not None for document in source_documents):
            raise HTTPException(409, "报销原件已关联其他凭证，请人工核查")
        _verify_documents(db, source_documents)
    credit_acc = db.scalar(select(models.Account).where(
        models.Account.tenant_id == claim.tenant_id,
        models.Account.code == credit_account_code,
        models.Account.is_active.is_(True)))
    if credit_acc is None:
        raise HTTPException(status_code=400, detail="贷方科目不存在")

    # 校验:每笔非零金额的费用明细都必须已选科目,否则会漏记借方分录导致借贷不平
    if any(it.amount and not it.account_id for it in claim.items):
        raise HTTPException(status_code=400, detail="存在未选择费用科目的报销明细,无法生成凭证,请先补全科目")
    account_ids = {it.account_id for it in claim.items if it.account_id is not None}
    active_ids = set(db.scalars(select(models.Account.id).where(
        models.Account.tenant_id == claim.tenant_id,
        models.Account.id.in_(account_ids),
        models.Account.is_active.is_(True))).all())
    if account_ids != active_ids:
        raise HTTPException(400, "报销明细含其他账套或已停用的科目")
    if not claim.items or any(it.amount < 0 for it in claim.items) or claim.total_amount <= 0:
        raise HTTPException(400, "报销金额须为正数且明细不可为负")

    from .vouchers import _next_voucher_no
    voucher = models.Voucher(
        tenant_id=claim.tenant_id,
        voucher_no=_next_voucher_no(db, date.today()), voucher_date=date.today(),
        note=f"报销:{claim.reason or claim.claim_no}",
        status="draft" if source_documents else "posted",
        required_attachment_kinds="receipt" if source_documents and credit_acc.code == "1002" else "")
    line = 1
    debit_total = Decimal("0")
    for it in claim.items:
        if not it.account_id or it.amount == 0:
            continue
        sub = subaccounts_svc.get_or_create(db, it.account_id, it.sub_account)
        voucher.entries.append(models.VoucherEntry(
            line_no=line, summary=it.category or claim.reason, account_id=it.account_id,
            sub_account=sub.name if sub else "", sub_account_id=sub.id if sub else None,
            debit=it.amount, credit=Decimal("0")))
        debit_total += it.amount
        line += 1
    voucher.entries.append(models.VoucherEntry(
        line_no=line, summary="报销付款", account_id=credit_acc.id,
        debit=Decimal("0"), credit=debit_total))
    # 合计按实际分录借方汇总,确保借贷平衡(而非直接用 claim.total_amount)
    voucher.total_debit = debit_total
    voucher.total_credit = debit_total
    if debit_total <= 0 or debit_total != claim.total_amount:
        raise HTTPException(400, "报销明细合计与报销单金额不一致")
    db.add(voucher)
    db.flush()
    if source_documents:
        db.add(IntakePostingReview(tenant_id=claim.tenant_id,
                                   voucher_id=voucher.id, fingerprint=""))
        for document in source_documents:
            document.voucher_id = voucher.id
    claim.voucher_id = voucher.id
    claim.status = "voucher_draft" if source_documents else "paid"

    # 附件同步:把报销单及其关联费用申请、关联合同的附件挂到新生成的凭证上。
    # 合同附件可能已被同一合同的其它凭证归属,仅同步尚未归属任何凭证的(voucher_id 为空),避免抢占。
    owners = [models.Attachment.expense_claim_id == claim.id]
    if claim.application_id:
        owners.append(models.Attachment.expense_application_id == claim.application_id)
    if claim.contract_id:
        owners.append(models.Attachment.contract_id == claim.contract_id)
    related = db.scalars(select(models.Attachment).where(
        models.Attachment.tenant_id == claim.tenant_id,
        or_(*owners), models.Attachment.voucher_id.is_(None))).all()
    for att in related:
        att.voucher_id = voucher.id
    # 关联合同:自动建立凭证↔合同关联(便于合同履行台账追溯)
    if claim.contract_id and tenant_get(db, models.Contract, claim.contract_id):
        exists = db.scalar(select(models.ContractVoucherLink).where(
            models.ContractVoucherLink.contract_id == claim.contract_id,
            models.ContractVoucherLink.voucher_id == voucher.id))
        if not exists:
            db.add(models.ContractVoucherLink(
                contract_id=claim.contract_id, voucher_id=voucher.id,
                note=f"报销 {claim.claim_no} 自动关联"))
    # 关联的费用申请标记为已关联报销(闭环)
    if claim.application_id:
        app = tenant_get(db, models.ExpenseApplication, claim.application_id)
        if app and app.status == "approved":
            app.status = "closed"

    # 自动生成"费用审批记录单"PDF,作为凭证附件归档(含事前申请+报销审批轨迹)
    try:
        pdf = approval_doc.build_claim_approval_pdf(db, claim)
        fname = f"审批记录单-{claim.claim_no}.pdf"
        stored = attach_svc.store_bytes(str(voucher.id), fname, pdf)
        db.add(attach_svc.make_attachment(
            kind="approval", original_name=fname, stored_path=stored,
            mime_type="application/pdf", size_bytes=len(pdf), voucher_id=voucher.id))
    except Exception as exc:  # 记录单生成失败不阻断凭证生成
        print(f"[approval_doc] 生成审批记录单失败(claim {claim.id}): {exc}", flush=True)

    db.commit()
    return get_claim(claim_id, db)


@router.post("/claims/{claim_id}/attachments", response_model=schemas.AttachmentOut, status_code=201)
async def upload_claim_attachment(claim_id: int, kind: str = Form("other"),
                                  file: UploadFile = File(...), db: Session = Depends(get_db)):
    """上传报销单附件(发票/回单等);生成凭证时会同步到凭证附件。"""
    claim = tenant_get(db, models.ExpenseClaim, claim_id)
    if claim is None:
        raise HTTPException(status_code=404, detail="报销单不存在")
    content = await read_upload(file, kind)
    stored = attach_svc.store_bytes(f"claim_{claim_id}", file.filename or "", content)
    attachment = attach_svc.make_attachment(
        kind=kind, original_name=file.filename or stored.name, stored_path=stored,
        mime_type=file.content_type or "", size_bytes=len(content),
        expense_claim_id=claim_id)
    db.add(attachment)
    db.commit()
    db.refresh(attachment)
    return attachment


@router.post("/claims/{claim_id}/regenerate-approval-doc",
             response_model=schemas.ExpenseClaimOut)
def regenerate_approval_doc(claim_id: int, db: Session = Depends(get_db)):
    """为已生成凭证的报销单补生成/刷新「费用审批记录单」PDF 附件(替换旧的)。"""
    claim = _load(db, claim_id)
    if not claim.voucher_id:
        raise HTTPException(status_code=400, detail="该报销单尚未生成凭证,无需补生成")
    from pathlib import Path
    # 先移除该凭证上已有的审批记录附件,避免重复堆积
    olds = db.scalars(select(models.Attachment).where(
        models.Attachment.voucher_id == claim.voucher_id,
        models.Attachment.kind == "approval")).all()
    for att in olds:
        Path(att.stored_path).unlink(missing_ok=True)
        db.delete(att)
    pdf = approval_doc.build_claim_approval_pdf(db, claim)
    fname = f"审批记录单-{claim.claim_no}.pdf"
    stored = attach_svc.store_bytes(str(claim.voucher_id), fname, pdf)
    db.add(attach_svc.make_attachment(
        kind="approval", original_name=fname, stored_path=stored,
        mime_type="application/pdf", size_bytes=len(pdf), voucher_id=claim.voucher_id))
    db.commit()
    return get_claim(claim_id, db)


@router.get("/active-workflow", response_model=ActiveWorkflowOut)
def active_workflow(db: Session = Depends(get_db)):
    """报销当前使用的审批流程(供报销页展示,可到审批流程页修改)。"""
    d = db.scalar(select(models.WorkflowDefinition)
                  .where(models.WorkflowDefinition.biz_type == "expense",
                         models.WorkflowDefinition.is_active.is_(True))
                  .order_by(models.WorkflowDefinition.id)
                  .options(selectinload(models.WorkflowDefinition.steps)))
    if d is None:
        return {"exists": False}
    return {"exists": True, "id": d.id, "name": d.name,
            "steps": [{"step_no": s.step_no, "name": s.name,
                       "approver_type": s.approver_type} for s in d.steps]}


# 常用费用类别预设
EXPENSE_CATEGORIES = [
    "办公费", "差旅费", "交通费", "住宿费", "餐饮费", "业务招待费", "通讯费",
    "邮寄快递费", "培训费", "会议费", "市场推广费", "租赁费", "水电费",
    "维修费", "劳保费", "低值易耗品", "其他",
]


@router.get("/meta", response_model=ExpenseMetaOut)
def expense_meta():
    return {"status": STATUS_LABEL, "categories": EXPENSE_CATEGORIES}
