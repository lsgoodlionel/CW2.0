"""按企业明确启用的垫付政策准备报销草稿；申请身份不作为付款或审批证据。"""
from datetime import date
from decimal import Decimal
from sqlalchemy import select
from fastapi import HTTPException
from . import models, auth_svc
from .intake_models import IntakeDocument
from .intake_grouping import amount, field, invoice_identity, is_red
from .intake_perspective import trade_role, norm


def policy(db, tenant):
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant))
    employee=db.scalar(select(models.Employee).where(models.Employee.tenant_id==tenant,
        models.Employee.id==company.intake_claimant_employee_id, models.Employee.status=='active')) if company and company.intake_claimant_employee_id else None
    return company,employee


def overview(db, tenant):
    company,employee=policy(db,tenant)
    return dict(enabled=bool(company and company.intake_employee_advance),
        applicant_employee_id=employee.id if employee else None,applicant_name=employee.name if employee else '',
        ready=bool(company and company.intake_employee_advance and employee),
        settings_path='/settings/personnel',personnel_path='/personnel',bank_settings_path='/settings/finance',
        guidance='默认申请人只代表谁提交报账，不证明实际垫付人、收款人、付款账户、业务履约、抵扣资格或审批；他人代付须在报销单补代付关系及依据。')


def prepare(db, tenant, rows, by_id, user, *, paid_only=False):
    company,employee=policy(db,tenant)
    if not company or not company.intake_employee_advance or not employee:
        return []
    if user is None or not auth_svc.user_has(user,'expense','create'):
        return []
    from .intake_reconcile import verify_sources
    from .intake_claims import attach_to_claim
    from .routers.expense import _claim_no
    used=set();prepared=[]
    all_invoices=list(db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id==tenant,IntakeDocument.document_type=='invoice')))
    counts={key:sum(key in row['document_ids'] for row in rows) for key in by_id}
    for row in rows:
        keys=row['document_ids'];members=[by_id[key] for key in keys if key in by_id]
        proposal = row.get("proposal") or {}
        paid = row.get("action") == "draft" and not row["issues"] and proposal.get("auto_basis") == "paid_order"
        if paid_only != bool(paid) or (row.get("action") and not paid):
            continue
        if len(members)!=len(keys) or any(counts[key]>1 for key in keys):continue
        if any(d.voucher_id or d.expense_claim_id or d.id in used or d.document_type not in {'invoice','order'} for d in members):continue
        invoices=[d for d in members if d.document_type=='invoice']
        if not invoices:continue
        identities=[invoice_identity(d) for d in invoices]
        if not all(identities) or len(set(identities))!=len(identities):continue
        if any(invoice_identity(other) in identities and other.id not in keys for other in all_invoices):continue
        if any(is_red(d) or d.warnings or amount(d) is None or amount(d)<=0
               or trade_role(d,company.name,company.tax_number)!='buyer'
               or any(isinstance(v,dict) and v.get('conflicts') for v in d.extracted_fields.values())
               or field(d,'currency').upper() not in {'','CNY','RMB','人民币','元'} for d in invoices):continue
        refs={field(d,'order_no') for d in invoices if field(d,'order_no')}
        if any(not field(d,'order_no') or field(d,'order_no') not in refs
               or field(d,'currency').upper() not in {'','CNY','RMB','人民币','元'}
               or field(d,'payment_method') in {'企业支付','公司支付','对公转账'}
               or any(isinstance(v,dict) and v.get('conflicts') for v in d.extracted_fields.values())
               for d in members if d.document_type=='order'):continue
        if any(amount(order) is None or amount(order)!=sum((amount(d) for d in invoices
               if field(d,'order_no')==field(order,'order_no')),Decimal('0'))
               for order in members if order.document_type=='order'):continue
        if any(field(order,'buyer_name') and norm(field(order,'buyer_name'))!=norm(company.name)
               or field(order,'buyer_tax_id') and norm(field(order,'buyer_tax_id'))!=norm(company.tax_number)
               or any(field(order,'seller_'+key) and field(inv,'seller_'+key)
                      and norm(field(order,'seller_'+key))!=norm(field(inv,'seller_'+key))
                      for inv in invoices for key in ('name','tax_id'))
               for order in members if order.document_type=='order'):continue
        try:verify_sources(members)
        except HTTPException:continue
        claim=models.ExpenseClaim(tenant_id=tenant,claim_no=_claim_no(db,date.today()),
            applicant_employee_id=employee.id,reason='智能收集员工垫付报账（待核验）',status='draft',
            total_amount=sum((amount(d) for d in invoices),Decimal('0')),
            note='企业明确启用员工垫付政策，申请人来自企业设置；并非实际付款人或收款人的自动认定。'
                 '待核：实际垫付人及代付关系、业务用途/履约归期、费用或资产性质、科目明细、税额抵扣、最终收款人和审批。'
                 '订单/发票/支付截图不重复累计金额，草稿未提交审批、未生成或过账凭证。')
        debit = next((entry for entry in proposal.get("entries", []) if Decimal(entry["debit"]) > 0), None) if paid else None
        for doc in invoices:
            day = proposal.get("voucher_date") if paid else None
            claim.items.append(models.ExpenseItem(
                tenant_id=tenant, category=(field(doc, "description") or "待核业务")[:60],
                amount=amount(doc), account_id=debit["account_id"] if debit else None,
                sub_account=debit["sub_account"] if debit else "",
                note=(f'收集原件 #{doc.id}。开票日 {field(doc,"issued_on") or "待核"}。'
                      + (f'业务日期候选 {day}，取自同订单实付。' if day else '业务归期和科目待核。'))))
        if paid:
            claim.note += " 商户已收款。单位向报销人员的付款须取得独立银行回单，后续按原报销单处理，勿重记费用。"
        db.add(claim);db.flush()
        attach_to_claim(db,keys,claim.id)
        db.add(models.OperationLog(tenant_id=tenant,action_type='expense',action='垫付报销草稿自动准备',
            method='POST',path='/api/intake/groups/complete-upload',summary=f'报销草稿 #{claim.id}；来源原件 '+','.join(map(str,keys))+'；仅申请人默认，付款/审批未确认',status_code=200))
        used.update(keys)
        prepared.append(dict(status='claim_draft',expense_claim_id=claim.id,document_ids=keys,
            next_step='已按企业垫付政策准备报销草稿，请核验实际付款人、代付关系、用途、科目及归期后提交审批。'))
    return prepared
