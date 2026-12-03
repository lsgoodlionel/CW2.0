"""用合成、无身份信息的单据验证联合结算与拒绝条件。"""
from decimal import Decimal

import pytest

from app import models
from app.intake_service import _document_type, extract_text_fields
from app.intake_settlement import settlement_groups, settlement_issue, settlement_proposal
from app.intake_settlement_fields import lease_columns
from tests.test_intake_reconcile import ledger  # noqa: F401


def setup(db):
    expense = db.query(models.Account).filter_by(code="6602").one()
    for i, name in enumerate(("通讯费", "邮电通讯费", "车辆费用", "租赁费", "办公费")):
        db.add(models.SubAccount(tenant_id=1, account_id=expense.id, name=name, code=f"6602{50+i}"))
    db.add(models.Customer(tenant_id=1, name="经办人甲", tax_number=""))
    db.flush()


def bill(doc, number, description, total, **extra):
    return doc("invoice", buyer_name="本企业", buyer_tax_id="BUYER", seller_name="供应商",
               seller_tax_id="SELLER", invoice_no=number, issued_on="2026-10-30",
               total_amount=total, description=description, invoice_type="普通发票", **extra)


def bank(doc, description, target="经办人甲", **extra):
    return doc("payment", transaction_on="2026-10-31", payer_name="本企业", payee_name=target,
               description=description, transaction_no="TX100001", receipt_no="RX100001",
               service_period="2026-10", transaction_amount="300.00", **extra)


def test_payment_with_shared_order_allocates_each_bill_and_rejects_partial(ledger):
    db, doc, _ = ledger
    setup(db)
    bills = [bill(doc, str(i), "办公用品", value, order_no="SHARED01", tax_amount="0")
             for i, value in enumerate(("120", "180"), 10000001)]
    pay = bank(doc, "办公用品", "供应商", order_no="SHARED01")
    docs = [*bills, pay]
    assert settlement_groups(db, docs) == [docs]
    result = settlement_proposal(db, docs)
    assert result and result["ready_to_save"]
    assert sum(Decimal(e["credit"]) for e in result["entries"]) == 300
    assert [Decimal(e["debit"]) for e in result["entries"] if Decimal(e["debit"])] == [120, 180]
    assert not settlement_proposal(db, [bills[0], pay])
    assert not settlement_groups(db, [*docs, doc("acceptance", order_no="SHARED01")])
    pay.extracted_fields = {**pay.extracted_fields, "transaction_amount": {"value": "150"}}
    assert not settlement_proposal(db, docs)


def test_printed_reimbursement_reconciles_lines_and_actual_payee(ledger):
    db, doc, _ = ledger
    setup(db)
    fields = extract_text_fields("""费用审批打印单
报销单号：BX300001
申请人
经办人甲
部门
行政
报销金额
¥300.00
报销事由
2026年10月车辆油费
报销明细
1 车辆油费 管理费用 车辆费用 120.00
2 车辆油费 管理费用 车辆费用 180.00
合计
300.00
报销审批记录
部门审批 通过
财务审批 通过""", "pdf")
    assert _document_type(fields, []) == "expense_claim"
    claim = doc("expense_claim", **{k: v["value"] for k, v in fields.items()})
    bills = [bill(doc, str(i), "车用汽油", value, net_amount=value, tax_amount="0")
             for i, value in enumerate(("120", "180"), 10000001)]
    pay = bank(doc, "报销车辆油费")
    docs = [*bills, claim, pay]
    assert settlement_groups(db, docs) == [docs]
    result = settlement_proposal(db, docs)
    assert result and len(result["entries"]) == 3
    assert not settlement_proposal(db, docs[1:])
    assert "逐笔" in settlement_issue(docs[1:])
    assert "还缺 1 张票，合计 120.00 元" in settlement_issue(docs[1:])
    claim.extracted_fields = {**claim.extracted_fields, "claimant_name": {"value": "他人"}}
    assert not settlement_proposal(db, docs)
    assert "委托代领" in settlement_issue(docs)


