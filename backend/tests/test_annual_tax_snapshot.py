from datetime import date
from io import BytesIO

from fastapi import HTTPException
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import pytest

from app import models, tax_report
from app.database import Base
from app.routers.tax import FilingFromReport, cit_annual_preview, create_filing_from_report
from app.tenant import set_current_tenant


def test_annual_tax_closing_prepayment_and_snapshot():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(models.CompanyInfo(tenant_id=1, small_micro_auto=False, is_small_micro=False))
            ids = {}
            for code, name, kind in [("X","银行存款","asset"), ("Y","主营业务收入","profit"),
                                     ("Z","管理费用","profit"), ("P","本年利润","equity")]:
                a = models.Account(tenant_id=1, code=code, name=name, category=kind, direction="debit")
                db.add(a)
                db.flush()
                ids[code] = a.id

            def post(dr, cr, amount):
                v = models.Voucher(tenant_id=1, voucher_date=date(2026, 12, 31), voucher_no=dr+cr, status="posted")
                db.add(v)
                db.flush()
                for i, code in enumerate((dr, cr)):
                    db.add(models.VoucherEntry(tenant_id=1, voucher_id=v.id, account_id=ids[code],
                        sub_account="研发费用" if code=="Z" else "",
                        debit=amount if not i else 0, credit=amount if i else 0))
                db.commit()

            post("X", "Y", 100)
            post("Y", "P", 100)
            post("Z", "X", 20)
            db.add(models.TaxFiling(tenant_id=1, tax_type="cit", taxpayer_type="enterprise",
                                    period="2026Q4", paid_amount=25, status="paid"))
            db.commit()
            preview = cit_annual_preview(2026, db)
            rows = {r["line_no"]: r["amount"] for r in preview["rows"]}
            assert (rows["1"],rows["5"],rows["6"],rows["28"],rows["37"],rows["45"]) == (100,0,20,80,25,-5)
            from types import SimpleNamespace
            from app.routers.tax import annual_entries, cit_annual
            admin = SimpleNamespace(is_super_admin=True)
            entries = annual_entries(2026, 1, "", db, admin)
            assert entries["count"] == 2 and float(entries["balance"]) == 80
            with pytest.raises(HTTPException):
                annual_entries(2026, 1, "", db, SimpleNamespace(roles=[]))
            with pytest.raises(HTTPException):
                cit_annual(2026, db)
            token = preview["preview_token"]
            sheet = load_workbook(BytesIO(tax_report.build_cit_annual_xlsx(db, 2026, token)))["主表取数依据"]
            assert sheet["C46"].value == -5 and sheet["E46"].value.startswith("38")
            post("Z","X",100)
            payload = FilingFromReport(report_type="annual", year=2026, preview_token=token)
            with pytest.raises(HTTPException):
                create_filing_from_report(payload, db)
            with pytest.raises(HTTPException):
                tax_report.build_cit_annual_xlsx(db, 2026, token)
            payload.preview_token = cit_annual_preview(2026, db)["preview_token"]
            filing = create_filing_from_report(payload, db)
            assert filing.tax_basis == 0 and filing.tax_amount == -25
            filing.status = "paid"
            filing.paid_amount = 99
            db.commit()
            assert tax_report._prepaid_cit(db, 2026) == 25
    finally:
        set_current_tenant(None)


def test_expense_prefill_clear_and_explicit_zero(monkeypatch):
    from collections import defaultdict
    from decimal import Decimal
    from sqlalchemy import event
    from app import schemas
    from app.routers.tax import save_adjustments, save_salary, save_ad

    movements = defaultdict(Decimal, {"6001": Decimal(-10000)})
    details = {("6602", "业务招待费"): (120, 20), ("6601", "广告宣传费"): (2000, 0),
               ("6602", "工资"): (500, 0), ("2211", "工资"): (500, 0),
               ("6602", "职工福利费"): (100, 0), ("6602", "代扣社保"): (100, 0)}
    monkeypatch.setattr(tax_report, "_cit_movement", lambda *_: (movements, details))
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            @event.listens_for(db, "before_flush")
            def stamp(session, *_):
                for obj in session.new:
                    obj.tenant_id = 1

            def save(items):
                r = save_adjustments(schemas.TaxAdjustmentSave(year=2026, items=items), db)
                return {row["line_no"]: row for row in r["rows"]}

            rows = save([])
            assert rows["15"]["tax"] == 50 and rows["15"]["book"] == 100
            assert rows["16"]["add"] == 500
            assert rows["14"]["add"] == 600
            rows = save([{"line_no": "15"}])
            assert rows["15"]["override"] and rows["15"]["book"] == 0
            rows = save([{"line_no": "2", "add_amount": 5000}])
            assert not rows["15"]["override"] and rows["15"]["tax"] == 60
            assert rows["16"]["add"] == 0
            save_salary(schemas.TaxSalarySave(report_year=2026, items=[{"line_no": "1"}]), db)
            save_ad(schemas.TaxAdMediaSave(report_year=2026, items=[{"line_no": "2"}]), db)
            rows = save([])
            assert rows["14"]["book"] == 100
            assert rows["16"]["tax"] == 0 and rows["16"]["add"] == 2000
    finally:
        set_current_tenant(None)
        engine.dispose()
