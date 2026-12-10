"""独立销售企业授权、票面事实、异步草稿更新；合成网关与文件。"""
from types import SimpleNamespace
from decimal import Decimal
from sqlalchemy import select
import pytest
from tests.test_payments import ledger,keys,APP,PID
from tests.test_transaction_connections import connected,cash
from tests.test_transaction_alipay_sales import imported,sales_chart,posted_sale
from app import models,transaction_service as svc,transaction_documents as documents,transaction_provider as provider,transaction_invoices as invoices
from app.transaction_models import TransactionDocument
from app.tenant import set_current_tenant,get_current_tenant


def queued(c):
    db,t,u,e,conn=c
    request=SimpleNamespace(id='SYNTHETIC_INVOICE',issuer_snapshot=dict(seller_name='合成企业',tax_no='SYNTHETIC_TAX',product_id='2026000000000001',app_id=APP,merchant_id=PID),provider_apply_id='APPLY_SYNTHETIC',buyer={'name':'合成购买方','tax_no':'BUYER_SYNTHETIC'},invoice_no='SYNTHETIC_BLUE',amount_fen=500)
    invoices.queue_owned_invoice(db,request,SimpleNamespace(provider_trade_no='TRADE_001',order_no='ORDER_001'));db.commit()
    return db.scalar(select(TransactionDocument).where(TransactionDocument.kind=='invoice'))


def gateway(monkeypatch,doc,**changes):
    r=doc.verification['request'];calls=[]
    data=dict(code='10000',outer_apply_id=r['outer_apply_id'],invoice_apply_id=r['invoice_apply_id'],product_id=r['product_id'],tax_no=r['seller_tax_no'],seller_name=r['seller_name'],seller_tax_no=r['seller_tax_no'],buyer_name=r['buyer_name'],buyer_tax_no=r['buyer_tax_no'],invoice_no=r['invoice_no'],invoice_status='INVOICE_SUCCESS',invoice_type='BLUE',invoice_amount='5.00',invoice_amount_without_tax='4.70',invoice_tax_amount='.30',trade_list=[{'trade_no':r['trade_no'],'invoice_amount':'5.00'}],pdf_file_url='https://files.alipay.net/synthetic.pdf')
    data.update(changes)
    def fake(identity,material,method,biz):
        assert method==invoices.METHOD
        calls.append(identity);return data,'{}'
    monkeypatch.setattr(provider,'call',fake);monkeypatch.setattr(provider,'invoice_pdf',lambda url:b'%PDF-1.7\nSYNTHETIC_ONLY')
    return calls


def test_seller_query_updates_draft_clears_review_and_idempotent(connected,monkeypatch):
    db,t,u,e,c=connected;sales_chart(db,t.id)
    row=imported(connected,cash(type='交易',direction='in',trans_amount='5',trans_memo='本期技术咨询服务'))
    svc.generate(db,[row.id]);svc.review(db,row,u.id,confirmed_business=True)
    doc=queued(connected);calls=gateway(monkeypatch,doc);documents.fetch(db,doc.id);db.refresh(doc)
    assert doc.state=='ready' and calls and not row.voucher_fingerprint
    v=db.get(models.Voucher,row.voucher_id)
    assert {x.credit for x in v.entries if x.credit}=={Decimal('4.70'),Decimal('.30')}
    assert any('SYNTHETIC_BLUE' in x.summary for x in v.entries)
    svc.review(db,row,u.id,confirmed_business=True);svc.ensure_postable(db,v)
    assert db.scalar(select(models.Attachment).where(models.Attachment.kind=='invoice')).voucher_id==v.id
    documents.fetch(db,doc.id);assert len(calls)==1


def test_posted_keeps_entries_and_creates_only_adjustment_draft(connected,monkeypatch):
    db,t,u,e,c=connected;row=posted_sale(connected);v=db.get(models.Voucher,row.voucher_id)
    before=[(x.id,x.debit,x.credit,x.summary) for x in v.entries]
    doc=queued(connected);gateway(monkeypatch,doc);documents.fetch(db,doc.id);db.refresh(doc)
    assert doc.state=='ready' and before==[(x.id,x.debit,x.credit,x.summary) for x in v.entries] and v.status=='posted'
    adjustment=db.get(models.Voucher,doc.verification['adjustment_voucher_id'])
    assert adjustment.status=='draft' and adjustment.total_debit==adjustment.total_credit==Decimal('.25')
    assert c.settings_json['funds_account_id'] not in {x.account_id for x in adjustment.entries}
    documents.fetch(db,doc.id);assert db.query(models.Voucher).count()==2


