from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import CompanyInfo
from app.routers.reports import _require_small_enterprise_report
from app.tenant import set_current_tenant


def test_enterprise_company_cannot_generate_small_enterprise_official_form():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            company = CompanyInfo(tenant_id=1, accounting_standard="企业会计准则")
            db.add(company)
            db.commit()
            try:
                _require_small_enterprise_report(db)
                assert False, "enterprise report must be blocked"
            except HTTPException as error:
                assert error.status_code == 409
            company.accounting_standard = "小企业会计准则"
            db.commit()
            _require_small_enterprise_report(db)
    finally:
        set_current_tenant(None)
