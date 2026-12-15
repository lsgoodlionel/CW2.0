"""独立分币金标、跨期、续费和提前收入保护；全部合成，无真实网关。"""
from datetime import date,datetime,timedelta
from decimal import Decimal
import pytest
from sqlalchemy import select
from fastapi import HTTPException
from app import models,transaction_service as svc,transaction_subscription as sub,transaction_config as cfg
from app.transaction_models import TransactionDocument,ExternalTransaction
from app.payment_models import SubscriptionGrant
from app.billing_models import PaymentRefund
from app.tenant import set_current_tenant
from tests.test_transaction_platform import connected,platform_order,receipt,keys,ledger


def test_calendar_month_gold_and_cent_conservation():
    rows=sub.periods(date(2026,12,15),date(2027,1,14),3100)
    assert [(r['month'],r['amount_fen']) for r in rows]==[('2026-12',1700),('2027-01',1400)]
    assert sum(r['amount_fen'] for r in sub.periods(date(2028,1,1),date(2028,12,31),1))==1
    assert len(sub.periods(date(2028,1,1),date(2028,12,31),1))==12
    with pytest.raises(ValueError):sub.periods(date(2026,2,2),date(2026,2,1),100)


@pytest.fixture
def subscription_case(connected,platform_order,monkeypatch):
    db,t,u,engine,conn=connected
    for code,name,category in [('2203','预收账款','liability'),('2221','应交税费','liability'),('6001','主营业务收入','profit')]:
        db.add(models.Account(tenant_id=t.id,code=code,name=name,category=category,direction='credit'))
    platform_order.plan_snapshot={**platform_order.plan_snapshot,'months':1,'replace_confirmed':True}
    platform_order.paid_at=datetime(2026,12,8,4)
    db.add(SubscriptionGrant(order_no=platform_order.order_no,before={'plan':'trial','expires_at':''},after={'plan':'standard','expires_at':'2027-01-07'}))
    db.commit();row=receipt(connected)
    data=b'synthetic invoice evidence'
    fact={'invoice_type':'BLUE','seller_tax_no':'SYNTHETIC_TAX','gross_fen':500,'net_fen':495,'tax_fen':5,'tax_rate':'1','identity_verified':True,'invoice_no':'SYN-INVOICE'}
    db.add(TransactionDocument(tenant_id=t.id,connection_id=conn.id,kind='invoice',period='2026-12-08',request_key='invoice-gold',business_ref=row.transaction_no,state='ready',content=data,sha256=svc.digest(data),verification={'invoice':fact}))
    official=b'synthetic official bill'
    claim=[row.amount_fen,row.direction,row.transaction_no,row.order_no,row.occurred_at]
    db.add(TransactionDocument(tenant_id=t.id,connection_id=conn.id,kind='official_bill',period='2026-12-08',request_key='2026-12-08',state='ready',content=official,sha256=svc.digest(official),verification={'rows':{row.external_key:claim}}))
    db.commit()
    return db,t,u,engine,conn,row,platform_order


def test_initial_receipt_is_advance_and_auto_generates_monthly_drafts(subscription_case,monkeypatch):
    db,t,u,engine,conn,row,order=subscription_case
    result=svc.generate(db,[row.id]);assert result[0]['subscription']['created']==0
    source=db.get(models.Voucher,row.voucher_id)
    assert not any(svc.account(db,e.account_id).category=='profit' for e in source.entries)
    assert sum(e.credit for e in source.entries if svc.account(db,e.account_id).name=='预收账款')==Decimal('4.95')
    assert db.query(models.Voucher).count()==1  # 收款日无收入凭证。
    source.status='posted';db.commit();monkeypatch.setattr(svc,'today',lambda:date(2027,1,31))
    assert sub.generate(db,row)['created']==2;db.commit()
    plan=sub.plan(db,row);assert plan['ready'] and sum(r['amount_fen'] for r in plan['lines'])==495
    assert len(plan['lines'])==2 and len([r for r in plan['lines'] if r['voucher_id']])==2
    assert sub.generate(db,row)['created']==0
    for part in plan['lines']:
        v=db.get(models.Voucher,part['voucher_id']);assert v.status=='draft'
        assert v.total_debit==v.total_credit==Decimal(part['amount_fen'])/100
        assert not any(svc.account(db,e.account_id).name in {'其他货币资金','应交税费'} for e in v.entries)


