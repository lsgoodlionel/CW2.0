"""摘要使用真实字段内容；订单补充仍受运营主体/授权边界约束。"""
import csv,io,json
from types import SimpleNamespace
from decimal import Decimal
import pytest
from app import models,transaction_platform as platform,transaction_service as svc,transaction_parsing as parsing,transaction_config as cfg
from app.billing_models import PaymentRefund
from app.transaction_models import ExternalTransaction
from tests.test_payments import keys,ledger
from tests.test_transaction_connections import connected,import_rows,cash
from tests.test_transaction_platform import platform_order
from tests.test_transaction_matching import original_voucher


@pytest.mark.parametrize('kind,direction,amount,memo',[('交易','in','5.00','订阅续费'),('手续费','out','0.03','收单手续费'),('退款','out','5.00','原路退款')])
def test_payment_fee_refund_drafts_use_same_json_and_csv_fields(connected,platform_order,kind,direction,amount,memo):
    db,t,u,engine,conn=connected
    if kind=='交易':
        a=models.Account(tenant_id=t.id,code='2203',name='预收账款',category='liability',direction='credit');db.add(a);db.flush()
        conn.rules=[{'kind':'交易','direction':'in','enabled':True,'account_id':a.id,'sub_account':'合成订阅'}];conn.verified_fingerprint=cfg.signature(conn);db.commit()
    if kind=='退款':
        original=import_rows(connected,[cash(account_log_id='SUMMARY-ORIGINAL',merchant_order_no=platform_order.order_no,direction='in',trans_amount='5.00',type='交易',trans_memo='订阅')])[0]
        original_voucher(connected,original,posted=True)
        db.add(PaymentRefund(order_no=platform_order.order_no,tenant_id=platform_order.tenant_id,amount_fen=500,reason='合成退款',state='succeeded',request_key='summary-refund'));db.commit()
    import_rows(connected,[cash(account_log_id='SUMMARY-'+kind,merchant_order_no=platform_order.order_no,direction=direction,trans_amount=amount,type=kind,trans_memo=memo)])
    row=db.query(ExternalTransaction).filter_by(external_key='ledger:SUMMARY-'+kind).one()
    info=platform.context(db,row)
    expected=info['buyer_name']+info['plan_name']+'-'+kind+'-'+memo
    p=svc.proposal(db,row)
    assert p['ready'],p['issues']
    assert all(e['summary']==expected for e in p['entries'])
    result=svc.generate(db,[row.id])[0];v=db.get(models.Voucher,result['voucher_id'])
    assert v.status=='draft' and all(e.summary==expected for e in v.entries)
    from pathlib import Path
    supplement=next(a for a in v.attachments if a.original_name.startswith('平台订单补充-'))
    saved=json.loads(Path(supplement.stored_path).read_text())
    assert expected.startswith(saved['buyer_name']+saved['plan_name']+'-')
    assert svc.generate(db,[row.id])[0]['status']=='existing'
    assert svc.proposal(db,row)['entries'][0]['summary']==expected


def test_twelve_column_bill_reads_named_type_and_memo_even_after_reorder():
    headers=['账务流水号','业务流水号','商户订单号','商品名称','交易时间','对方账号','收入金额','支出金额','账户余额','资金渠道','业务类型','备注']
    values=['SUMMARY-FUNDS','SUMMARY-TRADE','SUMMARY-ORDER','不能代替备注','2026-12-15 14:08:22','synthetic@example.test','5.00','','0','合成渠道','在线支付','软件订阅，含逗号']
    for order in [list(range(12)),[11,10,*range(10)]]:
        text=io.StringIO();writer=csv.writer(text);writer.writerow([headers[i] for i in order]);writer.writerow([values[i] for i in order])
        item=parsing.normalized(parsing.csv_rows(text.getvalue().encode('gb18030'))[0],source=parsing.ALIPAY_BILL)
        row=SimpleNamespace(**item)
        assert platform.summary({'buyer_name':'合成买方','plan_name':'年度套餐'},row)=='合成买方年度套餐-在线支付-软件订阅，含逗号'


def test_empty_fields_do_not_invent_platform_information_or_replace_empty_memo():
    row=SimpleNamespace(raw={'type':'手续费','trans_memo':''},kind='错误后备类型',description='不应代填的商品描述')
    assert platform.summary(None,row)=='手续费-'
    assert platform.summary({'buyer_name':None,'plan_name':None},row)=='手续费-'
    row.raw={};row.kind='服务费';row.description='账户管理费'
    assert platform.summary(None,row)=='服务费-账户管理费'
    assert len(platform.summary({'buyer_name':'合成企业'*60,'plan_name':'套餐'},row))==200


def test_no_operator_access_does_not_borrow_platform_buyer_or_plan(connected,platform_order):
    db,t,u,engine,conn=connected;t.name='其他企业';db.commit()
    row=import_rows(connected,[cash(merchant_order_no=platform_order.order_no)])[0]
    p=svc.proposal(db,row)
    assert p['platform_context'] is None and p['ready']
    assert all(e['summary']=='手续费-账户手续费' for e in p['entries'])


def test_existing_voucher_summary_is_not_rewritten(connected,platform_order):
    db,t,u,engine,conn=connected
    a=models.Account(tenant_id=t.id,code='2203',name='预收账款',category='liability',direction='credit');db.add(a);db.flush()
    conn.rules=[{'kind':'交易','direction':'in','enabled':True,'account_id':a.id,'sub_account':'合成订阅'}];conn.verified_fingerprint=cfg.signature(conn);db.commit()
    row=import_rows(connected,[cash(merchant_order_no=platform_order.order_no,direction='in',type='交易',trans_amount='5.00',trans_memo='原订阅')])[0]
    result=svc.generate(db,[row.id])[0];v=db.get(models.Voucher,result['voucher_id'])
    for entry in v.entries:entry.summary='历史人工摘要，原样保留'
    db.commit();platform_order.plan_snapshot={**platform_order.plan_snapshot,'name':'变更后的套餐'};db.commit()
    assert svc.generate(db,[row.id])[0]['status']=='existing'
    assert all(e['summary']=='历史人工摘要，原样保留' for e in svc.proposal(db,row)['entries'])
