"""收集批次的幂等、状态回读与租户边界。"""
from hashlib import sha256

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
