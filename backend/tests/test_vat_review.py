from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app import models, tax_report
from app.vat_review import review, VatReview
from app.tenant import install_tenant_isolation, set_current_tenant
if __package__:
    from .test_report_accounting_scope import _account, _entry, _voucher, _new_db
else:
    from test_report_accounting_scope import _account, _entry, _voucher, _new_db


def test_general_vat_reconciliation():
    install_tenant_isolation()
    set_current_tenant(2)
    try:
        with _new_db() as db:
            company = models.CompanyInfo(id=9, taxpayer_kind="general")
            tax = _account("2221", "应交税费", "liability", "credit")
            def line(i, sub, dr="0", cr="0"):
                e = _entry(i, tax, dr, cr)
                e.sub_account = sub
                return e
            v = _voucher("1", "posted", [
                line(1, "销项税额", cr="100"),
                line(2, "应交增值税（销项税额）", "5"),
                line(3, "进项税额", "110"),
                line(4, "进项税额转出", cr="10"),
                line(5, "简易计税", cr="3"),
                line(6, "待认证进项税额", "8"),
            ])
            db.add_all([company, v, _voucher("2", "draft", [line(1, "销项税额", cr="87")])])
            db.flush()
            x = VatReview(year=2026, month=9, output=95, input=110, transfer=10, simple=3, opening=5)
            result = review(db, x)
            assert len(result["lines"]) == 6
            assert Decimal(result["estimate"]["carry"]) == 10
            assert Decimal(result["estimate"]["total"]) == 3
            assert not review(db, x.model_copy(update={"output":100}))["estimate"]
            assert not review(db, x.model_copy(update={"opening":None}))["estimate"]
            v.entries[-1].sub_account = "预交增值税"
            db.flush()
            assert not review(db,x)["estimate"]
            company.taxpayer_kind = "small"
            with pytest.raises(HTTPException):
                review(db,x)
    finally:
        set_current_tenant(None)


def test_quarterly_asset_average(monkeypatch):
    monkeypatch.setattr(tax_report, "_total_assets", lambda db,d: Decimal(0 if d.year < 2026 else 80))
    assert tax_report._avg_assets(None, 2026, date(2026,6,30)) == 60
