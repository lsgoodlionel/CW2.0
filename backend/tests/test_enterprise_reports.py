from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest
from fastapi import HTTPException
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.enterprise_reports import workbook
from app.models import Account, CompanyInfo, Voucher, VoucherEntry
from app.routers.reports import enterprise_forms
from app.tenant import set_current_tenant


def test_enterprise_periods_closing_unmapped_and_download():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            company = CompanyInfo(tenant_id=1, name="=1+1", accounting_standard="企业会计准则")
            db.add(company)
            ids = {}
            for code, name, category in [("A", "银行存款", "asset"), ("B", "主营业务收入", "profit"),
                                         ("C", "本年利润", "equity"), ("D", "管理费用", "profit"),
                                         ("E", "自定义", "asset"), ("F", "应付账款", "liability")]:
                account = Account(tenant_id=1, code=code, name=name, category=category, direction="debit")
                db.add(account)
                db.flush()
                ids[code] = account.id

            def post(year, left, right, amount, status="posted", tenant=1, sub=""):
                voucher = Voucher(tenant_id=tenant, voucher_no="demo", voucher_date=date(year, 1, 1), status=status)
                db.add(voucher)
                db.flush()
                for i, code in enumerate((left, right)):
                    db.add(VoucherEntry(tenant_id=tenant, voucher_id=voucher.id, account_id=ids[code], sub_account=sub,
                        debit=amount if not i else 0, credit=amount if i else 0, line_no=i+1))
                db.commit()

            post(2025, "A", "B", 100)
            post(2025, "B", "C", 100)
            post(2026, "A", "B", 80)
            post(2026, "B", "C", 80)
            post(2026, "D", "A", 10)
            post(2026, "A", "B", 99, "draft")
            post(2026, "A", "B", 99, tenant=2)
            data = enterprise_forms(2026, "quarter", quarter=2, db=db)

            def values(sheet, label):
                row = next(r for r in data["sheets"][sheet]["rows"] if r["item"] == label)
                return Decimal(row["current"]), Decimal(row["previous"])

            assert values(0, "未分配利润") == (170, 100)
            assert values(1, "净利润") == (70, 100)
            assert values(2, "经营活动产生的现金流量净额") == (70, 100)
            assert values(3, "期末所有者权益") == (170, 100)
            assert all(Decimal(r["current"]) == 0 for r in data["sheets"][4]["rows"])
            book = load_workbook(BytesIO(workbook(data)))
            assert len(book.sheetnames) == 6 and book.active["A1"].data_type == "s"
            assert not data["issues"]
            post(2026, "E", "A", 5)
            data = enterprise_forms(2026, db=db)
            assert values(4, "现金变动与已分类现金流差额") == (-5, 0)
            assert any("未分配" in item for item in data["issues"])
            post(2026, "F", "A", 7, sub="甲")
            post(2026, "D", "F", 9, sub="乙")
            data = enterprise_forms(2026, db=db)
            assert values(0, "应付账款") == (9, 0)
            assert values(0, "预付款项") == (7, 0)
            with pytest.raises(HTTPException):
                enterprise_forms(2030, db=db)
            company.industry = "保险业"
            with pytest.raises(HTTPException):
                enterprise_forms(2026, db=db)
    finally:
        set_current_tenant(None)
