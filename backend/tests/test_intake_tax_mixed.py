"""混合税费缴款与年度汇算调增，全部使用合成数据。"""
from datetime import date
from decimal import Decimal
import json

import pytest

from app import models
from app.intake_draft_proposal import draft_proposal
from app.intake_router import DocumentSelection, reconcile_preview
from app.intake_service import extract_text_fields, validation_warnings
from app.intake_tax_settlement import tax_proposal
from app.tax_report import compute_a105000, compute_annual_rows
from tests.test_intake_reconcile import ledger  # noqa: F401
from tests.test_intake_tax_settlement import taxes  # noqa: F401

SLIP = """税收电子缴款书
纳税人名称：本企业
纳税人识别号：AAAAAAAAAAAAAAAAAA
缴款日期：2026-12-01
收款国库：本地国库
缴款序号：PAY0000123
税款明细
税种 税款所属期 实缴金额 原计提凭证号
印花税 2026-11 10.00 记-202611-001
城市维护建设税 2026-11 5.00 记-202611-002
税收滞纳金 2026-11 0.50 -
实缴金额合计：15.50"""


@pytest.fixture()
def mixed(taxes):
    db, doc, origin, tax, receipt = taxes
    accounts = {a.code: a for a in db.query(models.Account)}
    detail = models.SubAccount(tenant_id=1, account_id=accounts["2221"].id, code="222102", name="应交城市维护建设税")
    late = models.SubAccount(tenant_id=1, account_id=accounts["6711"].id, code="671101", name="税收滞纳金")
    db.add_all([detail, late])
    db.flush()
    second = models.Voucher(tenant_id=1, voucher_no="记-202611-002", voucher_date=date(2026, 11, 30),
                            status="posted", note="计提城市维护建设税", total_debit=5, total_credit=5)
    second.entries = [
        models.VoucherEntry(tenant_id=1, line_no=1, account_id=accounts["6403"].id, debit=5),
        models.VoucherEntry(tenant_id=1, line_no=2, account_id=detail.account_id,
                            sub_account=detail.name, sub_account_id=detail.id, credit=5),
    ]
    db.add(second)
    tax.extracted_fields = extract_text_fields(SLIP, "pdf")
    tax.warnings = validation_warnings(tax.extracted_fields)
    receipt.extracted_fields = dict(receipt.extracted_fields, transaction_amount={"value": "15.50"})
    db.flush()
    return db, doc, origin, second, tax, receipt


def test_mixed_preview_and_reconcile(mixed):
    db, doc, first, second, tax, receipt = mixed
    assert not tax.warnings
    rows = reconcile_preview(DocumentSelection(document_ids=[receipt.id]), db, None)
    assert len(rows) == 1 and rows[0]["action"] == "draft", rows
    result = draft_proposal(db, [tax.id, receipt.id])
    assert result["ready_to_save"], result
    assert result == rows[0]["proposal"]
    assert [op["origin_voucher_id"] for op in result["settlement_operations"]] == [first.id, second.id]
    assert [op["source_entry_id"] for op in result["settlement_operations"]] == [
        first.entries[1].id, second.entries[1].id]
    assert [entry["sub_account"] for entry in result["entries"]] == [
        "应交印花税", "应交城市维护建设税", "税收滞纳金", "示例银行"]
    assert [entry["debit"] for entry in result["entries"]] == ["10.00", "5.00", "0.50", "0"]
    assert result["entries"][-1]["credit"] == "15.50"
    assert "不得税前扣除" in result["entries"][2]["summary"]
    assert result["tax_adjustments"][0]["entry_index"] == 2
    assert result["tax_adjustments"][0]["deductible"] is False


def test_labeled_rows_use_independent_periods_and_references(mixed):
    db, doc, _, _, tax, receipt = mixed
    source = SLIP.replace("印花税 2026-11 10.00 记-202611-001",
                          "税种：印花税 所属期：2026-11 金额：10.00 原计提凭证号：记-202611-001")
    source = source.replace("城市维护建设税 2026-11 5.00 记-202611-002",
                            "税种：城市维护建设税 所属期：2026-11-01至2026-11-30 金额：5.00 原计提凭证号：记-202611-002")
    tax.extracted_fields = extract_text_fields(source, "pdf")
    assert "accrual_voucher_no" not in tax.extracted_fields
    assert not validation_warnings(tax.extracted_fields)
    assert tax_proposal(db, [tax, receipt])["ready_to_save"]