def test_monthly_post_requires_source_post_month_end_and_explicit_review(subscription_case,monkeypatch):
    db,t,u,engine,conn,row,order=subscription_case;svc.generate(db,[row.id]);source=db.get(models.Voucher,row.voucher_id)
    source.status='posted';db.commit();monkeypatch.setattr(svc,'today',lambda:date(2027,1,31));sub.generate(db,row);db.commit()
    source.status='draft';db.commit()
    first=sub.plan(db,row)['lines'][0];v=db.get(models.Voucher,first['voucher_id'])
    with pytest.raises(HTTPException):sub.review(db,v,u.id)
    source.status='posted';db.commit()
    monkeypatch.setattr(svc,'today',lambda:date(2026,12,20))
    with pytest.raises(HTTPException) as e:sub.review(db,v,u.id)
    assert '尚未结束' in e.value.detail
    monkeypatch.setattr(svc,'today',lambda:date(2026,12,31))
    with pytest.raises(HTTPException):svc.ensure_postable(db,v)
    assert sub.review(db,v,u.id)['ok'];svc.ensure_postable(db,v)
    v.note+=' modified';db.flush()
    with pytest.raises(HTTPException):svc.ensure_postable(db,v)


@pytest.mark.parametrize('case',['missing-invoice','missing-bill','refund','service-drift','wrong-name','revoked','wrong-net'])
def test_missing_or_changed_evidence_never_confirms_income(subscription_case,case):
    db,t,u,engine,conn,row,order=subscription_case;svc.generate(db,[row.id])
    if case=='missing-invoice':db.query(TransactionDocument).filter_by(kind='invoice').delete()
    elif case=='missing-bill':db.query(TransactionDocument).filter_by(kind='official_bill').delete()
    elif case=='refund':db.add(PaymentRefund(tenant_id=order.tenant_id,order_no=order.order_no,amount_fen=1,reason='refund',request_key='refund-block',state='succeeded'))
    elif case=='service-drift':db.get(SubscriptionGrant,order.order_no).after={'plan':'standard','expires_at':'2028-01-07'}
    elif case=='wrong-name':t.name='非运营企业'
    elif case=='revoked':
        from app.alipay_merchant_models import MerchantGrant
        db.get(MerchantGrant,t.id).status='revoked'
    else:
        for e in db.get(models.Voucher,row.voucher_id).entries:
            if svc.account(db,e.account_id).name=='预收账款':e.credit=Decimal('5.00')
    db.commit();assert not sub.plan(db,row)['ready'];assert sub.generate(db,row)['created']==0


def test_renewal_uses_actual_entitlement_extension_not_payment_date(subscription_case):
    db,t,u,engine,conn,row,order=subscription_case
    order.plan_snapshot={**order.plan_snapshot,'replace_confirmed':False}
    grant=db.get(SubscriptionGrant,order.order_no);grant.before={'plan':'standard','expires_at':'2026-12-31'};grant.after={'plan':'standard','expires_at':'2027-01-31'};db.commit()
    svc.generate(db,[row.id]);p=sub.plan(db,row)
    assert p['source']['service_start']=='2027-01-01' and p['source']['service_end']=='2027-01-31'
    assert len(p['lines'])==1 and p['lines'][0]['amount_fen']==495



def test_worker_scan_creates_only_elapsed_months_and_is_idempotent(subscription_case,monkeypatch):
    db,t,u,engine,conn,row,order=subscription_case;svc.generate(db,[row.id]);source=db.get(models.Voucher,row.voucher_id)
    source.status='posted';conn.auto_draft=True;db.commit();monkeypatch.setattr(svc,'today',lambda:date(2026,12,31))
    sub.scan(db,conn);sub.scan(db,conn)
    docs=list(db.scalars(select(TransactionDocument).where(TransactionDocument.kind=='subscription_revenue')))
    assert len(docs)==1 and docs[0].period=='2026-12'
    assert db.get(models.Voucher,docs[0].verification['voucher_id']).status=='draft'
    monkeypatch.setattr(svc,'today',lambda:date(2027,1,31));sub.scan(db,conn)
    assert db.query(TransactionDocument).filter_by(kind='subscription_revenue').count()==2


