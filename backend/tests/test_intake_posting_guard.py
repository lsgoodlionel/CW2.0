"""智能收集草稿复核后才可过账，修改分录会使复核失效。"""
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models
from app.database import Base
from app.intake_guard import IntakePostingReview, ensure_postable, review_voucher
from app.intake_models import IntakeDocument
from app.intake_vouchers import create_draft
from app.schemas import EntryIn, VoucherCreate
from app.tenant import set_current_tenant


def test_review_snapshot_blocks_unreviewed_and_changed_posting():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with TemporaryDirectory() as folder, Session(engine) as db:
        set_current_tenant(1)
        try:
            debit = models.Account(code="6602", name="管理费用", category="profit", direction="debit")
            credit = models.Account(code="2202", name="应付账款", category="liability", direction="credit")
            db.add_all([debit, credit])
            db.flush()
            original = Path(folder) / "invoice.xml"
            original.write_bytes(b"fixture")
            document = IntakeDocument(sha256=sha256(b"fixture").hexdigest(), original_name="invoice.xml",
                                      stored_path=str(original), mime_type="application/xml",
                                      size_bytes=7, document_type="invoice", extracted_fields={}, warnings=[])
            db.add(document)
            db.commit()
            draft = VoucherCreate(voucher_date=date(2026, 12, 2), status="draft", note="购入服务",
                                  entries=[EntryIn(account_id=debit.id, debit=Decimal("800")),
                                           EntryIn(account_id=credit.id, credit=Decimal("800"))])
            voucher = create_draft(db, [document.id], draft)
            with pytest.raises(HTTPException) as error:
                ensure_postable(db, voucher)
            assert error.value.status_code == 409
            review_voucher(db, voucher.id, 7)
            ensure_postable(db, voucher)
            posted = draft.model_copy(update={"status": "posted"})
            ensure_postable(db, voucher, posted)
            changed = posted.model_copy(update={"note": "费用已付"})
            with pytest.raises(HTTPException) as error:
                ensure_postable(db, voucher, changed)
            assert error.value.status_code == 409
            original.write_bytes(b"replacement")
            with pytest.raises(HTTPException) as error:
                ensure_postable(db, voucher)
            assert error.value.status_code == 409
            original.write_bytes(b"fixture")
            document.status = "needs_review"
            db.flush()
            with pytest.raises(HTTPException):
                ensure_postable(db, voucher)
            db.rollback()
            voucher.note = "重新修改摘要"
            db.flush()
            with pytest.raises(HTTPException):
                ensure_postable(db, voucher)
            db.rollback()
            document.voucher_id = None
            db.flush()
            with pytest.raises(HTTPException) as error:
                ensure_postable(db, voucher)
            assert error.value.status_code == 409
            db.rollback()
            ordinary = models.Voucher(voucher_date=date(2026, 12, 2), voucher_no="记-1", status="draft")
            db.add(ordinary)
            db.flush()
            duplicate_fields = {"invoice_no": {"value": "12345678"},
                                "seller_tax_id": {"value": "SELLER123"},
                                "buyer_tax_id": {"value": "BUYER123"}}
            document.extracted_fields = duplicate_fields
            alternative = Path(folder) / "other.xml"
            alternative.write_bytes(b"other")
            second = IntakeDocument(sha256=sha256(b"other").hexdigest(),
                                    original_name="other.xml", stored_path=str(alternative),
                                    mime_type="application/xml", size_bytes=5,
                                    document_type="invoice", extracted_fields=duplicate_fields,
                                    warnings=[], voucher_id=ordinary.id)
            db.add(second)
            db.flush()
            ensure_postable(db, ordinary)
            with pytest.raises(HTTPException) as error:
                review_voucher(db, voucher.id, 7)
            assert error.value.status_code == 409
            tenant_two = models.Voucher(tenant_id=2, voucher_date=date(2026, 12, 2),
                                        voucher_no="记-2", status="draft")
            db.add(tenant_two)
            db.flush()
            db.add(IntakePostingReview(tenant_id=2, voucher_id=tenant_two.id,
                                       fingerprint=""))
            db.flush()
            set_current_tenant(None)  # 平台管理员未选择账套时也必须按凭证所属租户查来源。
            with pytest.raises(HTTPException) as error:
                ensure_postable(db, tenant_two)
            assert error.value.status_code == 409
        finally:
            set_current_tenant(None)
