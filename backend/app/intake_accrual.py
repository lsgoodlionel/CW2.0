"""明确引用原计提凭证的整笔付款，仅核销原往来，不重复确认费用。"""
from collections import defaultdict
from datetime import date
from decimal import Decimal
import re
from sqlalchemy import or_, select
from . import models
from .intake_grouping import field, business_date, amount, is_red
from .intake_bank import bank_detail
from .tenant import get_current_tenant


def accrual_fields(fields, text, source):
    from .intake_service import _append_candidate
    for key,label in (("payer_tax_id","付款人税号"),("payee_tax_id","收款人税号")):
        for m in re.finditer(label+r"\s*[:：]\s*([A-Z0-9]{15,20})(?![A-Z0-9])", text):
            _append_candidate(fields,key,m[1],source,m[0])
    for m in re.finditer(r'(?:原计提凭证号|原挂账凭证号)\s*[:：]\s*([A-Za-z0-9\u4e00-\u9fff/-]{3,40})', text):
        _append_candidate(fields, 'accrual_voucher_no', m[1], source, m[0])


def accrual_groups(db, pool):
    groups=defaultdict(list)
    tenant=get_current_tenant()
    for d in pool:
        if d.tenant_id==tenant and field(d,'accrual_voucher_no'):
            groups[field(d,'accrual_voucher_no')].append(d)
    return list(groups.values())


def accrual_issue(docs):
    return '请核对原计提凭证号、已过账状态、供应商、付款金额及未核销余额。部分付款、差额和退款请按明细核销，不要重复确认费用'


def accrual_proposal(db, docs):
    tenant=get_current_tenant()
    if not tenant or not docs or len(docs)>2:
        return None
    if any(d.tenant_id!=tenant or d.voucher_id or d.expense_claim_id or d.warnings or is_red(d)
           or d.status not in (None,'needs_review') or any(isinstance(v,dict) and v.get('conflicts')
           for v in d.extracted_fields.values()) for d in docs):
        return None
    payments=[d for d in docs if d.document_type=='payment']
    if len(payments)!=1 or any(d.document_type not in ('payment','invoice') for d in docs):
        return None
    pay=payments[0]
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant))
    day=business_date(pay)
    number=field(pay,'accrual_voucher_no')
    if (not company or not company.tax_number or not number or not day or field(pay,'payer_name')!=company.name
        or field(pay,'payer_tax_id') not in ('',company.tax_number) or not field(pay,'transaction_no')
        or not field(pay,'receipt_no') or field(pay,'transaction_status') not in ('成功','交易成功','已完成','已入账','已扣款')
        or field(pay,'currency') not in ('','CNY','RMB','人民币','人民币元') or not amount(pay) or amount(pay)<=0):
        return None
    if re.search('预付|押金|保证金|退款|冲正|撤销|失败|代付|部分',field(pay,'description')):
        return None
    origins=db.scalars(select(models.Voucher).where(models.Voucher.tenant_id==tenant,
        models.Voucher.voucher_no==number,models.Voucher.status=='posted')).all()
    if len(origins)!=1:
        return None
    origin=origins[0]
    if origin.voucher_date>day or len(origin.entries)!=2 or origin.total_credit!=origin.total_debit:
        return None
    customer=db.get(models.Customer,origin.customer_id) if origin.customer_id else None
    if not customer or customer.tenant_id!=tenant or not customer.is_active or customer.name!=field(pay,'payee_name'):
        return None
    if customer.tax_number and field(pay,'payee_tax_id')!=customer.tax_number:
        return None
    credit=[e for e in origin.entries if e.credit>0 and not e.debit and e.account.name in ('应付账款','其他应付款')
            and e.account.category=='liability' and e.account.is_active]
    if len(credit)!=1 or credit[0].credit!=amount(pay) or any(e.account.tenant_id!=tenant for e in origin.entries):
        return None
    entry=credit[0]
    debits=[e for e in origin.entries if e.debit>0 and not e.credit and e.account.name in ('管理费用','销售费用','财务费用')
            and e.account.category=='profit']
    if len(debits)!=1 or debits[0].debit!=entry.credit:
        return None
    if db.scalar(select(models.VoucherLink.id).where(models.VoucherLink.tenant_id==tenant,
        models.VoucherLink.relation_type.in_(('write_off','reversal')),
        or_(models.VoucherLink.source_id==origin.id,models.VoucherLink.target_id==origin.id))):
        return None
    invoices=[d for d in docs if d.document_type=='invoice']
    for inv in invoices:
        if (field(inv,'buyer_tax_id')!=company.tax_number or field(inv,'buyer_name')!=company.name
            or field(inv,'seller_name')!=customer.name or field(inv,'seller_tax_id')!=customer.tax_number
            or amount(inv)!=amount(pay) or not field(inv,'invoice_no') or field(inv,'accrual_voucher_no')!=number):
            return None
    banks=db.scalars(select(models.Account).where(models.Account.tenant_id==tenant,
        models.Account.name=='银行存款',models.Account.category=='asset',models.Account.is_active.is_(True))).all()
    if len(banks)!=1:
        return None
    bank=banks[0]
    detail=bank_detail(db,pay,company,bank)
    if not detail:
        return None
    note=f'核销原计提 {number}（不重复确认费用）'
    lines=[dict(summary=note,account_id=entry.account_id,sub_account=entry.sub_account,debit=str(entry.credit),credit='0'),
           dict(summary=note,account_id=bank.id,sub_account=detail,debit='0',credit=str(entry.credit))]
    return dict(document_ids=[d.id for d in docs],voucher_date=day.isoformat(),invoice_date=None,
        note=note,customer_id=customer.id,customer_name=customer.name,entries=lines,matched_rule=dict(name='已计提费用整笔付款核销',source='evidence'),
        account_candidate=None,business_context='已经付款',missing=[],warnings=['复核原计提及本次付款对应关系，发票补开不改变原费用所属期'],
        ready_to_save=True,origin_voucher_id=origin.id,source_entry_id=entry.id)