def test_deleted_monthly_draft_is_cancelled_not_automatically_recreated(subscription_case,monkeypatch):
    db,t,u,engine,conn,row,order=subscription_case;svc.generate(db,[row.id]);source=db.get(models.Voucher,row.voucher_id)
    source.status='posted';db.commit();monkeypatch.setattr(svc,'today',lambda:date(2026,12,31))
    sub.generate(db,row);db.commit();line=sub.plan(db,row)['lines'][0];v=db.get(models.Voucher,line['voucher_id'])
    sub.on_delete(db,v);db.delete(v);db.commit()
    assert sub.plan(db,row)['lines'][0]['cancelled']
    assert sub.generate(db,row)['created']==0
    with pytest.raises(HTTPException):sub.on_delete(db,source)


def test_legacy_immediate_income_override_is_rejected_for_subscription(subscription_case):
    db,t,u,engine,conn,row,order=subscription_case
    income=db.scalar(select(models.Account).where(models.Account.tenant_id==t.id,models.Account.name=='主营业务收入'))
    conn.rules=[{'kind':'交易','direction':'in','enabled':True,'account_id':income.id,'sub_account':''}]
    conn.verified_fingerprint=cfg.signature(conn);db.commit()
    result=svc.proposal(db,row)
    assert not result['ready'] and any('收款当天' in msg for msg in result['issues'])
    assert svc.generate(db,[row.id])[0]['status']!='draft'


def test_backup_maps_monthly_references_and_revokes_review(subscription_case,monkeypatch):
    from app import transaction_backup as backup
    from app.transaction_models import TransactionConnection
    db,t,u,engine,conn,row,order=subscription_case;svc.generate(db,[row.id]);source=db.get(models.Voucher,row.voucher_id)
    source.status='posted';db.commit();monkeypatch.setattr(svc,'today',lambda:date(2026,12,31));sub.generate(db,row);db.commit()
    saved=backup.export(db)
    originals={v.id:v for v in db.scalars(select(models.Voucher))}
    mapping={}
    for old,previous in originals.items():
        clone=models.Voucher(tenant_id=t.id,voucher_no='RESTORE-'+str(old),voucher_date=previous.voucher_date,status=previous.status,total_debit=previous.total_debit,total_credit=previous.total_credit)
        db.add(clone);db.flush();mapping[old]=clone
    prepared=backup.prepare(db,{'tenant_id':t.id,'tenant_transactions':saved},t.id)
    accounts={a.code:a for a in db.scalars(select(models.Account))}
    backup.restore(db,prepared,t.id,{},accounts,mapping);db.commit()
    doc=db.scalar(select(TransactionDocument).where(TransactionDocument.kind=='subscription_revenue'))
    restored=db.scalar(select(ExternalTransaction))
    assert doc.verification['source_transaction_id']==restored.id
    assert doc.verification['source_voucher_id']==mapping[source.id].id
    assert doc.business_ref==str(doc.verification['voucher_id'])
    assert doc.state=='paused' and not doc.verification['reviewed_stamp']
    assert doc.request_key==restored.id+':2026-12'
    assert svc.digest(doc.content)==doc.sha256 and not db.scalar(select(TransactionConnection)).enabled