@pytest.mark.parametrize("replace,with_value", [
    ("15.50", "16.50"), ("5.00 记-202611-002", "5.00"), ("滞纳金", "罚款"),
    ("税收滞纳金", "服务费"), ("10.00", "-10.00"), ("税收滞纳金 2026-11 0.50 -", "税收滞纳金 2026-11 0.50 记-202611-003"),
    ("税款明细", "税款明细\n混入其他 0.10"), ("税款明细", "分期缴款\n税款明细"),
])
def test_malformed_rows_block_whole_document(replace, with_value):
    fields = extract_text_fields(SLIP.replace(replace, with_value), "pdf")
    assert "tax_items" not in fields and validation_warnings(fields)


@pytest.mark.parametrize("error", ["ref", "category", "mismatch", "foreign", "pending", "duplicate",
                                    "late_period", "origin_credit", "inactive", "other_bank", "paid", "tamper"])
def test_conflicts_return_no_partial_entries(mixed, error):
    db, doc, first, second, tax, receipt = mixed
    if error in ("ref", "category", "late_period"):
        before, after = {"ref": ("记-202611-002", "记-202611-001"),
                         "category": ("城市维护建设税", "印花税"),
                         "late_period": ("税收滞纳金 2026-11", "税收滞纳金 2026-10")}[error]
        tax.extracted_fields = extract_text_fields(SLIP.replace(before, after), "pdf")
    elif error == "tamper":
        tax.extracted_fields = dict(tax.extracted_fields, tax_items={"value": json.dumps([{}, {}])})
    elif error == "mismatch":
        receipt.extracted_fields = dict(receipt.extracted_fields, transaction_amount={"value": "15.00"})
    elif error == "foreign":
        second.tenant_id = 2
    elif error == "pending":
        second.status = "draft"
    elif error == "duplicate":
        doc("payment", transaction_no="BANK1234567")
    elif error == "origin_credit":
        second.entries[1].credit = 6
    elif error == "inactive":
        db.query(models.SubAccount).filter_by(name="税收滞纳金").one().is_active = False
    elif error == "other_bank":
        receipt.extracted_fields = dict(receipt.extracted_fields, payee_name={"value": "其他国库"})
    elif error == "paid":
        db.add(models.VoucherLink(tenant_id=1, source_id=first.id, target_id=second.id, relation_type="write_off"))
    db.flush()
    result = tax_proposal(db, [tax, receipt])
    assert result["missing"] and not result["ready_to_save"] and not result["entries"]
    assert not result["settlement_operations"]


def test_late_fee_annual_positive_net_and_manual_override(mixed):
    db, _, _, _, _, _ = mixed
    expense = db.query(models.Account).filter_by(code="6711").one()
    bank = db.query(models.Account).filter_by(code="1002").one()

    def add(amount, status="posted", detail="税收滞纳金", year=2026, tenant=1):
        row = models.Voucher(tenant_id=tenant, voucher_no=f"调整{amount}", voucher_date=date(year, 12, 20),
                             status=status, total_credit=abs(amount), total_debit=abs(amount))
        row.entries = [
            models.VoucherEntry(tenant_id=tenant, account_id=expense.id, sub_account=detail, line_no=1,
                                debit=max(amount, 0), credit=max(-amount, 0)),
            models.VoucherEntry(tenant_id=tenant, account_id=bank.id, line_no=2, debit=max(-amount, 0), credit=max(amount, 0)),
        ]
        db.add(row)
        db.flush()

    def check(amount):
        lines = {row[0]: row for row in compute_a105000(db, 2026)}
        assert lines["20"][2:6] == (amount, 0, amount, 0)
        assert lines["12"][4] == lines["46"][4] == amount
        assert next(row[3] for row in compute_annual_rows(db, 2026) if str(row[0]) == "20") == amount

    add(10, status="draft")
    add(40, detail="合同违约金")
    add(50, year=2025)
    add(60, tenant=2)
    check(0)
    add(Decimal("4.35"))
    add(Decimal("-0.35"))
    check(4)
    db.add(models.TaxAdjustment(tenant_id=1, year=2026, line_no="20", book_amount=7, add_amount=7))
    db.flush()
    check(7)


