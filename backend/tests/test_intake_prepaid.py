from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Account, Voucher, VoucherEntry
from app.intake_prepaid import ServiceSchedule, schedule


def test_prepaid_year_boundary_and_cents():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        prepaid = Account(tenant_id=1, code="1123", name="预付账款", category="asset", direction="debit")
        expense = Account(tenant_id=1, code="5602", name="管理费用", category="profit", direction="debit")
        original = Voucher(tenant_id=1, voucher_no="P01", voucher_date=date(2026, 11, 10))
        db.add_all([prepaid, expense, original])
        db.flush()
        db.add(VoucherEntry(tenant_id=1, voucher_id=original.id, account_id=prepaid.id, debit=100))
        db.commit()
        payload = ServiceSchedule(voucher_no="P01", expense_id=expense.id, amount="100",
                                  first="2026-12", last="2027-02")
        rows = schedule(db, 1, payload)["lines"]
        assert [r["month"] for r in rows] == ["2026-12", "2027-01", "2027-02"]
        assert sum(Decimal(r["amount"]) for r in rows) == 100
        assert rows[-1]["remaining"] == "0.00"
        assert db.query(Voucher).count() == 1
        with pytest.raises(HTTPException):
            schedule(db, 2, payload)
        with pytest.raises(HTTPException):
            schedule(db, 1, payload.model_copy(update={"amount": Decimal(101)}))