def test_enterprise_contract_liability_and_renumbered_accounts(subscription_case,monkeypatch):
    db,t,u,engine,conn,row,order=subscription_case
    cfg.company(db).accounting_standard='企业会计准则'
    db.add(models.Account(tenant_id=t.id,code='CUSTOM-LIAB',name='合同负债',category='liability',direction='credit'))
    income=db.scalar(select(models.Account).where(models.Account.tenant_id==t.id,models.Account.name=='主营业务收入'));income.code='CUSTOM-REV'
    db.commit();result=svc.generate(db,[row.id]);assert result[0]['status']=='draft'
    source=db.get(models.Voucher,row.voucher_id);assert any(svc.account(db,e.account_id).name=='合同负债' for e in source.entries)
    source.status='posted';db.commit();monkeypatch.setattr(svc,'today',lambda:date(2026,12,31))
    assert sub.generate(db,row)['created']==1
    plan=sub.plan(db,row);monthly=db.get(models.Voucher,plan['lines'][0]['voucher_id'])
    assert {svc.account(db,e.account_id).code for e in monthly.entries}=={'CUSTOM-LIAB','CUSTOM-REV'}


def test_unbilled_finance_basis_does_not_delay_revenue_and_is_not_invoice(subscription_case,monkeypatch):
    db,t,u,engine,conn,row,order=subscription_case;svc.generate(db,[row.id])
    db.query(TransactionDocument).filter_by(kind='invoice').delete();db.commit()
    assert not sub.plan(db,row)['ready']
    basis='已由财务核实本服务适用口径及原凭证净额税额，待后续开票时交叉核验'
    assert sub.confirm_unbilled(db,row,u.id,basis)['ok'];count=db.query(models.Attachment).count()
    assert sub.confirm_unbilled(db,row,u.id,basis)['ok'] and db.query(models.Attachment).count()==count
    source=db.get(models.Voucher,row.voucher_id);source.status='posted';db.commit()
    monkeypatch.setattr(svc,'today',lambda:date(2026,12,31));assert sub.generate(db,row)['created']==1
    p=sub.plan(db,row);assert '未开票' in p['source']['tax_basis'] and p['source']['invoice_no']==''
    v=db.get(models.Voucher,p['lines'][0]['voucher_id']);assert sub.review(db,v,u.id)['ok'];svc.ensure_postable(db,v)
    for e in source.entries:
        if svc.account(db,e.account_id).name=='预收账款':e.credit=Decimal('4.96')
        if svc.account(db,e.account_id).name=='应交税费':e.credit=Decimal('0.04')
    db.commit();assert not sub.plan(db,row)['ready']
    with pytest.raises(HTTPException):svc.ensure_postable(db,v)


def test_late_verified_invoice_tax_adjustment_used_only_after_posting(subscription_case,monkeypatch):
    db,t,u,engine,conn,row,order=subscription_case
    doc=db.scalar(select(TransactionDocument).where(TransactionDocument.kind=='invoice'));doc.state='awaiting';db.commit()
    svc.generate(db,[row.id]);source=db.get(models.Voucher,row.voucher_id);source.status='posted';doc.state='ready'
    liability=db.scalar(select(models.Account).where(models.Account.tenant_id==t.id,models.Account.name=='预收账款'))
    vat=db.scalar(select(models.Account).where(models.Account.tenant_id==t.id,models.Account.name=='应交税费'))
    adjustment=models.Voucher(tenant_id=t.id,voucher_no='SYN-VAT-ADJ',voucher_date=date(2026,12,10),status='draft',total_debit=Decimal('.05'),total_credit=Decimal('.05'))
    db.add(adjustment);db.flush()
    db.add_all([models.VoucherEntry(tenant_id=t.id,voucher_id=adjustment.id,account_id=liability.id,sub_account='',debit=Decimal('.05'),credit=0,summary='净税调整'),
        models.VoucherEntry(tenant_id=t.id,voucher_id=adjustment.id,account_id=vat.id,sub_account='应交增值税',debit=0,credit=Decimal('.05'),summary='净税调整'),
        models.VoucherLink(tenant_id=t.id,source_id=adjustment.id,target_id=source.id,relation_type='invoice_adjustment')])
    doc.verification={**doc.verification,'adjustment_voucher_id':adjustment.id};db.commit()
    assert not sub.plan(db,row)['ready']
    adjustment.status='posted';db.commit();p=sub.plan(db,row)
    assert p['ready'] and p['source']['net_fen']==495 and p['source']['adjustment_voucher_ids']==[adjustment.id]
    monkeypatch.setattr(svc,'today',lambda:date(2026,12,31));assert sub.generate(db,row)['created']==1


