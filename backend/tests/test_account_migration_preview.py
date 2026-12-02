"""科目迁移预览只读，尤其不能覆盖已使用的同码异名科目。"""
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from datetime import date

from app.database import Base
from app.financial_rules import compare_standard_accounts
from app.models import Account, CompanyInfo, Voucher, VoucherEntry
from app.tenant import set_current_tenant


def test_used_code_collision_is_blocked_in_preview():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            account = Account(tenant_id=1, code="1001", name="库存资金", category="asset", direction="debit")
            db.add_all([account, CompanyInfo(tenant_id=1, accounting_standard="企业会计准则")])
            db.flush()
            voucher = Voucher(tenant_id=1, voucher_no="T-1", voucher_date=date(2026, 1, 1))
            db.add(voucher)
            db.flush()
            db.add(VoucherEntry(tenant_id=1, voucher_id=voucher.id, account_id=account.id, line_no=1))
            db.commit()
            preview = compare_standard_accounts(db=db)
            row = next(row for row in preview["accounts"] if row["code"] == "1001")
            assert preview["standard"] == "enterprise"
            assert row["name"] == "库存现金" and row["current_name"] == "库存资金"
            assert row["migration_blocker"] is True
            assert row["voucher_entry_count"] == 1
            assert db.get(Account, account.id).name == "库存资金"
    finally:
        set_current_tenant(None)