@pytest.mark.parametrize("reason", ["正常", "退款", "跨期", "冲突"])
def test_reimbursed_telecom_requires_exact_month_and_payment(ledger, reason):
    db, doc, _ = ledger
    setup(db)
    fields = extract_text_fields("普通发票\n*电信服务*通信服务费\n合计 ¥300.00 *\n账期:202610 收款人：某人", "pdf")
    inv = bill(doc, "11000001", "通信服务费", "300.00", tax_display="星号",
               service_period=fields["service_period"]["value"], billing_type=fields["billing_type"]["value"])
    pay = bank(doc, "报销通讯费" + reason)
    if reason == "跨期":
        pay.extracted_fields = {**pay.extracted_fields, "service_period": {"value": "2026-08"}}
    if reason == "冲突":
        pay.warnings = ["核对"]
    result = settlement_proposal(db, [inv, pay])
    assert bool(result) == (reason == "正常")
    if result:
        assert result["customer_name"] == "经办人甲"
        assert result["entries"][0]["sub_account"] == "通讯费"


def test_separate_yuan_blocks_require_consistent_exempt_lease_totals():
    data = [(0, 0, "代开发票普通发票有形动产经营租赁免税"), (390, 100, "小写"),
            (400, 100, "¥"), (405, 100, "1 2 . 0 0"), (400, 120, "¥"),
            (405, 120, "12.00"), (550, 120, "* * *")]
    fields = {}
    lease_columns(fields, data, 1)
    assert fields["total_amount"]["value"] == "12.00"
    assert "tax_amount" not in fields
    data[-2] = (405, 120, "11.00")
    fields = {}
    lease_columns(fields, data, 1)
    assert not fields


def test_cross_batch_reimbursement_rechecks_originals_and_blocks_overlap(ledger):
    from app.intake_router import UploadSelection, complete_upload
    db, doc, _ = ledger
    setup(db)
    inv = bill(doc, "21000001", "通信服务费", "300.00", tax_display="星号",
               service_period="2026-10", billing_type="通信月结账单")
    pay = bank(doc, "报销通讯费")
    payload = UploadSelection(document_ids=[pay.id], include_related=True)
    result = complete_upload(payload, db, None)
    assert result["status"] == "draft", result
    assert set(result["document_ids"]) == {inv.id, pay.id}
    voucher = db.get(models.Voucher, result["voucher_id"])
    assert voucher.status == "draft" and len(voucher.attachments) == 2
    assert complete_upload(payload, db, None)["voucher_id"] == voucher.id


def test_later_payment_preserves_existing_accrual(ledger):
    from app.intake_router import UploadSelection, complete_upload
    db, doc, _ = ledger
    setup(db)
    inv = bill(doc, "31000001", "通信服务费", "300.00", tax_display="星号",
               service_period="2026-10", billing_type="通信月结账单")
    first = complete_upload(UploadSelection(document_ids=[inv.id]), db, None)
    assert first["status"] == "draft"
    pay = bank(doc, "报销通讯费")
    result = complete_upload(UploadSelection(document_ids=[pay.id], include_related=True), db, None)
    assert result["status"] == "review"
    assert result["prior_voucher_ids"] == [first["voucher_id"]]
    assert not pay.voucher_id and db.query(models.Voucher).count() == 1


def test_vehicle_requires_explicit_approved_policy_and_keeps_detail(ledger):
    from app.financial_rules import FinancialRule
    db, doc, _ = ledger
    setup(db)
    inv = bill(doc, "41000001", "有形动产经营租赁", "300.00", tax_display="免税", net_amount="300.00",
               service_period="2026-10", billing_type="车辆租赁")
    pay = bank(doc, "车辆租赁费", "供应商")
    assert not settlement_proposal(db, [inv, pay])
    rule = FinancialRule(tenant_id=1, name="车租按月费用化", version=1, company_tax_id="BUYER",
        status="approved", signal="车辆租赁", event="payment_confirmed", role="buyer",
        rationale="仅本期已付款管理用车", lines=[
            dict(side="debit", account_code="6602", amount_basis="gross", sub_account_name="车辆费用"),
            dict(side="credit", account_code="1002", amount_basis="gross")])
    db.add(rule)
    db.flush()
    result = settlement_proposal(db, [inv, pay])
    assert result and result["entries"][0]["sub_account"] == "车辆费用"
    assert result["matched_rule"]["source"] == "tenant"
    rule.status = "retired"
    db.flush()
    assert not settlement_proposal(db, [inv, pay])