def test_source_financial_changes_after_monthly_creation_require_adjustment(subscription_case,monkeypatch):
    from app import schemas
    db,t,u,engine,conn,row,order=subscription_case;svc.generate(db,[row.id]);source=db.get(models.Voucher,row.voucher_id)
    source.status='posted';db.commit();monkeypatch.setattr(svc,'today',lambda:date(2026,12,31));sub.generate(db,row);db.commit()
    payload=schemas.VoucherCreate(voucher_date=source.voucher_date,status='posted',customer_id=source.customer_id,
        entries=[dict(account_id=e.account_id,sub_account=e.sub_account,summary=e.summary,debit=e.debit,credit=e.credit) for e in source.entries])
    sub.protect_source_update(db,source,payload)
    payload.voucher_date=date(2026,12,9)
    with pytest.raises(HTTPException):sub.protect_source_update(db,source,payload)


def test_midterm_plan_replacement_stops_old_unrecognized_schedule(subscription_case):
    from app.payment_models import PaymentOrder
    db,t,u,engine,conn,row,order=subscription_case;svc.generate(db,[row.id])
    new=PaymentOrder(order_no='SYNTHETIC_REPLACEMENT',tenant_id=order.tenant_id,provider='alipay',config_id=order.config_id,
        amount_fen=1,plan_code='enterprise',plan_snapshot={'months':1,'replace_confirmed':True},tenant_snapshot={},
        state='paid',fulfillment='applied',paid_at=datetime(2026,12,20),provider_trade_no='NEW-TRADE',expires_at=svc.now(),idempotency_key='replace-case')
    db.add(new);db.flush();db.add(SubscriptionGrant(order_no=new.order_no,before={'plan':'standard'},after={'plan':'enterprise','expires_at':'2027-01-19'}));db.commit()
    plan=sub.plan(db,row);assert not plan['ready'] and '套餐替换' in plan['issues'][0]


@pytest.mark.parametrize('case',['same-name','same-tax','test-plan'])
def test_self_or_test_purchases_are_not_automatic_sales_revenue(subscription_case,case):
    db,t,u,engine,conn,row,order=subscription_case
    if case=='same-name':order.plan_snapshot={**order.plan_snapshot,'buyer_identity':{'company_name':cfg.company(db).name}}
    elif case=='test-plan':order.plan_snapshot={**order.plan_snapshot,'name':'支付测试套餐'}
    else:
        doc=db.scalar(select(TransactionDocument).where(TransactionDocument.kind=='invoice'))
        doc.verification={'invoice':{**doc.verification['invoice'],'buyer_tax_no':cfg.company(db).tax_number}}
    db.commit();svc.generate(db,[row.id]);assert not sub.plan(db,row)['ready']


def test_unmapped_manual_revenue_prevents_double_recognition(subscription_case):
    db,t,u,engine,conn,row,order=subscription_case;svc.generate(db,[row.id]);source=db.get(models.Voucher,row.voucher_id);source.status='posted'
    liability=db.scalar(select(models.Account).where(models.Account.tenant_id==t.id,models.Account.name=='预收账款'))
    income=db.scalar(select(models.Account).where(models.Account.tenant_id==t.id,models.Account.name=='主营业务收入'))
    manual=models.Voucher(tenant_id=t.id,voucher_no='MANUAL-SERVICE',voucher_date=date(2026,12,8),status='posted',total_debit=Decimal('1.00'),total_credit=Decimal('1.00'))
    db.add(manual);db.flush();db.add_all([
        models.VoucherEntry(tenant_id=t.id,voucher_id=manual.id,account_id=liability.id,sub_account='',debit=1,credit=0),
        models.VoucherEntry(tenant_id=t.id,voucher_id=manual.id,account_id=income.id,sub_account='',debit=0,credit=1)])
    db.commit();p=sub.plan(db,row);assert not p['ready'] and '手工结转' in p['issues'][0]
