"""智能收集原件与元数据的租户级备份往返。"""
import io
import json
import tempfile
import zipfile
from datetime import date
from hashlib import sha256
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import models
from app.config import settings
from app.database import Base
from app.intake_models import IntakeBatch, IntakeDocument
from app.intake_guard import IntakePostingReview
from app.routers import data_io
from app.tenant import install_tenant_isolation, set_current_tenant


def test_intake_backup_restore_preserves_evidence_and_voucher_mapping():
    install_tenant_isolation()
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    old_upload_dir = settings.upload_dir
    old_mode = settings.deploy_mode
    with tempfile.TemporaryDirectory() as root:
        settings.upload_dir = root
        settings.deploy_mode = "saas"
        try:
            with Session(engine) as db:
                set_current_tenant(None)
                db.add_all([models.Tenant(id=1, name="甲", code="a"),
                            models.Tenant(id=2, name="乙", code="b")])
                db.commit()
                original = b'<?xml version="1.0"?><Invoice><Fphm>12345678</Fphm></Invoice>'
                source_path = Path(root) / "original.xml"
                source_path.write_bytes(original)
                set_current_tenant(1)
                voucher = models.Voucher(voucher_no="记-202612-001", voucher_date=date(2026, 12, 1),
                                         status="draft")
                db.add(voucher)
                db.flush()
                batch = IntakeBatch(idempotency_key="backup-batch", status="finished")
                db.add(batch)
                db.flush()
                db.add(IntakeDocument(
                    sha256=sha256(original).hexdigest(), original_name="original.xml",
                    stored_path=str(source_path), mime_type="application/xml",
                    size_bytes=len(original), status="assigned", document_type="invoice",
                    extracted_fields={"invoice_no": {"value": "12345678"}},
                    warnings=[], voucher_id=voucher.id, batch_id=batch.id))
                db.add(IntakePostingReview(voucher_id=voucher.id, fingerprint="a" * 64))
                db.commit()
                set_current_tenant(2)
                other = IntakeDocument(
                    sha256="f" * 64, original_name="other.xml", stored_path=str(source_path),
                    mime_type="application/xml", size_bytes=len(original),
                    status="needs_review", document_type="unknown",
                    extracted_fields={}, warnings=[])
                db.add(other)
                db.commit()
                set_current_tenant(1)
                snapshot = data_io.build_backup_zip(db)
                with zipfile.ZipFile(io.BytesIO(snapshot)) as zf:
                    payload = json.loads(zf.read("data.json"))
                    assert len(payload["intake_documents"]) == 1
                    assert len(payload["intake_batches"]) == 1
                    assert len(payload["intake_posting_reviews"]) == 1
                    assert zf.read(payload["intake_documents"][0]["archive_name"]) == original
                    data_io._restore(db, zf, payload)
                restored = db.scalar(select(IntakeDocument).where(IntakeDocument.tenant_id == 1))
                assert restored is not None
                assert Path(restored.stored_path).read_bytes() == original
                assert restored.extracted_fields["invoice_no"]["value"] == "12345678"
                assert restored.voucher_id is not None
                assert db.get(models.Voucher, restored.voucher_id).voucher_no == "记-202612-001"
                assert db.get(IntakeBatch, restored.batch_id).idempotency_key == "backup-batch"
                review = db.scalar(select(IntakePostingReview))
                assert review is not None
                assert review.voucher_id == restored.voucher_id
                assert review.fingerprint == ""
                assert review.reviewer_id is None
                assert review.reviewed_at is None
                # 旧版备份没有批次和智能制证复核记录，旧文件仍可恢复。
                legacy_payload = dict(payload)
                legacy_payload["version"] = 25
                legacy_payload.pop("intake_batches", None)
                legacy_payload.pop("intake_posting_reviews", None)
                legacy_payload["intake_documents"] = [
                    {key: value for key, value in entry.items() if key != "batch_ref"}
                    for entry in payload["intake_documents"]
                ]
                with zipfile.ZipFile(io.BytesIO(snapshot)) as zf:
                    data_io._restore(db, zf, legacy_payload)
                legacy_document = db.scalar(select(IntakeDocument).where(IntakeDocument.tenant_id == 1))
                assert legacy_document is not None and legacy_document.batch_id is None
                set_current_tenant(2)
                assert db.scalar(select(IntakeDocument).where(IntakeDocument.tenant_id == 2)).id == other.id
        finally:
            set_current_tenant(None)
            settings.upload_dir = old_upload_dir
            settings.deploy_mode = old_mode
