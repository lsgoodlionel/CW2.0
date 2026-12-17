"""交易草稿撤回/往来确认：只用合成账套，不修改已入账原记录。"""
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from app import models, auth_svc, transaction_review as review, transaction_service as svc
from app import transaction_amend as amend, transaction_customer as customers, voucher_approval as approval
from app.tenant import set_current_tenant
from app.transaction_router import router
from tests.test_transaction_review_workflow import assigned, decision
from tests.test_transaction_connections import connected
from tests.test_payments import ledger, keys, http_app


INFO = dict(buyer_name='合成买方（企业）', name_basis='合成订单抬头快照', legal_name_available=True)


@pytest.fixture
def buyer(assigned, monkeypatch):
    monkeypatch.setattr(customers, 'buyer_infos', lambda db,v: [INFO])
    return assigned


def test_customer_generation_only_matches_and_does_not_create(assigned):
    db,t,u,e,c,emp,row,v = assigned
    assert customers.automatic(db,INFO) is None
    assert db.query(models.Customer).count() == 0
    party=models.Customer(name='合成买方(企业)',party_type='enterprise');db.add(party);db.commit()
    assert customers.automatic(db,INFO) == party.id
    party.is_active=False;db.commit();assert customers.automatic(db,INFO) is None


def test_ambiguous_or_wrong_type_names_are_not_automatically_selected(assigned):
    db,t,u,e,c,emp,row,v = assigned
    a=models.Customer(name=INFO['buyer_name'],party_type='supplier');db.add(a);db.commit()
    assert customers.automatic(db,INFO) is None
    b=models.Customer(name=INFO['buyer_name'],party_type='enterprise');db.add(b);db.commit()
    assert customers.automatic(db,INFO) is None
    assert customers.automatic(db,{**INFO,'name_conflict':True}) is None


def test_missing_customer_requires_assigned_reviewer_explicit_confirmation(buyer):
    db,t,u,e,c,emp,row,v = buyer
    review.request(db,v,u);state=review.context(db,v,u)
    assert state['customer_resolution']['status']=='missing'
    with pytest.raises(HTTPException,match='勾选|候选'):review.decide(db,v,u,decision(state))
    assert db.query(models.Customer).count()==0
    result=review.decide(db,v,u,decision(state,confirmed_customer=True,customer_stamp=state['customer_resolution']['stamp']))
    assert result['reviewed'] and v.status=='draft'
    party=db.get(models.Customer,v.customer_id)
    assert party.name==INFO['buyer_name'] and party.party_type=='enterprise'
    assert row.voucher_fingerprint==svc.fingerprint(db,v)
    assert review.context(db,v,u)['customer_resolution']['status']=='current'
    assert review.decide(db,v,u,decision(state))['existing'] and db.query(models.Customer).count()==1


def test_same_review_can_confirm_customer_and_continuously_post(buyer):
    db,t,u,e,c,emp,row,v=buyer
    review.request(db,v,u);state=review.context(db,v,u)
    result=review.decide(db,v,u,decision(state,confirmed_customer=True,customer_stamp=state['customer_resolution']['stamp'],continue_after_review=True,confirmed_posting=True))
    assert result['continuation']['status']=='posted' and v.customer_id
    assert row.voucher_fingerprint==svc.fingerprint(db,v)


def test_exact_existing_customer_joins_review_without_duplicate(buyer):
    db,t,u,e,c,emp,row,v=buyer
    party=models.Customer(name=INFO['buyer_name'],party_type='enterprise');db.add(party);db.commit()
    review.request(db,v,u);state=review.context(db,v,u)
    assert state['customer_resolution']['status']=='matched'
    review.decide(db,v,u,decision(state,customer_stamp=state['customer_resolution']['stamp']))
    assert v.customer_id==party.id and db.query(models.Customer).count()==1


def test_changed_customer_candidate_rejects_stale_confirmation(buyer):
    db,t,u,e,c,emp,row,v=buyer
    review.request(db,v,u);state=review.context(db,v,u)
    db.add(models.Customer(name=INFO['buyer_name'],party_type='enterprise'));db.commit()
    with pytest.raises(HTTPException,match='候选'):review.decide(db,v,u,decision(state,confirmed_customer=True,customer_stamp=state['customer_resolution']['stamp']))
    assert not v.customer_id and not row.reviewed_at


def test_foreign_customer_never_matches(assigned):
    db,t,u,e,c,emp,row,v=assigned
    other=models.Tenant(name='另一合成企业',code='other-buyer');db.add(other);db.commit()
    db.add(models.Customer(tenant_id=other.id,name=INFO['buyer_name'],party_type='enterprise'));db.commit()
    assert customers.automatic(db,INFO) is None


def test_pending_business_approval_can_withdraw_with_history_and_resubmit(assigned):
    db,t,u,e,c,emp,row,v=assigned
    review.request(db,v,u);review.decide(db,v,u,decision(review.context(db,v,u),continue_after_review=True))
    old=db.get(models.WorkflowInstance,v.workflow_instance_id);assert old.status=='pending'
    with pytest.raises(HTTPException,match='确认'):amend.withdraw(db,v,u,'修改摘要并重新提交审核',False)
    amend.withdraw(db,v,u,'修改摘要并重新提交审核',True);db.commit()
    assert old.status=='cancelled' and all(task.result=='cancelled' for task in old.tasks)
    assert not v.workflow_instance_id and not row.reviewed_at and not row.voucher_fingerprint
    from app.transaction_lifecycle import history
    record=history(db,row)[-1];assert record['action']=='amend_requested' and record['voucher']['workflow_instance_id']==old.id
    assert amend.withdraw(db,v,u,'再次检查可修改草稿状态',True)['existing']
    review.request(db,v,u);review.decide(db,v,u,decision(review.context(db,v,u),continue_after_review=True))
    assert v.workflow_instance_id!=old.id


def test_approved_but_unposted_legacy_link_detaches_without_erasing_result(assigned):
    db,t,u,e,c,emp,row,v=assigned
    review.request(db,v,u);review.decide(db,v,u,decision(review.context(db,v,u),continue_after_review=True))
    old=db.get(models.WorkflowInstance,v.workflow_instance_id);old.status='approved'
    for task in old.tasks:task.result='approved'
    db.commit()
    amend.withdraw(db,v,u,'旧审批结束但尚未入账需修改',True);db.commit()
    assert old.status=='approved' and not v.workflow_instance_id
    assert v.status=='draft' and not row.voucher_fingerprint


def test_posted_record_is_not_implicitly_unposted_or_deleted(assigned):
    db,t,u,e,c,emp,row,v=assigned
    review.request(db,v,u);review.decide(db,v,u,decision(review.context(db,v,u),continue_after_review=True,confirmed_posting=True))
    ident=v.workflow_instance_id
    with pytest.raises(HTTPException,match='已入账'):amend.withdraw(db,v,u,'已经入账申请修改必须更正',True)
    assert v.status=='posted' and v.workflow_instance_id==ident and row.reviewed_at


def test_http_permissions_and_foreign_voucher_are_enforced(assigned,monkeypatch):
    db,t,u,e,c,emp,row,v=assigned
    client=http_app((db,t,u,e),monkeypatch);client.app.include_router(router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    assert client.get(f'/api/vouchers/{v.id}/amend-state',headers=headers).status_code==200
    assert client.post(f'/api/vouchers/{v.id}/withdraw-for-edit',headers=headers,json={'reason':'用于合成撤回修改验证','confirmed':False}).status_code==422
    assert client.get('/api/vouchers/999999/amend-state',headers=headers).status_code==404
