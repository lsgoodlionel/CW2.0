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
            db.add(VoucherEntry(tenant_id=1, voucher_id=voucher.id, account_id=account.id, line_no=1, debit=25))
            db.commit()
            from app.routers.reports import enterprise_worksheet
            row = enterprise_worksheet(2026, db=db)[0]
            assert row["item"] == "余额 · 货币资金" and row["current"] == 25 and row["previous"] == 0
            preview = compare_standard_accounts(db=db)
            row = next(row for row in preview["accounts"] if row["code"] == "1001")
            assert preview["standard"] == "enterprise"
            assert row["name"] == "库存现金" and row["current_name"] == "库存资金"
            assert row["migration_blocker"] is True
            assert row["voucher_entry_count"] == 1
            assert db.get(Account, account.id).name == "库存资金"
    finally:
        set_current_tenant(None)


def test_detail_install_skips_code_collision_and_stale_preview():
    import pytest
    from fastapi import HTTPException
    from app.financial_rules import detail_preview, install_details
    from app.models import SubAccount
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add_all([CompanyInfo(tenant_id=1, industry="制造业"),
                        Account(tenant_id=1, code="5001", name="主营业务收入", category="profit", direction="credit"),
                        Account(tenant_id=1, code="5101", name="制造费用", category="cost", direction="debit")])
            db.commit()
            plan = detail_preview(db)
            install_details(plan, db)
            with pytest.raises(HTTPException):
                install_details(plan, db)
            assert {s.name for s in db.query(SubAccount)} == {"车间折旧费", "车间水电费", "车间管理人员薪酬"}
    finally:
        set_current_tenant(None)
