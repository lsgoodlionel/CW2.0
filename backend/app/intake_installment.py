"""已明确原凭证的分次结算、预付结转及本期结算差额。"""
from collections import defaultdict
from datetime import date
from decimal import Decimal
import hashlib
import json
import re
from fastapi import HTTPException
from sqlalchemy import select
from . import models
from .financial_rules import PresetChart, _standard
from .intake_bank import bank_detail
from .intake_grouping import field, amount, business_date, is_red, invoice_identity
from .settlement_operations import find_line, money, record, validate
from .tenant import get_current_tenant

KINDS=('分次付款','分次收款','预付退款','预收退款','预付结转','差额结算')


def installment_fields(fields,text,source):
    from .intake_service import _append_candidate
    for key,regex in {
        'settlement_origin':r'原往来凭证号\s*[:：]\s*([\w\u4e00-\u9fff/-]{3,40})',
        'settlement_line':r'原分录行号\s*[:：]\s*([1-9][0-9]{0,3})',
        'settlement_kind':r'结算方式\s*[:：]\s*('+ '|'.join(KINDS)+r')',
        'difference_type':r'差额性质\s*[:：]\s*(本期结算差价|前期差错|合同变更)',
    }.items():
        for m in re.finditer(regex,text):
            _append_candidate(fields,key,m[1],source,m[0])


def installment_groups(db,pool):
    return [[d] for d in pool if field(d,'settlement_origin') and field(d,'settlement_kind') in KINDS
            and not d.voucher_id and not d.expense_claim_id]


def installment_issue(docs):
    return '请核对原凭证号、分录、往来方和回单；预付结转及差额另需本期服务发票与原计提核对。退款不自动冲收入或税额'


def _one(rows,reason):
    if len(rows)!=1:raise HTTPException(409,reason)
    return rows[0]


