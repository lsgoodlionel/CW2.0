"""支付宝销售含税价与履约预判；默认参数形成待复核草稿，不冒充正式发票事实。"""
import json,re
from decimal import Decimal,ROUND_HALF_UP
from sqlalchemy import select
from . import models
from .transaction_models import TransactionDocument
from .tenant import get_current_tenant

SALE_TYPES={'交易','交易收款','收单收款','销售收款','订阅','会员','套餐','续费','其他收款'}


def invoice_fact(db,row):
    from .transaction_matching import view
    row=view(db,row)
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==row.tenant_id))
    for doc in db.scalars(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind=='invoice',TransactionDocument.state=='ready',TransactionDocument.business_ref==row.transaction_no)):
        fact=doc.verification.get('invoice',{})
        if fact.get('invoice_type','BLUE')!='BLUE':continue
        if doc.sha256!=__import__('hashlib').sha256(doc.content).hexdigest():continue
        if company and fact.get('seller_tax_no')==company.tax_number.strip().upper() and fact.get('gross_fen')==row.amount_fen and fact.get('identity_verified') is True:return fact
    return None


def classification(row,db=None):
    if row.direction!='in' or not row.transaction_no or not row.order_no:return None
    if db is not None:
        from .transaction_platform import context
        known=context(db,row)
        if known and known['kind']=='payment':return 'advance'  # 平台订阅实质优先于网关商品简称。
    if row.kind not in SALE_TYPES:return None
    text=row.description
    if not text.strip():return None
    if re.search('手续费|服务费退回|提现|充值|押金|保证金|借款|出资|代收|转账',text):return None
    return 'advance' if re.search('订阅|会员|套餐|续费|SaaS',row.kind+' '+text,re.I) else 'sale'


def amounts(db,row):
    gross=row.amount_fen;company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==row.tenant_id))
    fact=invoice_fact(db,row)
    if fact:
        net,tax=fact.get('net_fen'),fact.get('tax_fen')
        if type(net) is not int or type(tax) is not int or min(net,tax)<0 or net+tax!=gross:raise ValueError('正式发票净额、税额及收款金额未通过交叉核验')
        return dict(gross=gross,net=net,tax=tax,rate=str(fact.get('tax_rate','')),actual_invoice=True,invoice_no=fact.get('invoice_no',''),basis='按已核销售方、原交易号、票面净额和税额')
    if classification(row,db)=='advance':return dict(gross=gross,net=gross,tax=0,rate='',actual_invoice=False,invoice_no='',basis='订阅尚需履约，先按全额预收；开票/纳税义务发生后按实际补充')
    if not company or company.taxpayer_kind!='small':raise ValueError('该销售缺正式发票税额或已核适用税率；一般纳税人不能直接套用1%，请补充发票或企业已核税务口径')
    if not '2026-01-01'<=row.occurred_at[:10]<='2027-12-31':raise ValueError('1%默认征收率已超预设适用期间，请按交易所属期补核政策')
    if re.search('不动产|土地|房屋|住房|房产|差额征税|劳务派遣|人力资源外包',row.kind+' '+row.description):raise ValueError('本业务涉及不动产、土地或特殊征收口径，不直接套用1%，请补充正式发票税额')
    net=int((Decimal(gross)/Decimal('1.01')).quantize(Decimal(1),rounding=ROUND_HALF_UP));tax=gross-net
    return dict(gross=gross,net=net,tax=tax,rate='1',actual_invoice=False,invoice_no='',basis='2026年第10号第三条（三）6及第4号第四条：符合条件小规模3%减按1%；草稿按含税价÷1.01拆分，期末免税及放弃优惠另核，不将估计当正式发票')


def confirmation_key(db,row,voucher):
    from .transaction_service import digest
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==row.tenant_id))
    from .financial_automation import review_policy_stamp
    identities=[getattr(company,k,'') for k in ('name','tax_number','accounting_standard','taxpayer_kind','industry')]
    originals=[d.sha256 for d in db.scalars(select(TransactionDocument).where(TransactionDocument.connection_id==row.connection_id,TransactionDocument.business_ref==row.transaction_no,TransactionDocument.kind=='invoice',TransactionDocument.state=='ready').order_by(TransactionDocument.id))]
    return digest([row.raw,identities,review_policy_stamp(db,row.tenant_id),originals,str(voucher.voucher_date),[(e.account_id,e.sub_account,str(e.debit),str(e.credit),e.summary) for e in voucher.entries]])


def confirmed(db,row):
    if not row.voucher_id:return False
    voucher=db.get(models.Voucher,row.voucher_id)
    fact=db.scalar(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind=='business_context',TransactionDocument.request_key==row.external_key))
    return bool(voucher and fact and fact.state=='ready' and fact.verification.get('confirmation_key')==confirmation_key(db,row,voucher))


def confirm_review(db,row,actor_id):
    from . import transaction_service as svc,transaction_rules
    from fastapi import HTTPException
    voucher=db.get(models.Voucher,row.voucher_id) if row.voucher_id else None
    if not voucher or voucher.tenant_id!=get_current_tenant() or voucher.status!='draft':raise HTTPException(409,'仅本企业未过账草稿可确认业务事实')
    decision=classification(row,db)
    if decision!='sale':return
    totals=amounts(db,row);funds=svc.account(db,svc.cfg.checked(db,row.connection_id).settings_json.get('funds_account_id'))
    income=sum((Decimal(e.credit)-Decimal(e.debit) for e in voucher.entries if (a:=svc.account(db,e.account_id)) and svc.reports_cn.report_key(a.name,a.category)=='6001'),Decimal(0))
    vat=sum((Decimal(e.credit)-Decimal(e.debit) for e in voucher.entries if (a:=svc.account(db,e.account_id)) and svc.reports_cn.report_key(a.name,a.category)=='2221'),Decimal(0))
    if income!=Decimal(totals['net'])/100 or vat!=Decimal(totals['tax'])/100:raise HTTPException(409,'草稿收入/税额与已核票面或当前适用草稿口径不一致，请先核原票及修改分录')
    fact=db.scalar(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind=='business_context',TransactionDocument.request_key==row.external_key))
    if not fact:fact=TransactionDocument(tenant_id=row.tenant_id,connection_id=row.connection_id,kind='business_context',period=row.occurred_at[:10],request_key=row.external_key,business_ref=row.transaction_no);db.add(fact)
    user=db.get(models.User,actor_id)
    fact.verification={'source':'human_review','actor_username':user.username if user else '', 'confirmation_key':confirmation_key(db,row,voucher),'basis':'本人复核确认本期销售已履约、适用税率/减免及原单金额；不是支付宝出具的履约声明'}
    fact.content=json.dumps(fact.verification,ensure_ascii=False).encode();fact.sha256=svc.digest(fact.content);fact.state='ready';fact.message='财务人员已确认当前草稿业务事实，金额/科目/摘要或税务属性变化须重新复核';db.flush()
