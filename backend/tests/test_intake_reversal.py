import hashlib
from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models
from app.database import Base
from app.intake_guard import review_voucher
from app.intake_models import IntakeDocument
from app.intake_router import ReversalConfirmation, confirm_reversal, preview_reversal
from app.intake_service import extract_text_fields
from app.intake_vouchers import attach_to_voucher
from app.tenant import set_current_tenant


def test_full_reversal_requires_unique_blue_and_rechecks_link(tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            buyer, seller = "A"*18, "B"*18
            db.add(models.CompanyInfo(tenant_id=1, tax_number=buyer))
            expense = models.Account(tenant_id=1, code="6602", name="管理费用", category="profit", direction="debit")
            payable = models.Account(tenant_id=1, code="2202", name="应付账款", category="liability", direction="credit")
            db.add_all([expense, payable])
            db.flush()
            origin = models.Voucher(tenant_id=1, voucher_no="蓝票", voucher_date=date(2026, 7, 1),
                                    total_debit=10, total_credit=10, entries=[
                models.VoucherEntry(tenant_id=1, account_id=expense.id, debit=10),
                models.VoucherEntry(tenant_id=1, account_id=payable.id, credit=10, line_no=2)])
            db.add(origin)

            def document(digit, amount, extra=""):
                text = (f"{extra}\n发票号码：{digit*20}\n开票日期：2026-07-01\n"
                        f"购买方税号：{buyer}\n销售方税号：{seller}\n价税合计：{amount}\n税额：0")
                path = tmp_path / digit
                path.write_text(text)
                doc = IntakeDocument(tenant_id=1, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    stored_path=str(path), original_name=digit, mime_type="text/plain",
                    size_bytes=path.stat().st_size, document_type="invoice",
                    extracted_fields=extract_text_fields(text, "test"), warnings=[])
                db.add(doc)
                return doc

            blue = document("1", 10)
            red = document("2", -10, "对应蓝字发票号码："+"1"*20)
            partial = document("3", -9, "原发票号码："+"1"*20)
            db.commit()
            attach_to_voucher(db, [blue.id], origin.id)
            assert red.extracted_fields["invoice_no"]["value"] == "2"*20
            with pytest.raises(HTTPException, match="部分红冲"):
                preview_reversal(partial.id, db, None)
            result = preview_reversal(red.id, db, None)
            confirmation = ReversalConfirmation(preview_token=result["preview_token"], confirmed_full_reversal=True)
            saved = confirm_reversal(red.id, confirmation, db, None)
            draft = db.get(models.Voucher, saved["voucher_id"])
            assert draft.status == "draft" and draft.total_debit == -10
            assert origin.status == "posted" and origin.total_debit == 10
            with pytest.raises(HTTPException):
                confirm_reversal(red.id, confirmation, db, None)
            review_voucher(db, draft.id, None)
            db.delete(db.query(models.VoucherLink).one())
            db.commit()
            with pytest.raises(HTTPException, match="关联已变化"):
                review_voucher(db, draft.id, None)
    finally:
        set_current_tenant(None)