@pytest.mark.parametrize("tamper", [False, True])
def test_mixed_tax_upload_review_post_and_adjustment(mixed, tamper):
    from fastapi import HTTPException
    from app.intake_router import complete_upload, UploadSelection
    from app.intake_guard import ensure_postable, review_voucher

    db, _, first, second, tax, receipt = mixed
    selection = UploadSelection(document_ids=[receipt.id], include_related=True)
    result = complete_upload(selection, db, None)
    links = db.query(models.VoucherLink).filter_by(relation_type="write_off").all()
    assert {link.target_id for link in links} == {first.id, second.id}, result
    assert len({link.source_id for link in links}) == 1
    draft = db.get(models.Voucher, links[0].source_id)
    assert complete_upload(selection, db, None)["existing"]
    assert {r[0]: r for r in compute_a105000(db, 2026)}["20"][4] == 0
    if tamper:
        draft.entries[2].sub_account = "合同违约金"
        db.flush()
        with pytest.raises(HTTPException) as exc:
            review_voucher(db, draft.id, None)
        assert exc.value.status_code == 409
        return
    review_voucher(db, draft.id, None)
    ensure_postable(db, draft)
    draft.status = "posted"
    db.flush()
    amount = Decimal("0.50")
    assert {r[0]: r for r in compute_a105000(db, 2026)}["20"][2:6] == (amount, 0, amount, 0)
    assert next(r[3] for r in compute_annual_rows(db, 2026) if str(r[0]) == "20") == amount


def test_receipt_late_fee_summary_requires_exact_late_fee_row(mixed):
    db, _, _, _, tax, receipt = mixed
    text = ("银行回单\n付款人：本企业\n收款人：本地国库\n交易金额：15.50\n交易日期：2026-12-01"
            "\n交易状态：成功\n交易流水：BANK1234567\n缴款序号：PAY0000123\n付款人开户行：示例银行总行\n交易摘要：税款及滞纳金")
    receipt.extracted_fields = extract_text_fields(text, "pdf")
    assert tax_proposal(db, [tax, receipt])["ready_to_save"]
    receipt.extracted_fields = extract_text_fields(text.replace("15.50", "15.00"), "pdf")
    tax.extracted_fields = extract_text_fields(
        SLIP.replace("税收滞纳金 2026-11 0.50 -\n", "").replace("15.50", "15.00"), "pdf")
    assert not tax_proposal(db, [tax, receipt])["ready_to_save"]


@pytest.mark.parametrize('kind,taxpayer,detail_name',[
    ('增值税','small','应交增值税'),('增值税','general','未交增值税'),
    ('消费税','general','应交消费税'),('房产税','general','应交房产税'),
    ('城镇土地使用税','general','应交城镇土地使用税'),('车船税','general','应交车船税'),
    ('资源税','general','应交资源税'),('土地增值税','general','应交土地增值税'),
    ('契税','general','应交契税'),('环境保护税','general','应交环境保护税')])
def test_additional_declared_tax_kinds_use_exact_original(mixed,kind,taxpayer,detail_name):
    db,doc,first,second,tax,receipt=mixed
    company=db.query(models.CompanyInfo).one()
    company.taxpayer_kind=taxpayer
    first.note='计提'+kind
    source=first.entries[1]
    sub=db.get(models.SubAccount,source.sub_account_id)
    sub.name=detail_name
    source.sub_account=detail_name
    tax.extracted_fields=extract_text_fields(SLIP.replace('印花税',kind),'pdf')
    db.flush()
    result=draft_proposal(db,[tax.id,receipt.id])
    assert result['ready_to_save'],result['missing']
    assert result['entries'][0]['sub_account']==detail_name
