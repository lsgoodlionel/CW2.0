"""指定报销单原件归属的 HTTP 流程与租户/幂等边界。"""
from tempfile import TemporaryDirectory
from datetime import date
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app import models
from app.config import settings
from app.database import Base, get_db
from app.intake_models import IntakeDocument
from app.intake_router import router as intake_router
from app.routers.attachments import router as attachment_router
from app.tenant import set_current_tenant


def test_attach_claim_requires_explicit_target_and_is_idempotent():
    engine = create_engine("sqlite+pysqlite:///:memory:",
                           connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(intake_router)
    app.include_router(attachment_router)
    app.dependency_overrides[get_db] = lambda: sessions()
    with TemporaryDirectory() as folder:
        old_dir = settings.upload_dir
        settings.upload_dir = folder
        set_current_tenant(1)
        try:
            with Session(engine) as db:
                first = models.ExpenseClaim(tenant_id=1, claim_no="报-1", reason="车辆费用")
                second = models.ExpenseClaim(tenant_id=1, claim_no="报-2", reason="其他费用")
                foreign = models.ExpenseClaim(tenant_id=2, claim_no="报-X", reason="其他账套")
                voucher = models.Voucher(tenant_id=1, voucher_no="记-测试", voucher_date=date(2026, 12, 2),
                                         total_debit=Decimal("100"), total_credit=Decimal("100"))
                db.add_all([first, second, foreign, voucher])
                db.commit()
                first_id, second_id, foreign_id, voucher_id = first.id, second.id, foreign.id, voucher.id
            client = TestClient(app)
            batch = client.post("/api/intake/batches", json={}).json()
            content = (b'<?xml version="1.0"?><Invoice><Fphm>12345678</Fphm>'
                       b'<Xfsh>SELLER11111111111</Xfsh><Gfsh>BUYER11111111111</Gfsh>'
                       b'<Jshj>100.00</Jshj></Invoice>')
            uploaded = client.post(f"/api/intake/documents?batch_id={batch['id']}",
                                   files={"file": ("invoice.xml", content, "application/xml")})
            assert uploaded.status_code == 201, uploaded.text
            document_id = uploaded.json()["id"]
            with Session(engine) as db:
                foreign_document = IntakeDocument(
                    tenant_id=2, sha256="f" * 64, original_name="foreign.xml",
                    stored_path=db.get(IntakeDocument, document_id).stored_path,
                    mime_type="application/xml", size_bytes=len(content),
                    extracted_fields={}, warnings=[])
                db.add(foreign_document)
                db.commit()
                foreign_document_id = foreign_document.id
            payload = {"document_ids": [document_id], "expense_claim_id": first_id}
            assert client.post("/api/intake/groups/attach-claim", json={
                **payload, "expense_claim_id": foreign_id}).status_code == 404
            assert client.post("/api/intake/groups/attach-claim", json={
                "document_ids": [foreign_document_id], "expense_claim_id": first_id}).status_code == 404
            attached = client.post("/api/intake/groups/attach-claim", json=payload)
            assert attached.status_code == 200, attached.text
            assert attached.json()["expense_claim_id"] == first_id
            assert client.post("/api/intake/groups/attach-claim", json=payload).status_code == 200
            assert client.post("/api/intake/groups/attach-claim", json={
                **payload, "expense_claim_id": second_id}).status_code == 409
            second_content = content.replace(b"100.00", b"120.00")
            second_upload = client.post("/api/intake/documents",
                                        files={"file": ("other.xml", second_content, "application/xml")})
            assert second_upload.status_code == 201
            assert client.post("/api/intake/groups/attach-claim", json={
                "document_ids": [second_upload.json()["id"]],
                "expense_claim_id": second_id}).status_code == 409
            assert client.post("/api/intake/groups/attach", json={
                "document_ids": [document_id], "voucher_id": voucher_id}).status_code == 409
            assert client.post("/api/intake/groups/preview", json={
                "document_ids": [document_id]}).status_code == 400
            state = client.get(f"/api/intake/batches/{batch['id']}").json()
            assert state["assigned"] == 1 and state["needs_review"] == 0
            assert client.get(f"/api/intake/documents/{document_id}").json()["expense_claim_id"] == first_id
            with Session(engine) as db:
                attachments = db.scalars(select(models.Attachment).where(
                    models.Attachment.expense_claim_id == first_id)).all()
                assert len(attachments) == 1
                assert attachments[0].tenant_id == 1
                assert attachments[0].stored_path != db.get(IntakeDocument, document_id).stored_path
                attachment_id = attachments[0].id
            assert client.delete(f"/api/attachments/{attachment_id}").status_code == 204
            original = client.get(f"/api/intake/documents/{document_id}/preview")
            assert original.status_code == 200 and original.content == content
            # 来源仍归属同一报销单；重试可恢复被误删的附件且不会重复。
            assert client.post("/api/intake/groups/attach-claim", json=payload).status_code == 200
            with Session(engine) as db:
                assert len(db.scalars(select(models.Attachment).where(
                    models.Attachment.expense_claim_id == first_id)).all()) == 1
        finally:
            set_current_tenant(None)
            settings.upload_dir = old_dir
    engine.dispose()
