"""公开CSV字段结构的脱敏回放；不保存真实票号、企业资料或原件。"""
import csv
import io
import zipfile
from datetime import date
from decimal import Decimal
import pytest
from sqlalchemy import select
from app import models, auth_svc
from app import transaction_service as svc, transaction_parsing as parser, transaction_matching as matching
from app import transaction_platform as platform, transaction_links as links
from app.transaction_models import ExternalTransaction, TransactionRun, TransactionStatement
from app.billing_models import PaymentRefund
from app.transaction_router import router
from app.tenant import set_current_tenant
from tests.test_payments import keys, ledger, http_app
from tests.test_transaction_connections import connected
from tests.test_transaction_platform import platform_order


def archive(entries, *, business=True):
    text=io.StringIO();writer=csv.writer(text)
    writer.writerow(['#支付宝账务明细查询'])
    writer.writerow(['账务流水号','业务流水号' if business else '原始业务标识未提供','商户订单号','发生时间','收入金额（+元）','支出金额（-元）','业务类型','备注'])
    writer.writerows(entries)
    writer.writerow(['#收入合计：脱敏合成'])
    raw=io.BytesIO()
    with zipfile.ZipFile(raw,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('synthetic-details.csv',text.getvalue().encode('gb18030'))
        z.writestr('synthetic-summary.csv','业务类型,收入笔数,支出笔数\n合计,1,1'.encode('gb18030'))
    return raw.getvalue()


def legacy_rows(c, *, gross='0.01', refunded='-0.01', business=True, trade='SYNTHETIC-ALIPAY', order='SYNTHETIC-ORDER', request='SYNTHETIC-REFUND', extra=()):
    db,t,u,engine,conn=c
    records=[['FUNDS-IN',trade,order,'2026-12-15 14:08:22',gross,'','在线支付','合成服务'],
             ['FUNDS-REFUND',trade,request,'2026-12-15 14:10:02','',refunded,'交易退款','合成退款'],*extra]
    raw=archive(records,business=business)
    parsed=parser.statement_rows(raw,conn.settings_json['merchant_id'])
    # 精确模拟旧解析器漏读业务流水号：原文件保留，历史canonical及raw字段不补写。
    legacy=[{k:v for k,v in r.items() if k!='alipay_business_no'} for r in parsed]
    run=TransactionRun(tenant_id=t.id,connection_id=conn.id,source='api',period='2026-12-15',status='completed');db.add(run);db.flush()
    statement=svc.ingest(db,conn,run,raw,legacy,'synthetic.zip','application/zip',True,source=parser.ALIPAY_BILL)
    db.commit()
    rows={r.external_key:r for r in db.scalars(select(ExternalTransaction))}
    return rows['ledger:FUNDS-IN'],rows['ledger:FUNDS-REFUND'],statement


def original_voucher(c, original, *, posted=True, clearing=False):
    db,t,u,engine,conn=c
    account=models.Account(tenant_id=t.id,code='2241' if clearing else '2203',name='其他应付款' if clearing else '预收账款',category='liability',direction='credit');db.add(account);db.flush()
    total=Decimal(original.amount_fen)/100
    voucher=models.Voucher(tenant_id=t.id,voucher_no='SYNTHETIC-ORIGINAL',voucher_date=date(2026,12,15),status='posted' if posted else 'draft',total_debit=total,total_credit=total,note='仅合成原单')
    db.add(voucher);db.flush()
    for number,aid,sub,debit,credit in [(1,conn.settings_json['funds_account_id'],conn.settings_json.get('funds_sub_account',''),total,0),(2,account.id,'原订单明细',0,total)]:
        db.add(models.VoucherEntry(tenant_id=t.id,voucher_id=voucher.id,line_no=number,summary='合成原单',account_id=aid,sub_account=sub,debit=debit,credit=credit))
    original.voucher_id=voucher.id;original.state='draft';db.commit();return voucher


def test_csv_business_reference_and_refund_request_have_separate_roles():
    raw=archive([['I','ALIPAY-ORIGINAL','ORDER','2026-12-15 14:08:22','0.01','','在线支付',''],['R','ALIPAY-ORIGINAL','REFUND-REQUEST','2026-12-15 14:10:02','','-0.01','交易退款','']])
    rows=[parser.normalized(r,source=parser.ALIPAY_BILL) for r in parser.statement_rows(raw,'synthetic')]
    assert [r['transaction_no'] for r in rows]==['ALIPAY-ORIGINAL']*2
    assert 'refund_request_no' not in rows[1]['raw']  # 商户列的角色由唯一原单/平台核验确定。
    assert rows[1]['order_no']=='REFUND-REQUEST' and rows[0]['order_no']=='ORDER'


def test_historical_references_recover_without_mutating_ledger_or_archive(connected):
    db,t,u,engine,conn=connected;original,refund,statement=legacy_rows(connected)
    original_raw=dict(original.raw);refund_raw=dict(refund.raw);raw=statement.content
    projected=matching.view(db,refund)
    assert projected.transaction_no=='SYNTHETIC-ALIPAY' and projected.order_no=='SYNTHETIC-REFUND'
    assert projected._matching['statement_sha256']==svc.digest(raw)
    chain=links.siblings(db,refund);assert {r.id for r in chain}=={original.id,refund.id}
    db.commit();db.expire_all()
    assert original.transaction_no==refund.transaction_no=='' and original.raw==original_raw and refund.raw==refund_raw
    assert statement.content==raw and db.query(ExternalTransaction).count()==2 and db.query(models.Voucher).count()==0


def test_matched_original_clearing_draft_gives_actionable_exception(connected):
    db,t,u,engine,conn=connected;original,refund,_=legacy_rows(connected)
    voucher=original_voucher(connected,original,posted=False,clearing=True)
    proposal=svc.proposal(db,refund)
    assert not proposal['ready'] and '原凭证尚未' in '；'.join(proposal['issues'])
    assert '缺原交易号' not in '；'.join(proposal['issues'])
    assert proposal['matching']['original_voucher_id']==voucher.id
    assert proposal['matching']['original_trade_no']=='SYNTHETIC-ALIPAY'
    assert svc.generate(db,[refund.id])[0]['status']=='needs_review'


def test_posted_prepay_can_create_single_refund_draft_with_reference_proof(connected):
    db,t,u,engine,conn=connected;original,refund,_=legacy_rows(connected)
    source=original_voucher(connected,original)
    p=svc.proposal(db,refund);assert p['ready'] and p['matching']['original_voucher_id']==source.id
    first=svc.generate(db,[refund.id])[0];second=svc.generate(db,[refund.id])[0]
    assert first['status']=='draft' and second['status']=='existing' and first['voucher_id']==second['voucher_id']
    assert svc.proposal(db,refund)['matching']['original_voucher_id']==source.id
    v=db.get(models.Voucher,first['voucher_id']);assert v.status=='draft'
    assert sum(e.debit for e in v.entries)==sum(e.credit for e in v.entries)==Decimal('0.01')
    names=[a.original_name for a in db.scalars(select(models.Attachment).where(models.Attachment.voucher_id==v.id))]
    assert any(n.startswith('交易原单追溯-') for n in names)
    assert db.scalar(select(models.VoucherLink.id).where(models.VoucherLink.source_id==v.id,models.VoucherLink.target_id==source.id)) or db.scalar(select(models.VoucherLink.id).where(models.VoucherLink.source_id==source.id,models.VoucherLink.target_id==v.id))


@pytest.mark.parametrize('conflict',['hash','merchant','amount','date','order','signature','signature-type'])
def test_recovery_requires_full_source_and_financial_identity(connected,conflict):
    db,t,u,engine,conn=connected;original,refund,statement=legacy_rows(connected)
    if conflict=='hash':statement.sha256='0'*64
    elif conflict=='merchant':statement.verification={**statement.verification,'merchant_hash':'0'*64}
    elif conflict=='amount':refund.amount_fen=2
    elif conflict=='date':refund.occurred_at='2026-12-15 15:00:00'
    elif conflict=='signature':statement.verification={**statement.verification,'signature_verified':False}
    elif conflict=='signature-type':statement.verification={**statement.verification,'signature_verified':'true'}
    else:refund.order_no='CONFLICTING-REFERENCE'
    db.commit();p=svc.proposal(db,refund)
    assert not p['ready'] and getattr(matching.view(db,refund),'_matching_issues',[])
    assert refund.transaction_no==''


def test_same_hash_and_amount_do_not_choose_between_duplicate_originals(connected):
    original,refund,_=legacy_rows(connected,extra=[['ANOTHER-IN','SYNTHETIC-ALIPAY','OTHER-ORDER','2026-12-15 14:08:23','0.01','','在线支付','']])
    db,*_=connected;p=svc.proposal(db,refund)
    assert not p['ready'] and '唯一' in '；'.join(p['issues'])


def test_shared_merchant_order_cannot_override_conflicting_full_trade_numbers(connected):
    db,*_=connected
    original,refund,_=legacy_rows(connected,order='SHARED-MERCHANT-ORDER',request='SHARED-MERCHANT-ORDER')
    original.transaction_no='DIFFERENT-ALIPAY-TRANSACTION'
    voucher=original_voucher(connected,original)
    p=svc.proposal(db,refund)
    assert not p['ready'] and '没有唯一的同账户反向原交易' in p['issues'][0]
    assert p['matching']['source']['transaction_no']=='SYNTHETIC-ALIPAY'
    assert not p['matching'].get('original_voucher_id')
    assert [related.id for related in links.siblings(db,refund)]==[refund.id]
    assert [related.id for related in links.siblings(db,original)]==[original.id]
    assert svc.generate(db,[refund.id])[0]['status']=='needs_review'
    assert db.get(models.Voucher,voucher.id).status=='posted'


def test_cumulative_refunds_include_legacy_drafts(connected):
    db,t,u,engine,conn=connected
    original,refund,_=legacy_rows(connected,gross='1.00',refunded='-0.60',extra=[['SECOND-REFUND','SYNTHETIC-ALIPAY','SECOND-REQUEST','2026-12-15 14:11:02','','-0.50','交易退款','']])
    original_voucher(connected,original);assert svc.generate(db,[refund.id])[0]['status']=='draft'
    second=db.scalar(select(ExternalTransaction).where(ExternalTransaction.external_key=='ledger:SECOND-REFUND'))
    p=svc.proposal(db,second);assert not p['ready'] and '累计退款' in '；'.join(p['issues'])


def test_operator_platform_request_maps_original_and_requires_current_grant(connected,platform_order):
    db,t,u,engine,conn=connected
    refund=PaymentRefund(order_no=platform_order.order_no,tenant_id=platform_order.tenant_id,amount_fen=1,reason='合成',state='succeeded',request_key='reference-test');db.add(refund)
    platform_order.amount_fen=1;db.commit()
    original,row,_=legacy_rows(connected,trade=platform_order.provider_trade_no,order=platform_order.order_no,request=refund.id)
    info=platform.context(db,row)
    assert info['refund_request_no']==refund.id and info['platform_order_no']==platform_order.order_no
    assert next(x for x in platform.activity(db) if x['id']=='refund:'+refund.id)['ledger_matched']
    from app.alipay_merchant_models import MerchantGrant
    grant=db.scalar(select(MerchantGrant).where(MerchantGrant.tenant_id==t.id));grant.status='revoked';db.commit()
    assert platform.context(db,row) is None


def test_missing_csv_business_number_can_use_exact_operator_refund_request(connected,platform_order):
    db,t,u,engine,conn=connected
    refund=PaymentRefund(order_no=platform_order.order_no,tenant_id=platform_order.tenant_id,amount_fen=1,reason='合成',state='succeeded',request_key='missing-column');db.add(refund);platform_order.amount_fen=1;db.commit()
    original,row,statement=legacy_rows(connected,business=False,order=platform_order.order_no,request=refund.id)
    projected=matching.view(db,row)
    assert projected.transaction_no==platform_order.provider_trade_no
    assert '运营企业' in projected._matching['method']
    assert row.transaction_no==''
    source=original_voucher(connected,original,posted=True)
    assert svc.proposal(db,row)['matching']['original_voucher_id']==source.id


def test_preview_exposes_trace_but_cross_tenant_route_is_denied(connected,monkeypatch):
    db,t,u,engine,conn=connected;original,refund,_=legacy_rows(connected)
    original_voucher(connected,original,posted=False,clearing=True)
    client=http_app((db,t,u,engine),monkeypatch);client.app.include_router(router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    result=client.get('/api/transaction-feed/'+refund.id+'/preview',headers=headers)
    assert result.status_code==200 and result.json()['proposal']['matching']['original_trade_no']=='SYNTHETIC-ALIPAY'
    assert refund.transaction_no==''
    other=models.Tenant(name='合成其他企业',code='other-reference',plan='enterprise',status='active',expires_at='2099-12-31')
    db.add(other);db.flush();db.add(models.TenantMembership(tenant_id=other.id,user_id=u.id,is_tenant_admin=True));db.commit()
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,other.id)}
    assert client.get('/api/transaction-feed/'+refund.id+'/preview',headers=headers).status_code==404


