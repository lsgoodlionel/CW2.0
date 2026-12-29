"""申请人与付款人分离、企业显式政策及来源归属的隔离回归。"""
from types import SimpleNamespace
from decimal import Decimal
import pytest
from fastapi import HTTPException
from app import models
from app.company_staff import apply_staff
from app.intake_expense_defaults import prepare, overview
from tests.test_intake_reconcile import ledger  # noqa: F401

ADMIN=SimpleNamespace(is_super_admin=True)


def configure(db):
    company=db.query(models.CompanyInfo).one()
    employee=models.Employee(tenant_id=1,employee_no='E001',name='合成申请人',status='active')
    db.add(employee);db.flush()
    company.intake_claimant_employee_id=employee.id
    company.intake_employee_advance=True
    db.flush()
    return company,employee


def rows(*docs):
    return [dict(document_ids=[d.id for d in docs],action=None)]


def test_policy_only_creates_draft_and_retries_never_duplicate(ledger):
    db,doc,invoice=ledger
    company,employee=configure(db)
    order=doc('order',order_no='ORDER123',total_amount='200.00',payment_method='个人支付')
    docs=[invoice,order];plan=rows(*docs);index={d.id:d for d in docs}
    result=prepare(db,1,plan,index,ADMIN)
    assert len(result)==1 and result[0]['status']=='claim_draft'
    claim=db.get(models.ExpenseClaim,result[0]['expense_claim_id'])
    assert claim.applicant_employee_id==employee.id and claim.total_amount==Decimal('200')
    assert claim.status=='draft' and claim.voucher_id is None and claim.workflow_instance_id is None
    assert len(claim.items)==1 and claim.items[0].account_id is None
    assert len(claim.attachments)==2 and all(d.expense_claim_id==claim.id for d in docs)
    assert '实际付款人' in claim.note and '未提交审批' in claim.note
    assert prepare(db,1,plan,index,ADMIN)==[]
    assert db.query(models.ExpenseClaim).count()==1 and db.query(models.Voucher).count()==0
    assert overview(db,1)['ready']


@pytest.mark.parametrize('case',['off','inactive','foreign','wrong_buyer','conflict','red','order_amount','corporate','overlap','sales','no_permission'])
def test_unsafe_or_unconfigured_cases_do_not_become_claims(ledger,case):
    db,doc,invoice=ledger
    company,employee=configure(db)
    order=doc('order',order_no='ORDER123',total_amount='200.00')
    fields=dict(invoice.extracted_fields)
    admin=ADMIN
    if case=='off':company.intake_employee_advance=False
    elif case=='inactive':employee.status='inactive'
    elif case=='foreign':order.extracted_fields={**order.extracted_fields,'currency':{'value':'USD'}}
    elif case=='wrong_buyer':fields['buyer_tax_id']={'value':'OTHER'}
    elif case=='sales':fields['seller_tax_id']={'value':'BUYER'}
    elif case=='conflict':fields['description']={'value':'A','conflicts':['B']}
    elif case=='red':fields['total_amount']={'value':'-200'}
    elif case=='order_amount':order.extracted_fields={**order.extracted_fields,'total_amount':{'value':'199'}}
    elif case=='corporate':order.extracted_fields={**order.extracted_fields,'payment_method':{'value':'对公转账'}}
    elif case=='no_permission':admin=None
    invoice.extracted_fields=fields;db.flush()
    docs=[invoice,order];plan=rows(*docs)
    if case=='overlap':plan*=2
    assert prepare(db,1,plan,{d.id:d for d in docs},admin)==[]
    assert db.query(models.ExpenseClaim).count()==0 and db.query(models.Voucher).count()==0


def test_configuration_rejects_missing_other_tenant_or_inactive_applicant(ledger):
    db,_,_=ledger
    company,employee=configure(db)
    for value in (None,employee.id+1000):
        with pytest.raises(HTTPException):
            apply_staff(db,company,dict(intake_employee_advance=True,intake_claimant_employee_id=value))
    employee.status='inactive';db.flush()
    with pytest.raises(HTTPException):
        apply_staff(db,company,dict(intake_employee_advance=True,intake_claimant_employee_id=employee.id))
    assert not overview(db,2)['ready']


def test_paid_order_confirmation_routes_once_to_opt_in_claim(ledger):
    from app.intake_router import ReconcileApply, UploadSelection, complete_upload, reconcile_apply, reconcile_preview
    from tests.test_intake_reconcile import _paid_book_group

    db, doc, _ = ledger
    company, employee = configure(db)
    invoice, order = _paid_book_group(doc)
    payload = UploadSelection(document_ids=[invoice.id, order.id], include_related=True)
    row = reconcile_preview(payload, db, ADMIN)[0]
    assert row["prepare_advance"]
    confirm = ReconcileApply(document_ids=row["document_ids"], token=row["token"], expected_prepare_advance=True)
    company.intake_employee_advance = False
    with pytest.raises(HTTPException, match="报销政策"):
        reconcile_apply(confirm, db, ADMIN)
    company.intake_employee_advance = True
    result = reconcile_apply(confirm, db, ADMIN)
    claim = db.get(models.ExpenseClaim, result["expense_claim_id"])
    assert claim.applicant_employee_id == employee.id and claim.status == "draft"
    assert claim.workflow_instance_id is None and claim.voucher_id is None
    assert claim.total_amount == Decimal("34.60") and len(claim.attachments) == 2
    assert "独立银行回单" in claim.note and claim.items[0].account_id
    assert complete_upload(payload, db, ADMIN)["expense_claim_id"] == claim.id
    assert db.query(models.Voucher).count() == 0 and db.query(models.ExpenseClaim).count() == 1
