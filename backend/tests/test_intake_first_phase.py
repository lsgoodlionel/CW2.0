"""智能收集首阶段的字段提取及同租户重复文件回归。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import Base
from app.intake_models import IntakeDocument
from app.intake_service import detect_file_type, extract_xml_fields, ingest
from app.tenant import set_current_tenant
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

INVOICE_XML = b'''<?xml version="1.0" encoding="utf-8"?>
<Invoice><Fphm>12345678</Fphm><Kprq>2026-11-30</Kprq>
<Jshj>800.00</Jshj><Se>0.00</Se><Xfmc>Example Seller</Xfmc>
<Gfmc>Example Buyer</Gfmc></Invoice>'''


class IntakeFirstPhaseTest(unittest.TestCase):
    def test_structured_fields_preserve_original_evidence(self):
        fields = extract_xml_fields(INVOICE_XML)
        self.assertEqual(fields["total_amount"]["value"], "800.00")
        self.assertEqual(fields["issued_on"]["value"], "2026-11-30")
        self.assertEqual(fields["invoice_no"]["original_text"], "12345678")
        self.assertIsNone(fields["tax_amount"]["confidence"])
        self.assertIsNone(detect_file_type(b"not a document"))

    def test_same_file_returns_existing_document(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        with tempfile.TemporaryDirectory() as root:
            with patch("app.attach_svc.upload_root", return_value=Path(root)):
                set_current_tenant(1)
                try:
                    with Session(engine) as db:
                        original, duplicate = ingest(db, INVOICE_XML, "invoice.xml")
                        self.assertFalse(duplicate)
                        same, duplicate = ingest(db, INVOICE_XML, "other-name.xml")
                        self.assertTrue(duplicate)
                        self.assertEqual(same.id, original.id)
                        self.assertEqual(db.query(IntakeDocument).count(), 1)
                finally:
                    set_current_tenant(None)