def test_refund_merchant_column_may_still_be_original_order(connected,platform_order):
    db,t,u,engine,conn=connected;platform_order.amount_fen=1
    refund=PaymentRefund(order_no=platform_order.order_no,tenant_id=platform_order.tenant_id,amount_fen=1,reason='合成',state='succeeded',request_key='original-column');db.add(refund);db.commit()
    _,row,_=legacy_rows(connected,trade=platform_order.provider_trade_no,order=platform_order.order_no,request=platform_order.order_no)
    assert platform.context(db,row)['refund_request_no']==refund.id


def test_explicit_request_can_differ_from_original_merchant_order():
    raw=dict(account_log_id='REFUND',alipay_business_no='ORIGINAL-TRADE',merchant_order_no='ORIGINAL-ORDER',refund_request_no='EXPLICIT-REQUEST',trans_dt='2026-12-15 14:10:02',income='',expense='-0.01',type='交易退款')
    normalized=parser.normalized(raw,source=parser.ALIPAY_BILL)
    assert normalized['issues']==[] and normalized['raw']['refund_request_no']=='EXPLICIT-REQUEST'


def test_invalid_archive_never_turns_preview_into_server_error(connected):
    db,t,u,engine,conn=connected;original,refund,statement=legacy_rows(connected)
    statement.content=b'PK-invalid-archive';statement.sha256=svc.digest(statement.content);db.commit()
    assert not svc.proposal(db,refund)['ready']
