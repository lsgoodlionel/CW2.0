"""开户行归属、大小写交叉验证及本账套历史明细的边界。"""
from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models
from app.database import Base
from app import intake_draft_proposal  # noqa: F401  注册规则和反馈模型
from app.intake_bank import bank_detail, posted_fee_detail
from app.intake_models import IntakeDocument
from app.intake_service import extract_text_fields, validation_warnings
from app.tenant import get_current_tenant, set_current_tenant


@pytest.fixture
def ledger():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    previous = get_current_tenant()
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            company = models.CompanyInfo(tenant_id=1, name="测试企业")
            bank = models.Account(tenant_id=1, code="1002", name="银行存款", direction="debit", category="asset")
            db.add_all([company, bank])
            db.flush()
            for i, title in enumerate(["样本银行", "对手银行", "基本户"], 1):
                db.add(models.SubAccount(tenant_id=1, account_id=bank.id, name=title, code=f"10020{i}"))
            db.flush()
            yield db, company, bank
    finally:
        set_current_tenant(previous)
        engine.dispose()


def payment(db, number, branch="某分支行", tenant=1, owner="测试企业", account="123456789", txn=None):
    text = f"""电子回单
交易流水：TXN{txn or number}00
回单编号：RCPT{number}00
交易日期：2026-10-01
付款人：{owner}
付款账号：{account}
付款开户行：{branch}
收款人：往来单位
收款开户行：对手银行测试支行
交易金额(小写)：CNY12.34
交易金额(大写)：人民币壹拾贰元叁角肆分"""
    row = IntakeDocument(tenant_id=tenant, document_type="payment", original_name="test", stored_path="test",
                         mime_type="application/pdf", sha256=f"{number:064d}", size_bytes=128,
                         extracted_fields=extract_text_fields(text, "test"), warnings=[])
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize("upper,amount", [
    ("人民币壹分", "0.01"), ("人民币陆角整", "0.60"), ("壹拾贰元整", "12.00"),
    ("贰万零捌佰元零壹分", "20800.01"), ("壹亿叁仟万伍佰零壹圆叁角", "130000501.30"),
])
def test_amount_case_consistency(upper, amount):
    text = f"电子回单\n交易金额(大写)：{upper}\n"
    assert "transaction_amount" not in extract_text_fields(text, "pdf")
    fields = extract_text_fields(text + "交易金额(小写)：" + amount, "pdf")
    assert not validation_warnings(fields)
    conflict = extract_text_fields(text + "交易金额(小写)：99.99", "pdf")
    assert validation_warnings(conflict) and conflict["transaction_amount"]["conflicts"][0]["value"] == amount


def test_own_branch_only_and_profile(ledger):
    db, company, bank = ledger
    doc = payment(db, 1, "样本银行华东支行")
    assert bank_detail(db, doc, company, bank) == "样本银行"
    short = payment(db, 2)
    assert not bank_detail(db, short, company, bank)
    company.bank_name, company.bank_account = "样本银行东区支行", "123456789"
    assert bank_detail(db, short, company, bank) == "样本银行"
    company.bank_name = "对手银行分行"
    assert not bank_detail(db, doc, company, bank)
    company.bank_name = ""
    db.query(models.SubAccount).filter_by(name="样本银行").one().is_active = False
    db.flush()
    assert not bank_detail(db, doc, company, bank)


def test_same_account_requires_independent_consensus(ledger):
    db, company, bank = ledger
    doc = payment(db, 1)
    payment(db, 2, "样本银行甲支行")
    payment(db, 3, "样本银行甲支行", txn=2)
    payment(db, 4, "样本银行甲支行", tenant=2)
    payment(db, 5, "样本银行甲支行", owner="其他企业")
    payment(db, 6, "样本银行甲支行", account="987654321")
    assert not bank_detail(db, doc, company, bank)
    payment(db, 7, "样本银行甲支行")
    assert bank_detail(db, doc, company, bank) == "样本银行"
    payment(db, 8, "对手银行甲支行")
    assert not bank_detail(db, doc, company, bank)


def test_fee_detail_uses_only_earlier_postings(ledger):
    db, company, bank = ledger
    fee = models.Account(tenant_id=1, code="6603", name="财务费用", direction="debit", category="profit")
    db.add(fee)
    db.flush()
    db.add(models.SubAccount(tenant_id=1, account_id=fee.id, code="660301", name="手续费"))
    doc = payment(db, 1)

    def posting(i, name="手续费", status="posted", month=9):
        db.add(models.Voucher(tenant_id=1, voucher_no=str(i), voucher_date=date(2026, month, i), status=status,
            entries=[models.VoucherEntry(tenant_id=1, account_id=fee.id, debit=10, sub_account=name)]))
        db.flush()

    posting(1)
    posting(2)
    posting(3, status="draft")
    posting(4, month=11)
    assert not posted_fee_detail(db, doc, fee)
    posting(5)
    assert posted_fee_detail(db, doc, fee) == "手续费"
    posting(6, name="银行手续费")
    assert not posted_fee_detail(db, doc, fee)


