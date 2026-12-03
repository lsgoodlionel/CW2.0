from decimal import Decimal
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models
from app.database import Base
from app.routers.tax import save_rd
from app.schemas import TaxRdSave
from app.tax_report import compute_a107012
from app.tenant import install_tenant_isolation, set_current_tenant


def test_rd_limits_offsets_and_explicit_zero():
    install_tenant_isolation()
    set_current_tenant(1)
    try:
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            amounts = {"1":1, "4":90, "29":30, "37":200, "36":25, "41":200, "48":204}
            def save():
                return save_rd(TaxRdSave(report_year=2026, items=[
                    {"line_no":line, "amount":value} for line, value in amounts.items()]), db)
            report = save()
            values = {line: value for line, _, value, _, _ in compute_a107012(db,2026)}
            assert [values[k] for k in ("34","38","40","51","52")] == [10,80,200,0,4]
            assert report["audit"] and all(x["page"] for x in report["audit"])
            amounts.update({"34":0, "38":150})
            report = save()
            assert "34" in report["overrides"]
            assert any(x["rule"]=="委托境外机构研发" and x["status"]=="有差异" for x in report["audit"])
            assert dict((r["line_no"],r["amount"]) for r in report["rows"])["34"] == Decimal(0)
    finally:
        set_current_tenant(None)