def test_advance_invoice_splits_liability_vat_without_revenue(connected,monkeypatch):
    db,t,u,e,c=connected;sales_chart(db,t.id)
    row=imported(connected,cash(type='交易',direction='in',trans_amount='5',trans_memo='软件订阅下月开始'))
    svc.generate(db,[row.id]);doc=queued(connected);gateway(monkeypatch,doc);documents.fetch(db,doc.id);db.refresh(doc)
    assert doc.state=='ready'
    names={db.get(models.Account,x.account_id).name:x.credit for x in db.get(models.Voucher,row.voucher_id).entries}
    assert names['预收账款']==Decimal('4.70') and names['应交税费']==Decimal('.30') and '主营业务收入' not in names


def test_buyer_context_and_missing_authorization(connected):
    db,t,u,e,c=connected
    set_current_tenant(t.id+1);queued(connected);assert get_current_tenant()==t.id+1
    set_current_tenant(t.id);doc=db.scalar(select(TransactionDocument).where(TransactionDocument.kind=='invoice'))
    assert doc and doc.tenant_id==t.id
    db.delete(doc);c.verified_fingerprint='';db.commit();assert queued(connected) is None


@pytest.mark.parametrize('change',[{'seller_tax_no':'WRONG'},{'invoice_tax_amount':'.31'},{'trade_list':[{'trade_no':'WRONG','invoice_amount':'5'}]},{'invoice_amount_without_tax':'NaN'}])
def test_mismatch_retains_draft_without_attachment(connected,monkeypatch,change):
    db,t,u,e,c=connected;sales_chart(db,t.id)
    row=imported(connected,cash(type='交易',direction='in',trans_amount='5',trans_memo='技术咨询'))
    svc.generate(db,[row.id]);doc=queued(connected);gateway(monkeypatch,doc,**change);documents.fetch(db,doc.id);db.refresh(doc)
    assert doc.state!='ready' and not list(db.scalars(select(models.Attachment).where(models.Attachment.kind=='invoice')))


def test_official_pdf_rejects_private_and_redirect_hosts():
    for url in ['http://files.alipay.net/x.pdf','https://127.0.0.1/x','https://alipay.net.evil.test/x','https://u:p@files.alipay.net/x','https://files.alipay.net:444/x']:
        with pytest.raises(ValueError):provider.invoice_pdf(url)


@pytest.mark.parametrize('wrong', ['', 'blue', 'tax', 'buyer'])
def test_red_signed_query_for_selected_refund(connected, monkeypatch, wrong):
    db,t,u,e,c = connected
    original = posted_sale(connected)
    blue = queued(connected)
    gateway(monkeypatch, blue, invoice_amount_without_tax='4.95', invoice_tax_amount='.05',
            trade_list=[{'trade_no':original.transaction_no}])
    documents.fetch(db, blue.id)
    assert blue.state == 'ready'
    refund = imported(connected, cash(account_log_id='RED_REFUND', orig_trade_no=original.transaction_no,
        type='退款', direction='out', trans_amount='2.50', trans_memo='部分退款'))
    svc.generate(db, [refund.id])
    red = invoices.queue_red(db, refund, 'RED_REQUEST', u.username)
    gateway(monkeypatch, blue, outer_apply_id='RED_REQUEST', invoice_apply_id='RED_APPLY', invoice_type='RED',
        invoice_no='RED_1', related_blue_invoice_no='OTHER' if wrong=='blue' else 'SYNTHETIC_BLUE',
        buyer_tax_no='OTHER' if wrong=='buyer' else 'BUYER_SYNTHETIC', invoice_amount='-2.50',
        invoice_amount_without_tax='-2.47' if wrong=='tax' else '-2.48', invoice_tax_amount='-.03' if wrong=='tax' else '-.02',
        trade_list=[{'trade_no':original.transaction_no}])
    documents.fetch(db, red.id)
    db.refresh(red)
    assert (red.state == 'ready') == (not wrong)
    if not wrong:
        assert documents.invoice_matches(red, refund) and not documents.invoice_matches(red, original)
        assert db.scalar(select(models.Attachment.id).where(models.Attachment.voucher_id==refund.voucher_id, models.Attachment.kind=='invoice'))
        assert db.get(models.Voucher,refund.voucher_id).status == 'draft'
        svc.review(db, refund, u.id)
