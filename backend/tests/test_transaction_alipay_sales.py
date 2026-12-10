"""支付宝独立净额/税额默认模板及人工复核，合成账套不调网关。"""
from decimal import Decimal
from sqlalchemy import select
import pytest
from fastapi import HTTPException
from tests.test_payments import ledger,keys
from tests.test_transaction_connections import connected,cash,import_rows
from app import models,transaction_service as svc,transaction_rules as rules
from app.transaction_models import TransactionDocument,ExternalTransaction


def imported(connected, data):
    import_rows(connected,[data])
    return connected[0].scalar(select(ExternalTransaction).where(ExternalTransaction.external_key=='ledger:'+data['account_log_id']))


def sales_chart(db,tid):
    for code,name,cat,direction in [('6001','主营业务收入','profit','credit'),('2221','应交税费','liability','credit'),('2203','预收账款','liability','credit')]:
        if not db.scalar(select(models.Account.id).where(models.Account.tenant_id==tid,models.Account.name==name)):
            db.add(models.Account(tenant_id=tid,code=code,name=name,category=cat,direction=direction))
    db.commit()


def test_small_sales_gross_net_tax_draft_and_explicit_review(connected):
    db,t,u,e,c=connected;sales_chart(db,t.id)
    row=imported(connected,cash(type='交易',direction='in',trans_amount='5',trans_memo='本期技术咨询服务'))
    p=svc.proposal(db,row)
    assert p['ready'] and p['rule_name'].endswith('（支付宝）') and len(p['entries'])==3 and p['sales_confirmation_required']
    values={x['account_name']:(x['debit'],x['credit']) for x in p['entries']}
    assert values['其他货币资金']==('5.00','0.00') and values['主营业务收入']==('0.00','4.95') and values['应交税费']==('0.00','0.05')
    svc.generate(db,[row.id]);voucher=db.get(models.Voucher,row.voucher_id)
    with pytest.raises(HTTPException):svc.review(db,row,u.id)
    svc.review(db,row,u.id,confirmed_business=True);svc.ensure_postable(db,voucher)
    fact=db.scalar(select(TransactionDocument).where(TransactionDocument.kind=='business_context'));assert fact and fact.verification['source']=='human_review'
    assert row.raw['trans_memo']=='本期技术咨询服务' and 'cw_accounting_confirmation' not in row.raw
    voucher.entries[0].summary+='已改';db.commit()
    with pytest.raises(HTTPException):svc.ensure_postable(db,voucher)


def test_subscription_advance_not_full_revenue_and_general_not_one_percent(connected):
    db,t,u,e,c=connected;sales_chart(db,t.id)
    row=imported(connected,cash(type='交易',direction='in',trans_amount='101',trans_memo='软件订阅服务下月开始'))
    p=svc.proposal(db,row);assert p['ready'] and any(x['account_name']=='预收账款' for x in p['entries']) and not any(x['account_name']=='主营业务收入' for x in p['entries'])
    owner=db.scalar(select(models.CompanyInfo));owner.taxpayer_kind='general';db.commit()
    other=imported(connected,cash(account_log_id='GENERAL_SALE',type='交易',direction='in',trans_amount='101',trans_memo='当期服务'))
    p=svc.proposal(db,other);assert not p['ready'] and any('一般纳税人' in s for s in p['issues'])


def test_alipay_fee_is_independent_default_from_bank(connected):
    db,t,u,e,c=connected;row=imported(connected,cash(type='服务费'))
    p=svc.proposal(db,row);assert p['ready'] and p['rule_name'].endswith('（支付宝）')
    assert next(x for x in p['entries'] if x['account_name']=='财务费用')['sub_account']=='手续费'


def posted_sale(connected):
    db,t,u,e,c=connected;sales_chart(db,t.id)
    row=imported(connected,cash(type='交易',direction='in',trans_amount='5',trans_memo='本期技术咨询服务'))
    svc.generate(db,[row.id]);svc.review(db,row,u.id,confirmed_business=True)
    v=db.get(models.Voucher,row.voucher_id);v.status='posted';db.commit();return row


