"""科目迁移预览只读，尤其不能覆盖已使用的同码异名科目。"""
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from datetime import date

from app.database import Base
from app.financial_rules import compare_standard_accounts
from app.models import Account, CompanyInfo, Voucher, VoucherEntry
from app.tenant import set_current_tenant


def test_used_cash_alias_can_be_safely_migrated_but_preview_stays_read_only():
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
            assert row["migration_blocker"] is False
            assert row["migration_action"] == 'update'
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
            income_id = db.query(Account).filter_by(code="5001").one().id
            assert any(r["code"] == "5001" and r["parent"] == "主营业务收入" and r["status"] == "可补齐"
                       for r in plan["rows"])
            assert any(r["name"] == "直接材料" and r["status"] == "同码科目含义不同" for r in plan["rows"])
            result = install_details(plan, db)
            with pytest.raises(HTTPException):
                install_details(plan, db)
            assert {s.name for s in db.query(SubAccount).filter_by(account_id=income_id)} == {"商品销售收入", "服务收入"}
            before = db.query(SubAccount).count()
            assert install_details(result, db) == result
            assert db.query(SubAccount).count() == before
            db.add(Account(tenant_id=1, code="9010", name="主营业务收入", category="profit", direction="credit"))
            db.commit()
            ambiguous = detail_preview(db)
            assert all(r["status"] == "同名同类父科目不唯一" for r in ambiguous["rows"] if r["parent"] == "主营业务收入")
            assert install_details(ambiguous, db) == ambiguous
            assert db.query(SubAccount).count() == before
    finally:
        set_current_tenant(None)


def test_initial_details_follow_existing_standard_accounts_and_preserve_tenant_edits():
    from app.init_db import _seed_accounts, _seed_subaccounts
    from app.models import SubAccount
    from sqlalchemy import event
    from app.tenant import TenantMixin
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            @event.listens_for(db, "before_flush")
            def assign_tenant(session, *_):
                for row in session.new:
                    if isinstance(row, TenantMixin):
                        row.tenant_id = 1

            income = Account(code="5001", name="主营业务收入", category="profit", direction="credit")
            db.add_all([income, CompanyInfo(accounting_standard="小企业会计准则")])
            db.commit()
            _seed_accounts(db)
            db.commit()
            assert db.query(Account).filter_by(name="主营业务收入").count() == 1
            _seed_subaccounts(db)
            items = db.query(SubAccount).filter_by(account_id=income.id)
            assert items.filter_by(name="商品销售收入").count() == 1
            assert items.filter_by(name="直接材料").count() == 0
            assert db.query(SubAccount).filter_by(name="客户往来1").count() == 0
            items.filter_by(name="商品销售收入").one().is_active = False
            db.commit()
            count = db.query(SubAccount).count()
            _seed_subaccounts(db)
            assert db.query(SubAccount).count() == count
            assert not items.filter_by(name="商品销售收入").one().is_active
    finally:
        set_current_tenant(None)
