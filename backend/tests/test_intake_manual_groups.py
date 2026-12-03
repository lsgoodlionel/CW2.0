from datetime import date
import hashlib
import io
import json
import zipfile
import pytest
from fastapi import HTTPException
from app import models
from app.intake_manual_groups import ManualSelection,ManualConfirmation,manual_preview,manual_confirm,manual_groups,cancel_group,MARKER
from app.intake_router import complete_upload,UploadSelection
from app.intake_guard import review_voucher
from tests.test_intake_reconcile import ledger


def confirm(db,ids,reason='已经核对同一笔采购业务'):
    request=ManualSelection(document_ids=ids,reason=reason)
    plan=manual_preview(request,db,None)
    return plan,manual_confirm(ManualConfirmation(**request.model_dump(),token=plan['token']),db,None)


def paid(doc,order=True):
    return doc('payment',payer_name='本企业',payee_name='供应商',payer_tax_id='BUYER',payee_tax_id='SELLER',
        transaction_amount='200.00',transaction_on='2026-11-20',transaction_status='成功',
        receipt_no='RCPT123456',transaction_no='TX12345678',**({'order_no':'ORDER123'} if order else {}))


def test_confirm_missing_group_survives_and_supplement_completes(ledger):
    db,doc,invoice=ledger
    record=doc('acceptance',order_no='ORDER123',buyer_name='本企业',seller_name='供应商',
        acceptance_no='AC123456',acceptance_on='2026-11-20',total_amount='200',acceptance_status='合格')
    plan,result=confirm(db,[invoice.id,record.id])
    assert plan['action']=='related' and result['status']=='related'
    assert manual_groups(db,None)[0]['document_ids']==[invoice.id,record.id]
    assert db.query(models.Voucher).count()==0
    pay=paid(doc)
    saved=complete_upload(UploadSelection(document_ids=[pay.id],include_related=True),db,None)
    assert saved['status']=='draft',saved
    voucher=db.get(models.Voucher,saved['voucher_id'])
    assert len(voucher.attachments)==3 and voucher.total_debit==200
    assert review_voucher(db,voucher.id,None).fingerprint
    assert complete_upload(UploadSelection(document_ids=[pay.id]),db,None)['existing']


def test_human_relation_does_not_invent_missing_tax_or_business_fact(ledger):
    db,doc,invoice=ledger
    invoice.extracted_fields={**invoice.extracted_fields,'description':{'value':'办公用品'},'order_no':{'value':''}}
    invoice.extracted_fields.pop('tax_amount')
    pay=paid(doc,False)
    plan,result=confirm(db,[invoice.id,pay.id],'核对发票与付款回单属于同一笔')
    assert plan['action']=='related' and result['issues']
    assert db.query(models.Voucher).count()==0
    assert len(manual_groups(db,None))==1
    cancel_group(result['group_id'],db,None)
    assert manual_groups(db,None)==[]


def test_human_relation_with_complete_payment_can_save_without_shared_number(ledger):
    db,doc,invoice=ledger
    invoice.extracted_fields={**invoice.extracted_fields,'description':{'value':'通信服务费'},'order_no':{'value':''}}
    pay=paid(doc,False)
    plan,result=confirm(db,[invoice.id,pay.id],'核对发票与付款回单属于同一笔')
    assert plan['action']=='draft' and result['status']=='draft',plan
    assert len(db.get(models.Voucher,result['voucher_id']).attachments)==2


def test_stale_preview_and_cross_tenant_blocked(ledger):
    db,doc,invoice=ledger
    order=doc('order',order_no='ORDER123',total_amount='200')
    request=ManualSelection(document_ids=[invoice.id,order.id],reason='核对订单属于该发票')
    plan=manual_preview(request,db,None)
    order.extracted_fields={**order.extracted_fields,'total_amount':{'value':'300'}}
    with pytest.raises(HTTPException):manual_confirm(ManualConfirmation(**request.model_dump(),token=plan['token']),db,None)
    order.tenant_id=2;db.flush()
    with pytest.raises(HTTPException):manual_preview(request,db,None)


def test_reference_existing_voucher_only_adds_attachment(ledger):
    db,doc,invoice=ledger
    original=models.Voucher(tenant_id=1,voucher_no='原-100',voucher_date=date(2026,11,20),status='posted',note='保持原分录')
    db.add(original);db.flush()
    invoice.voucher_id=original.id;invoice.status='assigned'
    other=doc('order',order_no='ORDER123')
    plan,result=confirm(db,[invoice.id,other.id],'已经核对原凭证补充订单')
    assert plan['action']=='attach' and result['status']=='attached'
    assert db.query(models.Voucher).count()==1 and original.note=='保持原分录'
    assert other.voucher_id==original.id


def test_manual_relation_restore_resolves_members_by_hash(ledger,monkeypatch,tmp_path):
    from app.routers import data_io
    from app.config import settings
    from app.tenant import install_tenant_isolation
    install_tenant_isolation()
    db,doc,invoice=ledger
    other=doc('order',order_no='ORDER123')
    _,saved=confirm(db,[invoice.id,other.id])
    monkeypatch.setattr(settings,'upload_dir',str(tmp_path))
    marker=invoice.extracted_fields[MARKER]
    with zipfile.ZipFile(io.BytesIO(data_io.build_backup_zip(db))) as archive:
        payload=json.loads(archive.read('data.json'))
        db.expunge_all()
        data_io._restore(db,archive,payload)
    restored=manual_groups(db,None)
    assert len(restored)==1 and restored[0]['group_id']==marker['group_id']
    assert len(restored[0]['document_ids'])==2


def test_manual_confirm_retry_returns_same_draft(ledger):
    db,doc,invoice=ledger
    invoice.extracted_fields={**invoice.extracted_fields,'description':{'value':'通信服务费'},'order_no':{'value':''}}
    pay=paid(doc,False)
    request=ManualSelection(document_ids=[invoice.id,pay.id],reason='经核对原件属于同一笔业务')
    plan=manual_preview(request,db,None)
    confirmation=ManualConfirmation(**request.model_dump(),token=plan['token'])
    first=manual_confirm(confirmation,db,None)
    again=manual_confirm(confirmation,db,None)
    assert first['voucher_id']==again['voucher_id'] and again['existing']
    assert db.query(models.Voucher).count()==1


def test_journal_copy_locates_existing_record_without_rebooking(ledger):
    from app.intake_service import extract_text_fields,_document_type
    db,doc,invoice=ledger
    voucher=models.Voucher(tenant_id=1,voucher_no='记-202611-123',voucher_date=date(2026,11,20),
        status='posted',total_debit=200,total_credit=200)
    db.add(voucher);db.flush()
    fields=extract_text_fields('记账凭证\n单位名称：本企业\n凭证编号：记-202611-123\n凭证日期：2026-11-20\n借方合计：200.00\n贷方合计：200.00','test')
    assert _document_type(fields,[])=='journal_reference'
    copy=doc('journal_reference',**{k:v['value'] for k,v in fields.items()})
    plan,result=confirm(db,[invoice.id,copy.id],'核对记账凭证副本及原发票')
    assert plan['action']=='attach' and result['voucher_id']==voucher.id
    assert db.query(models.Voucher).count()==1


from tests.test_intake_tax_settlement import taxes


def test_manual_association_preserves_tax_specialist_checks(taxes):
    db,doc,origin,tax,pay=taxes
    plan,result=confirm(db,[tax.id,pay.id],'经核对缴款书与银行回单属于同一缴款')
    assert plan['action']=='draft' and result['origin_voucher_id']==origin.id
    assert db.query(models.VoucherLink).one().target_id==origin.id
