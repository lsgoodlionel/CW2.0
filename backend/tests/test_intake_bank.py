"""单边银行回单须能唯一指向本企业、本次交易及适用的账户类型。"""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.intake_bank import bank_context, bank_detail
from app.intake_models import IntakeDocument
from app.models import Account, CompanyInfo, SubAccount
from app.tenant import set_current_tenant, get_current_tenant


@pytest.fixture
def setup():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    previous = get_current_tenant()
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            company = CompanyInfo(tenant_id=1, name="样本企业（上海）", bank_account="100000011")
            db.add(company)
            db.flush()
            yield db, company
    finally:
        set_current_tenant(previous)
        engine.dispose()


def _receipt(db, tenant=1, interest=False, **changes):
    values = {
        "transaction_amount": "12.50", "transaction_on": "2026-11-30",
        "transaction_no": "TX-245910", "receipt_no": "RC-42001",
        "bank_kind": "活期结息" if interest else "企业银行收费",
        "bank_service": "活期结息" if interest else "企业银行服务费",
        "payee_name" if interest else "payer_name": "样本企业(上海)",
    }
    values.update(changes)
    doc = IntakeDocument(tenant_id=tenant, sha256=str(len(db.identity_map) + tenant * 100),
                         original_name="样本.pdf", stored_path="unused", size_bytes=2,
                         mime_type="application/pdf", document_type="payment", warnings=[],
                         extracted_fields={k: {"value": v} for k, v in values.items()})
    db.add(doc)
    db.flush()
    return doc


def test_fee_and_interest_directions(setup):
    db, company = setup
    fee = _receipt(db)
    result = bank_context(db, fee, company)
    assert (result.context, result.signal, result.bank_side) == ("银行回单业务已核实", "银行手续费", "credit")
    fee.extracted_fields = {**fee.extracted_fields, "bank_service": {"value": "转账手续费"}}
    assert bank_context(db, fee, company).summary == "支付转账手续费"
    interest = _receipt(db, interest=True, transaction_no="TX-901234", receipt_no="RC-18732")
    result = bank_context(db, interest, company)
    assert (result.context, result.signal, result.bank_side) == ("银行利息已入账", "银行利息", "debit")
    interest.extracted_fields = {**interest.extracted_fields, "receipt_no": {"value": ""}}
    assert bank_context(db, interest, company) is None


def test_conflicting_duplicate_and_other_tenants(setup):
    db, company = setup
    doc = _receipt(db)
    other = _receipt(db, tenant=2)
    assert bank_context(db, doc, company) and bank_context(db, other, company) is None
    duplicate = _receipt(db, transaction_no="tx-24 5910", receipt_no="RC-29561")
    assert bank_context(db, doc, company) is None
    duplicate.extracted_fields = {"receipt_no": {"value": "RC-42001"}}
    db.flush()
    assert bank_context(db, doc, company) is None
    duplicate.extracted_fields = {"transaction_no": {"value": "TX-777", "conflicts": [{"value": "TX-245910"}]}}
    db.flush()
    assert bank_context(db, doc, company) is None


def test_requires_reliable_evidence(setup):
    db, company = setup
    doc = _receipt(db)
    original = doc.extracted_fields
    for key, value in [
        ("bank_kind", "普通转账"), ("bank_service", "活期结息"), ("transaction_no", ""),
        ("receipt_no", ""), ("payer_name", "他方"), ("payee_name", "其他企业"),
        ("transaction_status", "失败"), ("description", "转账失败"), ("description", "客户回款"),
        ("transaction_amount", "-10"), ("transaction_amount", "NaN"), ("transaction_amount", "0"),
        ("transaction_on", "2026-02-31"), ("payer_account", "123000091"), ("currency", "USD"),
    ]:
        doc.extracted_fields = {**original, key: {"value": value}}
        assert bank_context(db, doc, company) is None, key
    doc.extracted_fields = {**original, "receipt_no": {"value": "RC-42001", "conflicts": [{"value": "X"}]}}
    assert bank_context(db, doc, company) is None