def build(db,docs,origin_no,kind,line_no=None):
    tenant=get_current_tenant() or 1
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant))
    if not company or not company.tax_number or not _standard(company) or kind not in KINDS:
        raise HTTPException(409,'请核对企业身份、准则和结算方式')
    if (not docs or len(docs)>2 or any(d.tenant_id!=tenant or d.voucher_id or d.expense_claim_id or is_red(d)
            or d.warnings or d.status not in ('needs_review',None) or any(isinstance(v,dict) and v.get('conflicts')
            for v in d.extracted_fields.values()) for d in docs)):
        raise HTTPException(409,'原件存在归属、识别或状态冲突')
    origin=_one(db.scalars(select(models.Voucher).where(models.Voucher.tenant_id==tenant,
        models.Voucher.voucher_no==origin_no,models.Voucher.status=='posted')).all(),'原凭证须唯一且已过账')
    names={'分次付款':('应付账款','其他应付款'),'分次收款':('应收账款','其他应收款'),
        '预付退款':('预付账款',),'预收退款':('预收账款','合同负债'),
        '预付结转':('预付账款',),'差额结算':('应付账款','其他应付款')}[kind]
    side='debit' if kind in ('分次收款','预付退款','预付结转') else 'credit'
    source=_one([e for e in origin.entries if e.account.name in names and getattr(e,side)>0
                 and not getattr(e,'credit' if side=='debit' else 'debit') and (line_no is None or e.line_no==line_no)],
                '未找到唯一对应往来分录，请选择原分录行号')
    find_line(db,tenant,origin.voucher_no,source.line_no)
    if source.account.category != ('asset' if side=='debit' else 'liability') or source.account.direction!=side:
        raise HTTPException(409,'原往来科目类别及余额方向不符，请先核对科目语义')
    customer=origin.customer
    if not customer or customer.tenant_id!=tenant or not customer.is_active:
        raise HTTPException(409,'原凭证缺少有效往来单位，不能只凭金额核销')
    payments=[d for d in docs if d.document_type=='payment']
    invoices=[d for d in docs if d.document_type=='invoice']
    if any(d.document_type not in ('invoice','payment') for d in docs):
        raise HTTPException(409,'请使用对应发票或银行回单，其他资料请补到原业务')
    chart=PresetChart(db)
    bank,_=chart.parent('1002')
    entries=[]
    when=None
    total=None
    if kind=='预付结转':
        if payments or len(invoices)!=1:raise HTTPException(409,'预付结转请选择本期服务发票，付款原件保留在预付凭证')
        inv=invoices[0]
        period=field(inv,'service_period')
        try:when=date.fromisoformat(field(inv,'occurred_on'))
        except ValueError:raise HTTPException(409,'请提供本期服务完成日期，不能仅以开票日确认受益')
        if period!=when.isoformat()[:7]:raise HTTPException(409,'服务所属期与完成日期不一致，跨期部分需按合同分摊')
        total=money(field(inv,'total_amount'))
    else:
        if len(payments)!=1 or not bank:raise HTTPException(409,'每次结算须有一份成功银行回单')
        pay=payments[0]
        when=business_date(pay)
        if (not when or field(pay,'transaction_status') not in ('成功','交易成功','已完成','已入账','已到账','已扣款')
                or not field(pay,'transaction_no') or not field(pay,'receipt_no')
                or field(pay,'currency') not in ('','CNY','RMB','人民币','人民币元')
                or any(w in field(pay,'description') for w in ('失败','冲正','撤销','待处理'))):
            raise HTTPException(409,'付款状态、日期、币种或回单标识不足')
        incoming=kind in ('分次收款','预付退款')
        own,other=('payee','payer') if incoming else ('payer','payee')
        if (field(pay,own+'_name')!=company.name or field(pay,other+'_name')!=customer.name
                or field(pay,own+'_tax_id') not in ('',company.tax_number)
                or (customer.tax_number and field(pay,other+'_tax_id')!=customer.tax_number)):
            raise HTTPException(409,'收付款方向、企业或往来税号不匹配')
        for d in db.scalars(select(type(pay)).where(type(pay).tenant_id==tenant,type(pay).id!=pay.id)):
            if (d.document_type=='payment' and (field(d,'transaction_no')==field(pay,'transaction_no')
                    or field(d,'receipt_no')==field(pay,'receipt_no'))):
                raise HTTPException(409,'银行流水或回单编号重复')
        total=money(field(pay,'transaction_amount'))
        detail=bank_detail(db,pay,company,bank)
        if not detail:raise HTTPException(409,'本方银行明细未唯一匹配')
        entries.append(dict(account_id=bank.id,sub_account=detail,debit=str(total if incoming else 0),credit=str(0 if incoming else total)))
    if when<origin.voucher_date:raise HTTPException(409,'结算早于原凭证，请核对预付款或期间')
    if kind in ('预付结转','差额结算'):
        inv=_one(invoices,'结转和差额须有一张本期服务发票')
        if (not invoice_identity(inv) or field(inv,'buyer_tax_id')!=company.tax_number or field(inv,'buyer_name')!=company.name
                or field(inv,'seller_name')!=customer.name or field(inv,'seller_tax_id')!=customer.tax_number
                or amount(inv)!=total or field(inv,'issued_on')[:7]!=when.isoformat()[:7]
                or field(inv,'service_period')!=when.isoformat()[:7]
                or field(inv,'description') not in ('办公服务费','通信服务费','服务器租赁费','物业服务费','软件服务费')
                or field(inv,'tax_amount') not in ('0','0.00') or money(field(inv,'net_amount'))!=total):
            raise HTTPException(409,'当前仅支持身份、受益月份明确且税额为零的常规服务，其他税务口径需另核')
        expense,_=chart.parent('6602')
        if not expense:raise HTTPException(409,'管理费用科目不可用')
        labels={'办公服务费':'办公费','通信服务费':'通讯费','服务器租赁费':'租赁费','物业服务费':'物业费','软件服务费':'软件服务费'}
        label=labels[field(inv,'description')]
        if not chart.details.get((expense.id,label)) or len(chart.details[expense.id,label])!=1 or not chart.details[expense.id,label][0].is_active:
            raise HTTPException(409,'服务费用明细不明确，请核对账套费用化规则')
        if kind=='预付结转':
            entries.append(dict(account_id=expense.id,sub_account=label,debit=str(total),credit='0'))
        else:
            if field(inv,'difference_type')!='本期结算差价':
                raise HTTPException(409,'差额性质未明确，前期差错须按企业准则单独处理')
    elif invoices:
        raise HTTPException(409,'分次结算不重复确认费用，发票请核对后补入原业务')
    settle=total
    if kind=='差额结算':
        initial=source.credit
        # 当前差额场景只处理无其他部分核销的原分录全额结清。
        from .settlement_operations import used
        posted,reserved=used(db,tenant,origin,source)
        if posted or reserved:raise HTTPException(409,'差额结算已有其他核销，请先核对累计对账单')
        settle=initial
        delta=total-initial
        if delta==0:raise HTTPException(409,'没有差额，请使用普通结算')
        entries.append(dict(account_id=expense.id,sub_account=label,debit=str(max(delta,Decimal(0))),credit=str(max(-delta,Decimal(0)))))
    entries.insert(0,dict(account_id=source.account_id,sub_account=source.sub_account,
                          debit=str(settle if side=='credit' else 0),credit=str(settle if side=='debit' else 0)))
    note=f'{kind} · 原凭证{origin.voucher_no}第{source.line_no}行'
    for e in entries:e['summary']=note
    proposal=dict(document_ids=[d.id for d in docs],voucher_date=when.isoformat(),invoice_date=None,note=note,
        customer_id=customer.id,customer_name=customer.name,entries=entries,
        settlement_operations=[dict(origin_voucher_id=origin.id,source_entry_id=source.id,amount=str(settle),side=side)],
        matched_rule=dict(source='evidence',name=kind),business_context='未说明',warnings=['核对原往来、已核销额及当前单据；退款不自动冲收入或销项税'],missing=[],ready_to_save=True)
    from .schemas import VoucherCreate
    values=VoucherCreate(voucher_date=when,customer_id=customer.id,note=note,status='draft',entries=entries)
    balances=validate(db,tenant,[record(origin,source,settle)],values.entries,when)
    return proposal,balances


def installment_proposal(db,docs):
    ref=field(docs[0],'settlement_origin')
    kind=field(docs[0],'settlement_kind')
    try:return build(db,docs,ref,kind,int(field(docs[0],'settlement_line')) if field(docs[0],'settlement_line') else None)[0]
    except HTTPException as e:
        return dict(document_ids=[d.id for d in docs],business_context='未说明',invoice_date=None,voucher_date=None,
                    customer_id=None,customer_name=None,note='',entries=[],ready_to_save=False,missing=[e.detail],warnings=[],matched_rule=None)
