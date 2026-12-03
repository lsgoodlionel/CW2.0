from datetime import date
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from fastapi import HTTPException
from app.database import Base
from app import models, reports_cn
from app.account_migration import preview, apply
from app.financial_rules import FinancialRule, PresetChart
from app.seed_accounts import ACCOUNTS
from app.seed_financial_rules import seed_financial_rule_presets
from app.intake_feedback import AccountSuggestionFeedback
from app.tenant import set_current_tenant


def test_number_migration_preserves_reports_rules_and_foreign_keys():
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(models.CompanyInfo(tenant_id=1, accounting_standard="小企业会计准则",tax_number="TEST"))
            db.add_all(models.Account(tenant_id=1,code=c,name=n,category=k,direction=d) for c,n,k,d in ACCOUNTS)
            db.flush()
            expense=db.query(models.Account).filter_by(code="6602").one()
            bank=db.query(models.Account).filter_by(code="1002").one()
            sub=models.SubAccount(tenant_id=1,account_id=expense.id,code="660201",name="办公费")
            voucher=models.Voucher(tenant_id=1,voucher_no="M1",voucher_date=date(2026,1,5),status="posted")
            db.add_all([sub,voucher]);db.flush()
            db.add_all([models.VoucherEntry(tenant_id=1,voucher_id=voucher.id,account_id=expense.id,
                sub_account_id=sub.id,line_no=1,debit=100),
                models.VoucherEntry(tenant_id=1,voucher_id=voucher.id,account_id=bank.id,line_no=2,credit=100)])
            rule=FinancialRule(tenant_id=1,name="办公",version=1,status="approved",signal="办公用品",role="buyer",
                event="payment_confirmed",company_tax_id="TEST",rationale="测试",lines=[dict(account_code="6602")])
            db.delete(db.query(models.Account).filter_by(code="5001").one())
            revenue=db.query(models.Account).filter_by(code="6001").one()
            db.add_all([models.VoucherEntry(tenant_id=1,voucher_id=voucher.id,account_id=bank.id,line_no=3,debit=50),
                        models.VoucherEntry(tenant_id=1,voucher_id=voucher.id,account_id=revenue.id,line_no=4,credit=50)])
            db.add(rule);db.commit()
            from app.tax_report import _total_assets, _vat_sales_12m
            from app.ledgers import _opening_balance
            end=date(2026,12,31)
            tax_before=(_total_assets(db,end), _vat_sales_12m(db,end))
            assert tax_before[1] == 50
            ledger_before=_opening_balance(db,"6602",end)
            before=reports_cn._movement(db,date(2026,1,1),date(2026,12,31))
            plan=preview(db,1)
            rows=[r for r in plan["rows"] if r["old_code"] in ("6602", "1001", "6001")]
            assert any(r["old_code"]=="6602" and r["code"]=="5602" for r in rows)
            apply(db,1,plan["token"],[r["id"] for r in rows])
            assert (_total_assets(db,end), _vat_sales_12m(db,end))==tax_before
            assert _opening_balance(db,"5602",end)==ledger_before
            assert expense.code=="5602" and sub.account_id==expense.id
            assert rule.lines[0]["account_code"]=="5602"
            assert reports_cn._movement(db,date(2026,1,1),date(2026,12,31))==before
            assert PresetChart(db).parent("6602")[0].id==expense.id
            assert db.query(models.VoucherEntry).filter_by(account_id=expense.id).count()==1
            with pytest.raises(HTTPException):apply(db,1,plan["token"],[r["id"] for r in rows])
    finally:
        set_current_tenant(None)


def test_collision_preview_and_tenant_boundary():
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(models.CompanyInfo(tenant_id=1,accounting_standard="小企业会计准则"))
            a=models.Account(tenant_id=1,code="6602",name="管理费用",category="profit",direction="debit")
            b=models.Account(tenant_id=1,code="5602",name="自定义待核",category="profit",direction="debit")
            other=models.Account(tenant_id=2,code="6602",name="管理费用",category="profit",direction="debit")
            db.add_all([a,b,other]);db.commit()
            plan=preview(db,1)
            assert plan["rows"][0]["blocked"]
            with pytest.raises(HTTPException):
                apply(db,1,plan["token"],[a.id])
            assert a.code=="6602" and other.code=="6602"
    finally:
        set_current_tenant(None)