def fee_pair(db, company):
    from app.seed_accounts import ACCOUNTS
    from app.seed_financial_rules import seed_financial_rule_presets

    company.tax_number = "BUYER123"
    db.add(models.Customer(tenant_id=1, name="样本银行华东分行", tax_number="SELLER123"))
    for code, name, category, direction in ACCOUNTS:
        if code != "1002":
            account = models.Account(tenant_id=1, code=code, name=name, category=category, direction=direction)
            db.add(account)
            if code == "6603":
                db.flush()
                db.add(models.SubAccount(tenant_id=1, account_id=account.id, name="银行手续费", code="660301"))
    seed_financial_rule_presets(db)
    receipt = payment(db, 1, "样本银行华东支行")
    raw = {k: v for k, v in receipt.extracted_fields.items() if not k.startswith("payee")}
    receipt.extracted_fields = {**raw, "bank_kind": {"value": "企业银行收费"},
                                "bank_service": {"value": "企业银行服务费"}}
    values = dict(description="金融服务 银行", invoice_no="20266688", seller_name="样本银行华东分行",
                  seller_tax_id="SELLER123", buyer_tax_id=company.tax_number, buyer_name=company.name,
                  issued_on="2026-10-12", net_amount="12.00", tax_amount="0.34", total_amount="12.34",
                  invoice_type="普通发票")
    invoice = IntakeDocument(tenant_id=1, document_type="invoice", original_name="test", stored_path="test",
                             mime_type="application/pdf", sha256="b"*64, size_bytes=128,
                             extracted_fields={k: {"value": v} for k,v in values.items()}, warnings=[])
    db.add(invoice)
    db.flush()
    return invoice, receipt


def test_financial_invoice_and_service_fee_are_one_expense(ledger):
    from app.intake_fee_group import fee_groups, fee_proposal

    db, company, bank = ledger
    invoice, receipt = fee_pair(db, company)
    assert fee_groups(db, [receipt, invoice]) == [[invoice, receipt]]
    proposal = fee_proposal(db, [receipt, invoice])
    assert proposal and not proposal["ready_to_save"] and proposal["can_confirm_gross"]
    assert fee_proposal(db, [receipt, invoice], gross_confirmed=True)["ready_to_save"]
    company.taxpayer_kind = "small"
    db.flush()
    result = fee_proposal(db, [invoice, receipt])
    assert result["ready_to_save"] and len(result["entries"]) == 2
    assert result["voucher_date"] == "2026-10-01" and result["invoice_date"] == "2026-10-12"
    assert result["document_ids"] == [invoice.id, receipt.id]
    assert result["entries"][0]["debit"] == result["entries"][1]["credit"] == "12.34"
    assert result["entries"][1]["sub_account"] == "样本银行"
    db.query(models.Customer).one().is_active = False
    db.flush()
    assert not fee_proposal(db, [invoice, receipt])["ready_to_save"]


def test_fee_group_rejects_conflict_shared_and_ambiguous(ledger):
    from app.intake_fee_group import fee_groups, fee_proposal, fee_issues

    db, company, bank = ledger
    invoice, receipt = fee_pair(db, company)
    fields = invoice.extracted_fields
    for key, value in [("issued_on", "2026-11-01"), ("transaction_no", "other"),
                       ("total_amount", "24.68"), ("tax_amount", "0.03"), ("invoice_type", "专用发票"),
                       ("seller_name", "对手银行"), ("buyer_tax_id", "NOTBUYER"), ("claim_no", "BX111")]:
        invoice.extracted_fields = {**fields, key: {"value": value}}
        assert not fee_groups(db, [invoice, receipt]), key
        assert fee_proposal(db, [invoice, receipt], gross_confirmed=True) is None
    invoice.extracted_fields = fields
    other = payment(db, 2, "样本银行华东分行")
    other.extracted_fields = {**receipt.extracted_fields, "transaction_no":{"value":"TXN200"},
                              "receipt_no":{"value":"RCPT200"}}
    assert not fee_groups(db, [invoice, receipt, other])
    assert "共用" in fee_issues([invoice, receipt, other])[0]
    assert "补传" in fee_issues([invoice])[0]
    invoice.extracted_fields = {**fields, "transaction_no":{"value":"TXN200"}}
    assert fee_groups(db, [invoice, receipt, other]) == [[invoice, other]]


def test_fee_upload_stores_both_sources_once(ledger, tmp_path, monkeypatch):
    import hashlib
    from app import attach_svc
    from app.intake_router import UploadSelection, complete_upload

    db, company, bank = ledger
    monkeypatch.setattr(attach_svc, "upload_root", lambda: tmp_path)
    invoice, receipt = fee_pair(db, company)
    company.taxpayer_kind = "small"
    for d in (invoice, receipt):
        path = tmp_path / f"{d.id}.pdf"
        path.write_bytes(path.name.encode())
        d.stored_path = str(path)
        d.size_bytes = path.stat().st_size
        d.sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    db.flush()
    payload = UploadSelection(document_ids=[receipt.id, invoice.id], include_related=True)
    result = complete_upload(payload, db, None)
    assert result["status"] == "draft", result
    assert complete_upload(payload, db, None)["existing"]
    voucher = db.query(models.Voucher).one()
    assert len(voucher.attachments) == 2 and len(voucher.entries) == 2