def test_partial_refunds_reverse_original_net_tax_and_rounding(connected):
    db,t,u,e,c=connected;original=posted_sale(connected)
    first=imported(connected,cash(account_log_id='REFUND_1',alipay_order_no='REFUND_TRADE1',orig_trade_no=original.transaction_no,type='退款',direction='out',trans_amount='2.50',trans_memo='部分退款'))
    p=svc.proposal(db,first);assert p['ready'] and p['rule_name'].endswith('（支付宝）')
    amounts={x['account_name']:(x['debit'],x['credit']) for x in p['entries']}
    assert amounts['主营业务收入']==('2.48','0.00') and amounts['应交税费']==('0.02','0.00')
    svc.generate(db,[first.id]);svc.review(db,first,u.id);db.get(models.Voucher,first.voucher_id).status='posted';db.commit()
    second=imported(connected,cash(account_log_id='REFUND_2',alipay_order_no='REFUND_TRADE2',orig_trade_no=original.transaction_no,type='退款',direction='out',trans_amount='2.50',trans_memo='剩余退款'))
    p=svc.proposal(db,second);assert p['ready']
    amounts={x['account_name']:(x['debit'],x['credit']) for x in p['entries']}
    assert amounts['主营业务收入']==('2.47','0.00') and amounts['应交税费']==('0.03','0.00')
    svc.generate(db,[second.id]);svc.review(db,second,u.id);svc.ensure_postable(db,db.get(models.Voucher,second.voucher_id));assert len(list(db.scalars(select(models.VoucherLink))))>=2
    third=imported(connected,cash(account_log_id='REFUND_3',orig_trade_no=original.transaction_no,type='退款',direction='out',trans_amount='.01',trans_memo='超额退款'))
    assert not svc.proposal(db,third)['ready']


def test_refund_draft_before_original_posting_and_blue_invoice_guard(connected):
    db,t,u,e,c=connected;sales_chart(db,t.id)
    original=imported(connected,cash(type='交易',direction='in',trans_amount='5',trans_memo='本期咨询'))
    refund=imported(connected,cash(account_log_id='REFUND_DRAFT',orig_trade_no=original.transaction_no,type='退款',direction='out',trans_amount='5',trans_memo='全额退款'))
    svc.generate(db,[original.id,refund.id]);assert refund.voucher_id
    with pytest.raises(HTTPException,match='原交易'):svc.review(db,refund,u.id)
    svc.review(db,original,u.id,confirmed_business=True);db.get(models.Voucher,original.voucher_id).status='posted';db.commit()
    blue=TransactionDocument(tenant_id=t.id,connection_id=c.id,kind='invoice',period=original.occurred_at[:10],request_key='BLUE_1',business_ref=original.transaction_no,state='ready',content=b'fake',sha256=svc.digest(b'fake'),verification={'invoice':{'invoice_type':'BLUE','identity_verified':True,'invoice_no':'BLUE_1','gross_fen':500}})
    db.add(blue);db.commit()
    with pytest.raises(HTTPException,match='红字'):svc.review(db,refund,u.id)


def test_red_invoice_requires_seller_original_net_tax_and_current_refund(connected):
    db,t,u,e,c=connected;original=posted_sale(connected)
    refund=imported(connected,cash(account_log_id='REFUND_RED',orig_trade_no=original.transaction_no,type='退款',direction='out',trans_amount='2.50',trans_memo='部分退款'))
    svc.generate(db,[refund.id])
    def document(key,fact):
        doc=TransactionDocument(tenant_id=t.id,connection_id=c.id,kind='invoice',period=original.occurred_at[:10],request_key=key,business_ref=original.transaction_no,state='ready',content=key.encode(),sha256=svc.digest(key.encode()),verification={'invoice':fact});db.add(doc);db.commit();return doc
    blue=document('BLUE',dict(invoice_type='BLUE',identity_verified=True,seller_tax_no='SYNTHETIC_TAX',buyer_tax_no='BUYER',invoice_no='BLUE',gross_fen=500,net_fen=495,tax_fen=5))
    red=document('RED',dict(invoice_type='RED',identity_verified=True,seller_tax_no='SYNTHETIC_TAX',buyer_tax_no='BUYER',invoice_no='RED',original_invoice_no='BLUE',refund_external_key=refund.external_key,gross_fen=250,net_fen=248,tax_fen=2))
    svc.review(db,refund,u.id);svc.ensure_postable(db,db.get(models.Voucher,refund.voucher_id))
    for changes in ({'seller_tax_no':'OTHER'},{'tax_fen':3,'net_fen':247},{'original_invoice_no':'WRONG'},{'refund_external_key':'ledger:OTHER'}):
        previous=red.verification
        red.verification={'invoice':{**previous['invoice'],**changes}};db.commit()
        with pytest.raises(HTTPException,match='红字'):svc.review(db,refund,u.id)
        red.verification=previous;db.commit()


def test_special_business_and_outside_default_period_cannot_assume_one_percent(connected):
    db,t,u,e,c=connected;sales_chart(db,t.id)
    for n,change in enumerate(({'trans_memo':'销售不动产土地'}, {'trans_dt':'2028-01-01 12:00:00'})):
        row=imported(connected,cash(account_log_id='SPECIAL_'+str(n),type='交易',direction='in',trans_amount='5',**change))
        assert not svc.proposal(db,row)['ready']
