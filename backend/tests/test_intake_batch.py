"""收集批次的幂等、状态回读与租户边界。"""
from hashlib import sha256
from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models  # noqa: F401 - 注册凭证和租户表
from app.config import settings
from app.database import Base
from app.intake_batch import add_document, batch_status, create_batch, finish_batch, list_batches
from app.intake_models import IntakeDocument
from app.tenant import set_current_tenant


def _document(db: Session, data: bytes, tenant_id: int) -> IntakeDocument:
    document = IntakeDocument(
        tenant_id=tenant_id, sha256=sha256(data).hexdigest(), original_name="a.xml",
        stored_path="/tmp/a.xml", mime_type="application/xml", size_bytes=len(data),
        extracted_fields={}, warnings=[])
    db.add(document)
    db.commit()
    return document


def test_batch_lifecycle_and_legacy_document():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    old_mode = settings.deploy_mode
    settings.deploy_mode = "saas"
    try:
        with Session(engine) as db:
            set_current_tenant(1)
            legacy = _document(db, b"legacy", 1)
            batch = create_batch(db, "upload-1")
            assert create_batch(db, "upload-1").id == batch.id
            assert legacy.batch_id is None
            add_document(db, batch.id, legacy.id)
            assert batch_status(db, batch.id)["document_ids"] == [legacy.id]
            assert batch_status(db, batch.id)["needs_review"] == 1
            assert list_batches(db)[0]["id"] == batch.id
            finish_batch(db, batch.id)
            assert finish_batch(db, batch.id).finished_at is not None
            assert batch_status(db, batch.id)["status"] == "finished"
            with pytest.raises(HTTPException) as error:
                add_document(db, batch.id, legacy.id)
            assert error.value.status_code == 409
    finally:
        settings.deploy_mode = old_mode
        set_current_tenant(None)


def test_batch_rejects_cross_tenant_objects_and_requires_scope():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    old_mode = settings.deploy_mode
    settings.deploy_mode = "saas"
    try:
        with Session(engine) as db:
            set_current_tenant(1)
            batch = create_batch(db, "same-key")
            set_current_tenant(2)
            foreign = _document(db, b"foreign", 2)
            assert create_batch(db, "same-key").id != batch.id
            with pytest.raises(HTTPException) as error:
                add_document(db, batch.id, foreign.id)
            assert error.value.status_code == 404
            with pytest.raises(HTTPException) as error:
                batch_status(db, batch.id)
            assert error.value.status_code == 404
            set_current_tenant(None)
            with pytest.raises(HTTPException) as error:
                create_batch(db, "unscoped")
            assert error.value.status_code == 400
    finally:
        settings.deploy_mode = old_mode
        set_current_tenant(None)


def test_finished_batch_keeps_group_snapshot_across_sessions():
    from app.intake_group_models import IntakeBatchGroup

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            set_current_tenant(1)
            batch = create_batch(db, "recoverable")
            invoice = _document(db, b"invoice", 1)
            invoice.document_type = "invoice"
            invoice.extracted_fields = {
                "total_amount": {"value": "800"},
                "order_no": {"value": "ORD-123456"},
            }
            payment = _document(db, b"payment", 1)
            payment.document_type = "payment"
            payment.extracted_fields = {
                "amount": {"value": "800"},
                "order_no": {"value": "ORD123456"},
            }
            db.commit()
            add_document(db, batch.id, invoice.id)
            add_document(db, batch.id, payment.id)
            finish_batch(db, batch.id)
            first = batch_status(db, batch.id)
            assert len(first["groups"]) == 1
            assert first["groups"][0]["document_ids"] == [invoice.id, payment.id]
            assert first["groups"][0]["reasons"] == ["订单号一致"]
            finish_batch(db, batch.id)
            assert db.query(IntakeBatchGroup).count() == 1
        with Session(engine) as db:
            set_current_tenant(1)
            assert batch_status(db, batch.id)["groups"] == first["groups"]
            from app import models
            voucher = models.Voucher(
                tenant_id=1, voucher_no="记-202612-001", voucher_date=date(2026, 12, 2),
                total_debit=0, total_credit=0)
            db.add(voucher)
            db.flush()
            db.get(IntakeDocument, invoice.id).voucher_id = voucher.id
            db.commit()
            assert batch_status(db, batch.id)["groups"][0]["status"] == "partial"
    finally:
        set_current_tenant(None)
        engine.dispose()


def test_failed_grouping_can_retry_without_duplicate_groups(monkeypatch):
    import app.intake_batch as batch_service
    from app.intake_group_models import IntakeBatchGroup

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            set_current_tenant(1)
            batch = create_batch(db, "retry-failed")
            document = _document(db, b"to-group", 1)
            add_document(db, batch.id, document.id)
            actual_grouping = batch_service.group_documents
            def fail_once(_db, _ids):
                raise RuntimeError("simulated failure")
            monkeypatch.setattr(batch_service, "group_documents", fail_once)
            finish_batch(db, batch.id)
            failed = batch_status(db, batch.id)
            assert failed["status"] == "finished"
            assert failed["grouping_status"] == "failed"
            assert failed["grouping_attempts"] == 1
            assert failed["groups"] == []
            monkeypatch.setattr(batch_service, "group_documents", actual_grouping)
            batch_service.run_grouping_task(db, batch.id)
            completed = batch_status(db, batch.id)
            assert completed["grouping_status"] == "completed"
            assert completed["grouping_attempts"] == 2
            assert db.query(IntakeBatchGroup).count() == 1
            batch_service.run_grouping_task(db, batch.id)
            assert db.query(IntakeBatchGroup).count() == 1
    finally:
        set_current_tenant(None)
        engine.dispose()


def test_stale_running_grouping_can_be_recovered():
    from datetime import datetime, timedelta, timezone
    from fastapi import HTTPException
    from app.intake_batch import run_grouping_task

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            set_current_tenant(1)
            batch = create_batch(db, "stale-running")
            batch.status = "finished"
            batch.grouping_status = "running"
            batch.grouping_started_at = datetime.now(timezone.utc).replace(tzinfo=None)
            db.commit()
            with pytest.raises(HTTPException) as error:
                run_grouping_task(db, batch.id)
            assert error.value.status_code == 409
            batch.grouping_started_at -= timedelta(minutes=6)
            db.commit()
            run_grouping_task(db, batch.id)
            assert batch_status(db, batch.id)["grouping_status"] == "completed"
    finally:
        set_current_tenant(None)
        engine.dispose()
