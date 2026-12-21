"""合成交易凭证更正：原单不可变，差额草稿重新指派审批。"""
from decimal import Decimal
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from app import models, schemas, transaction_review as review, voucher_corrections as correction
from app.routers import vouchers, workflow
from app import transaction_amend as amend
from tests.test_transaction_review_workflow import assigned, decision
from tests.test_transaction_connections import connected
from tests.test_payments import ledger, keys


def posted(assigned):
    db,t,u,e,c,emp,row,v=assigned
    review.request(db,v,u)
    review.decide(db,v,u,decision(review.context(db,v,u),continue_after_review=True,confirmed_posting=True))
    assert v.status=='posted'
    return v


def test_confirmation_empty_draft_idempotency_and_immutable_original(assigned):
    db,t,u,e,c,emp,row,v=assigned
    with pytest.raises(HTTPException):correction.create(db,v,u,'核实原单后调整科目归属',True)
    posted(assigned);original=[(x.account_id,x.debit,x.credit) for x in v.entries]
    with pytest.raises(HTTPException):correction.create(db,v,u,'核实原单后调整科目归属',False)
    draft=correction.create(db,v,u,'核实原单后调整科目归属',True);db.commit()
    assert not draft.entries and draft.status=='draft' and draft.total_debit==0
    assert correction.create(db,v,u,'核实原单后调整科目归属',True).id==draft.id
    assert correction.origin_for(db,draft).id==v.id
    assert [(x.account_id,x.debit,x.credit) for x in v.entries]==original
    assert row.voucher_id==v.id and row.reviewed_at
    link=db.scalar(select(models.VoucherLink).where(models.VoucherLink.source_id==draft.id))
    with pytest.raises(HTTPException,match='审计'):vouchers.delete_link(link.id,db)



def test_discard_empty_adjustment_keeps_original_audit_and_number(assigned):
    from types import SimpleNamespace

    db, _, user, _, _, _, source, original = assigned
    posted(assigned)
    original_id = original.id
    approval_id = original.workflow_instance_id
    draft = correction.create(db, original, user, '误从旧入口创建空白草稿', True)
    db.commit()
    draft_id, draft_no, draft_date = draft.id, draft.voucher_no, draft.voucher_date
    next_no = vouchers._next_voucher_no(db, draft_date)
    assert amend.state(db, draft, user)['can_discard_empty']
    with pytest.raises(HTTPException, match='原凭证仍受保护'):
        vouchers.delete_voucher(original_id, db)
    db.rollback()
    vouchers.delete_voucher(draft_id, db, SimpleNamespace(state=SimpleNamespace(user=user)))
    assert db.get(models.Voucher, draft_id) is None
    assert db.get(models.Voucher, original_id).workflow_instance_id == approval_id
    assert source.voucher_id == original_id
    assert vouchers._next_voucher_no(db, draft_date) == next_no
    log = db.scalar(select(models.OperationLog).where(models.OperationLog.action == correction.DISCARD_ACTION))
    assert (log.entity_id, log.operator) == (str(original_id), user.username)
    assert log.summary.startswith(draft_no + ' ')

def test_saved_adjustment_reapproved_and_original_unchanged(assigned):
    db,t,u,e,c,emp,row,v=assigned;posted(assigned)
    original=[(x.account_id,x.debit,x.credit) for x in v.entries];old_inst=v.workflow_instance_id
    draft=correction.create(db,v,u,'核实归期后做差额重分类调整',True);db.commit()
    expense=models.Account(code='6602',name='管理费用',category='profit',direction='debit');db.add(expense);db.commit()
    payload=schemas.VoucherCreate(voucher_date=v.voucher_date,note='差额更正合成依据',status='draft',entries=[
        dict(account_id=expense.id,summary='调整',debit=Decimal('0.01'),credit=0),
        dict(account_id=v.entries[1].account_id,summary='调整',debit=0,credit=Decimal('0.01'))])
    vouchers.update_voucher(draft.id,payload,db)
    with pytest.raises(HTTPException,match='指定人员'):vouchers.update_voucher(draft.id,payload.model_copy(update={'status':'posted'}),db)
    with pytest.raises(HTTPException, match='只允许作废'):
        vouchers.delete_voucher(draft.id, db)
    db.rollback()
    vouchers.submit_voucher(draft.id,db,u)
    assert draft.status=='draft' and draft.workflow_instance_id!=old_inst
    inst=db.get(models.WorkflowInstance,draft.workflow_instance_id);task=inst.tasks[0]
    with pytest.raises(HTTPException,match='指定人员'):workflow._act(task.id,True,'合成审批',db,None)
    with pytest.raises(HTTPException,match='明确确认'):workflow._act(task.id,True,'已核原单附件、差额和归期',db,u)
    workflow._act(task.id,True,'已核原单附件、差额和归期',db,u,True,correction.stamp(db,draft))
    assert draft.status=='posted' and v.status=='posted' and v.workflow_instance_id==old_inst
    assert [(x.account_id,x.debit,x.credit) for x in v.entries]==original
    with pytest.raises(HTTPException,match='不能改写'):vouchers.update_voucher(draft.id,payload,db)


def test_changed_basis_rejected_then_withdraw_resubmits(assigned):
    db,t,u,e,c,emp,row,v=assigned;posted(assigned)
    draft=correction.create(db,v,u,'重新核实来源与更正差额',True)
    account=models.Account(code='6602',name='管理费用',category='profit',direction='debit');db.add(account);db.flush()
    draft.entries=[models.VoucherEntry(line_no=1,account_id=account.id,summary='合成调整',debit=1,credit=0),models.VoucherEntry(line_no=2,account_id=v.entries[1].account_id,summary='合成调整',debit=0,credit=1)]
    draft.total_debit=1;draft.total_credit=1;db.commit()
    vouchers.submit_voucher(draft.id,db,u);inst=db.get(models.WorkflowInstance,draft.workflow_instance_id)
    draft.entries[0].summary='提交后的变动';db.flush()
    with pytest.raises(HTTPException,match='提交后变化'):correction.guard(db,draft)
    amend.withdraw(db,draft,u,'需要撤回更正并重新核对分录',True);db.commit()
    assert inst.status=='cancelled' and not draft.workflow_instance_id
    vouchers.submit_voucher(draft.id,db,u);assert draft.workflow_instance_id!=inst.id


def test_adjustment_cannot_duplicate_original_cash_and_pauses_automatic_allocations(assigned):
    db,t,u,e,c,emp,row,v=assigned;posted(assigned)
    draft=correction.create(db,v,u,'核对调整不得重复原流水资金',True)
    draft.entries=[models.VoucherEntry(line_no=i+1,account_id=x.account_id,summary='不能复制资金',debit=x.debit,credit=x.credit) for i,x in enumerate(v.entries)]
    draft.total_debit=v.total_debit;draft.total_credit=v.total_credit;db.commit()
    with pytest.raises(HTTPException,match='另记原流水资金'):correction.guard(db,draft)
    from app.transaction_subscription import ledger_source
    with pytest.raises(ValueError,match='关联更正'):ledger_source(db,row,v,None)