def test_detail_needs_explicit_type_and_unique_active_match(setup):
    db, company = setup
    doc = _receipt(db)
    bank = Account(tenant_id=1, code="1002", name="银行存款", direction="debit", category="asset")
    db.add(bank)
    db.flush()
    first = SubAccount(tenant_id=1, account_id=bank.id, name="基本户", code="100201")
    db.add(first)
    db.flush()
    assert bank_detail(db, doc, company, bank) == ""
    doc.extracted_fields = {**doc.extracted_fields, "bank_account_type": {"value": "基本户"}}
    assert bank_detail(db, doc, company, bank) == "基本户"
    db.add(SubAccount(tenant_id=1, account_id=bank.id, name="基本户", code="100202"))
    db.flush()
    assert bank_detail(db, doc, company, bank) == ""


@pytest.mark.parametrize("kind,service,side,summary,detail", [
    ("企业银行收费", "企业银行服务费", "付款", "支付企业银行服务费", "银行手续费"),
    ("企业银行收费", "转账手续费", "付款", "支付转账手续费", "银行手续费"),
    ("活期结息", "活期结息", "收款", "收到银行活期存款利息", "利息收入"),
])
def test_receipt_text_to_draft_and_duplicate(setup, kind, service, side, summary, detail):
    from app.intake_draft_proposal import draft_proposal
    from app.intake_service import extract_text_fields, _document_type, validation_warnings
    from app.seed_accounts import ACCOUNTS
    from app.seed_financial_rules import seed_financial_rule_presets

    db, company = setup
    for code, name, category, direction in ACCOUNTS:
        account = Account(tenant_id=1, code=code, name=name, category=category, direction=direction)
        db.add(account)
        db.flush()
        if code == "6603":
            db.add(SubAccount(tenant_id=1, account_id=account.id, name=detail, code="660301"))
        if code == "1002":
            bank_id = account.id
            db.add(SubAccount(tenant_id=1, account_id=account.id, name="一般户", code="100201"))
    seed_financial_rule_presets(db)
    text = f"""{'入' if side == '收款' else '出'} 账 回 单
交易日期：2026年11月18日 业务类型：{kind}
业务编号：BUS1223 交易流水：A90001888
{side}账号：100000011 {side}人：样本企业（上海）
交易金额(小写)： 12.50
交易摘要：{'结息' if kind == '活期结息' else '收费'}
{service}
回单编号：RC-98761234 2026/11/18"""
    fields = extract_text_fields(text, "pdf")
    doc = _receipt(db)
    doc.extracted_fields = fields
    doc.warnings = validation_warnings(fields)
    doc.document_type = _document_type(fields, doc.warnings)
    db.flush()
    result = draft_proposal(db, [doc.id], allow_model=False)
    assert result["auto_basis"] == "bank_receipt" and not result["ready_to_save"]
    assert any("明细未唯一匹配" in issue for issue in result["missing"])
    assert result["note"] == summary and result["voucher_date"] == "2026-11-18"
    assert result["customer_id"] is None
    bank = next(r for r in result["entries"] if r["account_id"] == bank_id)
    assert not bank["sub_account"]
    assert bank["debit" if side == "收款" else "credit"] == "12.50"
    assert any(r["sub_account"] == detail for r in result["entries"])
    doc.extracted_fields = extract_text_fields(text + "\n账户类型：一般户", "pdf")
    again = draft_proposal(db, [doc.id], allow_model=False)
    assert again["ready_to_save"]
    assert any(r["sub_account"] == "一般户" for r in again["entries"])
    doc.extracted_fields = extract_text_fields(text + "\n已撤销", "pdf")
    assert not draft_proposal(db, [doc.id], allow_model=False)["ready_to_save"]
    doc.extracted_fields = fields
    duplicate = _receipt(db, transaction_no="A90001888")
    assert duplicate.id != doc.id
    assert not draft_proposal(db, [doc.id], allow_model=False)["ready_to_save"]
