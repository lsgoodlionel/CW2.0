"""科目标签变化只刷新已验证结算来源，不能把旧错误重新签成有效。"""
from copy import deepcopy
from decimal import Decimal
import pytest
from fastapi import HTTPException
from app import models
from app.account_migration_snapshots import prepare as migration_prepare,finish
from app.intake_guard import review_voucher,ensure_postable,WRITE_OFF_MARKER,_write_off_snapshot
from app.intake_router import _save_reconciled_draft
from app.intake_installment import build
from app.intake_models import IntakeDocument
from app.settlement_operations import used,MARKER,find_line,guard
from tests.test_settlement_operations import prepare
from tests.test_intake_reconcile import ledger
from tests.test_intake_tax_settlement import taxes
from app.intake_tax_settlement import tax_proposal


def test_partial_posted_and_pending_remain_traceable_but_pending_review_is_revoked(ledger):
    db,doc,origin,pay=prepare(ledger)
    ids=[]
    for n,value in ((1,'30'),(2,'40')):
        receipt=pay(n,value);proposal,_=build(db,[receipt],origin.voucher_no,'分次付款')
        result=_save_reconciled_draft(db,[receipt.id],proposal)
        current=db.get(models.Voucher,result['voucher_id']);review_voucher(db,current.id,None)
        if n==1:current.status='posted';db.commit()
        ids.append(current.id)
    origin,line=find_line(db,1,origin.voucher_no,1)
    assert used(db,1,origin,line)==(Decimal(30),Decimal(40))
    account=db.query(models.Account).filter_by(code='6602').one()
    state=migration_prepare(db,1,[account.id])
    assert len(state['valid'])==2 and not state['needs_review']
    account.code='5602';db.flush();result=finish(db,state);db.commit()
    assert len(result['refreshed_documents'])==2 and result['invalidated_reviews']==[ids[1]]
    assert used(db,1,origin,line)==(Decimal(30),Decimal(40))
    pending=db.get(models.Voucher,ids[1]);docs=db.query(IntakeDocument).filter_by(voucher_id=pending.id).all()
    assert guard(db,pending,docs)
    with pytest.raises(HTTPException):ensure_postable(db,pending)
    review_voucher(db,pending.id,None);ensure_postable(db,pending)


@pytest.mark.parametrize('tamper',['origin','plan'])
def test_tampered_partial_marker_is_not_resigned(ledger,tamper):
    db,doc,origin,pay=prepare(ledger)
    receipt=pay(1,'30');proposal,_=build(db,[receipt],origin.voucher_no,'分次付款')
    _save_reconciled_draft(db,[receipt.id],proposal)
    fields=deepcopy(receipt.extracted_fields)
    if tamper=='origin':fields[MARKER][0]['fingerprint']='invalid-before-migration'
    else:fields['_settlement_plan']='invalid-before-migration'
    receipt.extracted_fields=fields;db.commit()
    account=db.query(models.Account).filter_by(code='6602').one()
    state=migration_prepare(db,1,[account.id]);assert not state['valid'] and state['needs_review']
    before=deepcopy(receipt.extracted_fields)
    account.code='5602';db.flush();result=finish(db,state);db.commit()
    assert receipt.extracted_fields==before and not result['refreshed_documents']
    with pytest.raises(HTTPException):used(db,1,origin,origin.entries[0])


def test_full_writeoff_survives_pure_code_change_and_revokes_pending_review(taxes):
    db,doc,origin,tax,pay=taxes
    result=_save_reconciled_draft(db,[tax.id,pay.id],tax_proposal(db,[tax,pay]))
    current=db.get(models.Voucher,result['voucher_id']);review_voucher(db,current.id,None)
    affected=origin.entries[0].account
    state=migration_prepare(db,1,[affected.id]);assert len(state['valid'])==1 and not state['needs_review']
    old=tax.extracted_fields[WRITE_OFF_MARKER]
    affected.code='NEW-'+affected.code;db.flush();result=finish(db,state);db.commit()
    assert tax.extracted_fields[WRITE_OFF_MARKER]!=old
    assert _write_off_snapshot(db,current,[tax,pay],current)
    assert result['invalidated_reviews']==[current.id]
    review_voucher(db,current.id,None);ensure_postable(db,current)


def test_invalid_full_marker_is_left_invalid(taxes):
    db,doc,origin,tax,pay=taxes
    result=_save_reconciled_draft(db,[tax.id,pay.id],tax_proposal(db,[tax,pay]))
    tax.extracted_fields={**tax.extracted_fields,WRITE_OFF_MARKER:'tampered'};db.commit()
    affected=origin.entries[0].account
    state=migration_prepare(db,1,[affected.id]);assert not state['valid'] and state['needs_review']
    affected.code='NEW-'+affected.code;db.flush();finish(db,state);db.commit()
    assert tax.extracted_fields[WRITE_OFF_MARKER]=='tampered'
    current=db.get(models.Voucher,result['voucher_id'])
    with pytest.raises(HTTPException):_write_off_snapshot(db,current,[tax,pay],current)


def test_concurrent_business_edit_blocks_refresh_instead_of_resigning(ledger):
    db,doc,origin,pay=prepare(ledger)
    receipt=pay(1,'30');proposal,_=build(db,[receipt],origin.voucher_no,'分次付款')
    _save_reconciled_draft(db,[receipt.id],proposal)
    account=db.query(models.Account).filter_by(code='6602').one()
    state=migration_prepare(db,1,[account.id])
    account.code='5602';origin.note='business changed too';db.flush()
    with pytest.raises(HTTPException,match='业务字段已变化'):finish(db,state)


def test_real_migration_endpoint_flow_refreshes_final_not_temporary_account_codes(ledger):
    from app.account_migration import preview,apply
    db,doc,origin,pay=prepare(ledger)
    receipt=pay(1,'30');proposal,_=build(db,[receipt],origin.voucher_no,'分次付款')
    saved=_save_reconciled_draft(db,[receipt.id],proposal)
    voucher=db.get(models.Voucher,saved['voucher_id']);review_voucher(db,voucher.id,None)
    account=db.query(models.Account).filter_by(code='6602').one()
    plan=preview(db,1);result=apply(db,1,plan['token'],[account.id],True)
    assert account.code=='5602'
    assert result['snapshots']['refreshed_documents']==[receipt.id]
    assert used(db,1,origin,origin.entries[0])==(Decimal(0),Decimal(30))
    assert guard(db,voucher,[receipt])
    review_voucher(db,voucher.id,None);ensure_postable(db,voucher)
