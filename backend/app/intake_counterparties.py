"""业务写入时按完整票面身份补往来；只读识别/建议不写档案，不覆盖人工和停用档案。"""
import re
from sqlalchemy import select
from . import models, auth_svc
from .intake_models import IntakeDocument
from .intake_grouping import field, invoice_identity, is_red


def prepare(db, tenant, selected, user):
    if user is None or not auth_svc.user_has(user,'customer','create'):
        return 0
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant))
    if not company or not company.name or not company.tax_number:
        return 0
    refs={field(d,'order_no') for d in selected if field(d,'order_no')}
    candidates=[d for d in selected if d.document_type=='invoice']
    if refs:
        for doc in db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id==tenant,
                IntakeDocument.document_type=='invoice',IntakeDocument.voucher_id.is_(None),
                IntakeDocument.expense_claim_id.is_(None))):
            if field(doc,'order_no') in refs and all(x.id!=doc.id for x in candidates):candidates.append(doc)
    existing=list(db.scalars(select(models.Customer).where(models.Customer.tenant_id==tenant)))
    created=0
    for doc in candidates:
        if not invoice_identity(doc) or doc.warnings or doc.voucher_id or doc.expense_claim_id or is_red(doc):
            continue
        fields=doc.extracted_fields or {}
        if any(isinstance(v,dict) and v.get('conflicts') for v in fields.values()):continue
        if (field(doc,'buyer_name')==company.name.strip() and
                field(doc,'buyer_tax_id').upper()==company.tax_number.strip().upper()):
            side,kind='seller','supplier'
        elif (field(doc,'seller_name')==company.name.strip() and
                field(doc,'seller_tax_id').upper()==company.tax_number.strip().upper()):
            side,kind='buyer','enterprise'
        else:continue
        name,tax=field(doc,side+'_name'),field(doc,side+'_tax_id').upper()
        if not name or not re.fullmatch(r'[A-Z0-9]{15,20}',tax) or tax==company.tax_number.strip().upper():continue
        if any(c.name.strip()==name or c.tax_number.strip().upper()==tax for c in existing):continue
        from .intake_reconcile import verify_sources
        verify_sources([doc])
        customer=models.Customer(tenant_id=tenant,name=name,tax_number=tax,party_type=kind,
            note=f'智能收集原件 #{doc.id} 完整购销身份自动准备；仅为往来档案，不证明付款/履约/抵扣')
        db.add(customer);existing.append(customer);created+=1
    if created:
        db.add(models.OperationLog(tenant_id=tenant,action_type='customer',action='票面往来档案自动准备',
            method='POST',path='/api/intake/groups/complete-upload',summary=f'按完整票面身份新建{created}条往来，未覆盖已有或停用档案',status_code=200))
        db.flush()
    return created
