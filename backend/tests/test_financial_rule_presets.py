"""预置目录须幂等、只读展示，且不自动变成任何账套的已批准规则。"""
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.financial_rules import FinancialRule, FinancialRulePreset, RuleIn, _validate, list_presets, match_approved
from app.intake_account_rules import Evidence
from app.intake_account_rules import classify
from app.models import Account, CompanyInfo
from app.intake_models import IntakeDocument
from app.seed_accounts import ACCOUNTS
from app.seed_financial_rules import PRESETS, seed_financial_rule_presets
from app.tenant import set_current_tenant


def test_seed_presets_are_idempotent_and_never_approved():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(CompanyInfo(tenant_id=1, name="测试企业", tax_number="TEST12345678901234"))
            db.add_all(Account(tenant_id=1, code=code, name=name, category=category,
                               direction=direction) for code, name, category, direction in ACCOUNTS)
            seed_financial_rule_presets(db)
            db.commit()
            seed_financial_rule_presets(db)
            db.commit()
            rows = db.scalars(select(FinancialRulePreset)).all()
            assert len(rows) == len(PRESETS)
            assert db.scalar(select(FinancialRule)) is None
            assert all({line["account_code"] for line in row.lines} <= {code for code, *_ in ACCOUNTS} for row in rows)
            assert all({line["side"] for line in row.lines} == {"debit", "credit"} for row in rows)
            assert all(line["amount_basis"] == "manual" for row in rows for line in row.lines)
            for preset in rows:
                _validate(db, RuleIn(name=preset.name, signal=preset.signal, role=preset.role,
                                     event=preset.event, lines=preset.lines,
                                     rationale=preset.rationale))
            assert match_approved(db, Evidence("buyer", "unpaid", ("服务器租赁",), ())) is None
            assert len(list_presets(db)) == len(PRESETS)
            receipt = IntakeDocument(tenant_id=1, sha256="b" * 64, original_name="receipt.pdf",
                                     stored_path="/tmp/receipt.pdf", mime_type="application/pdf",
                                     size_bytes=1, document_type="payment", extracted_fields={}, warnings=[])
            invoice = IntakeDocument(tenant_id=1, sha256="c" * 64, original_name="invoice.pdf",
                                     stored_path="/tmp/invoice.pdf", mime_type="application/pdf",
                                     size_bytes=1, document_type="invoice", extracted_fields={}, warnings=[])
            interest = classify(receipt, "测试企业", "TEST12345678901234", "银行利息已入账")
            assert interest.role == "neutral" and interest.event == "bank_interest_received"
            assert "银行利息" in interest.signals and not interest.blocked
            assert classify(invoice, "测试企业", "TEST12345678901234", "银行利息已入账").blocked
            set_current_tenant(2)
            assert db.scalar(select(FinancialRule)) is None
            assert match_approved(db, Evidence("buyer", "unpaid", ("服务器租赁",), ())) is None
    finally:
        set_current_tenant(None)
