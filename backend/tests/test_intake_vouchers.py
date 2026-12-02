"""收集资料制证必须保持草稿和原件追溯。"""
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import models
from app.database import Base
from app.intake_models import IntakeDocument
from app.intake_vouchers import attach_to_voucher, create_draft
from app.schemas import EntryIn, VoucherCreate
from app.tenant import set_current_tenant


def test_create_draft_retry_and_existing_voucher_attachment():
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
            original.write_text("fixture")
            doc = IntakeDocument(sha256="a" * 64, original_name="invoice.xml",
                                 stored_path=str(original), mime_type="application/xml",
                                 size_bytes=7, document_type="invoice", extracted_fields={}, warnings=[])
            db.add(doc)
            db.commit()
            payload = VoucherCreate(
                voucher_date=date(2026, 12, 2), status="draft", note="购入服务待结算",
                entries=[
                    EntryIn(account_id=debit.id, debit=Decimal("800.00")),
                    EntryIn(account_id=credit.id, credit=Decimal("800.00")),
                ],
            )
            voucher = create_draft(db, [doc.id], payload)
            assert voucher.status == "draft"
            assert voucher.total_debit == voucher.total_credit == Decimal("800.00")
            assert create_draft(db, [doc.id], payload).id == voucher.id
            assert db.query(models.Voucher).count() == 1
            attachments = db.scalars(select(models.Attachment).where(
                models.Attachment.voucher_id == voucher.id)).all()
            assert len(attachments) == 1
            assert attachments[0].stored_path == str(original)
            assert attachments[0].kind == "invoice"
            assert attach_to_voucher(db, [doc.id], voucher.id).id == voucher.id
            assert db.query(models.Attachment).count() == 1
            with pytest.raises(HTTPException) as error:
                create_draft(db, [doc.id], payload.model_copy(update={"status": "posted"}))
            assert error.value.status_code == 400
        finally:
            set_current_tenant(None)
