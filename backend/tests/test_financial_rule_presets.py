"""预置目录须幂等、只读展示，且不自动变成任何账套的已批准规则。"""
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.financial_rules import FinancialRule, FinancialRulePreset, list_presets, match_approved
from app.intake_account_rules import Evidence
from app.models import Account, CompanyInfo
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
            assert match_approved(db, Evidence("buyer", "unpaid", ("服务器租赁",), ())) is None
            assert len(list_presets(db)) == len(PRESETS)
            set_current_tenant(2)
            assert db.scalar(select(FinancialRule)) is None
            assert match_approved(db, Evidence("buyer", "unpaid", ("服务器租赁",), ())) is None
    finally:
        set_current_tenant(None)
