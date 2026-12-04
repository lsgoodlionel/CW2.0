"""收集原件→报销审批→凭证草稿→原件复核→过账的 HTTP 链路。"""
from decimal import Decimal
from tempfile import TemporaryDirectory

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
from app.routers.expense import router as expense_router
from app.routers.vouchers import router as voucher_router
from app.tenant import set_current_tenant


def test_approved_claim_with_intake_source_stays_draft_until_receipt_and_review():
    engine = create_engine("sqlite+pysqlite:///:memory:",
                           connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    app = FastAPI()
    for router in (intake_router, expense_router, voucher_router, attachment_router):
        app.include_router(router)
    app.dependency_overrides[get_db] = lambda: sessions()
    with TemporaryDirectory() as folder:
        old_upload_dir = settings.upload_dir
        settings.upload_dir = folder
        set_current_tenant(1)
        try:
            with Session(engine) as db:
                debit = models.Account(tenant_id=1, code="6602", name="管理费用",
                                       category="profit", direction="debit")
                bank = models.Account(tenant_id=1, code="1002", name="银行存款",
                                      category="asset", direction="debit")
                definition = models.WorkflowDefinition(tenant_id=1, name="报销审批",
                                                       biz_type="expense", is_active=True)
                db.add_all([debit, bank, definition])
                db.flush()
                instance = models.WorkflowInstance(tenant_id=1, definition_id=definition.id,
                                                   biz_type="expense", status="approved")
                claim = models.ExpenseClaim(tenant_id=1, claim_no="报-测试", reason="测试报销",
                                             total_amount=Decimal("100.00"), status="approved")
                claim.items.append(models.ExpenseItem(tenant_id=1, category="租赁费",
                                                       account_id=debit.id,
                                                       amount=Decimal("100.00")))
                db.add_all([instance, claim])
                db.flush()
                claim.workflow_instance_id = instance.id
                db.commit()
                claim_id = claim.id

            client = TestClient(app)
            invoice = (b'<?xml version="1.0"?><Invoice><Fphm>12345678</Fphm>'
                       b'<Jshj>100.00</Jshj></Invoice>')
            uploaded = client.post("/api/intake/documents",
                                   files={"file": ("invoice.xml", invoice, "application/xml")})
            assert uploaded.status_code == 201, uploaded.text
            document_id = uploaded.json()["id"]
            linked = client.post("/api/intake/groups/attach-claim", json={
                "document_ids": [document_id], "expense_claim_id": claim_id})
            assert linked.status_code == 200, linked.text

            made = client.post(f"/api/expense/claims/{claim_id}/make-voucher")
            assert made.status_code == 200, made.text
            assert made.json()["voucher_status"] == "draft"
            assert made.json()["status"] == "voucher_draft"
            voucher_id = made.json()["voucher_id"]
            assert len(client.get("/api/expense/claims", params={"status": "voucher_draft"}).json()) == 1
            assert client.get("/api/expense/claims", params={"status": "paid"}).json() == []
            assert client.get(f"/api/intake/vouchers/{voucher_id}/review-state").json() == {
                "is_intake_voucher": True, "reviewed_at": None, "contract_evidence": []}
            assert client.get(f"/api/intake/documents/{document_id}").json()["voucher_id"] == voucher_id
            with Session(engine) as db:
                assert db.get(IntakeDocument, document_id).expense_claim_id == claim_id
                assert db.scalars(select(models.Attachment).where(
                    models.Attachment.expense_claim_id == claim_id,
                    models.Attachment.voucher_id == voucher_id)).first()
            assert client.post(f"/api/intake/vouchers/{voucher_id}/review").status_code == 409
            receipt = client.post(f"/api/vouchers/{voucher_id}/attachments", data={"kind": "receipt"},
                                  files={"file": ("payment.pdf", b"payment evidence", "application/pdf")})
            assert receipt.status_code == 201, receipt.text
            assert client.post(f"/api/intake/vouchers/{voucher_id}/review").status_code == 200
            original = client.get(f"/api/vouchers/{voucher_id}").json()
            payload = {
                "voucher_no": original["voucher_no"], "voucher_date": original["voucher_date"],
                "note": original["note"], "status": "posted", "customer_id": original["customer_id"],
                "required_attachment_kinds": ["receipt"],
                "entries": [{"summary": entry["summary"], "account_id": entry["account_id"],
                             "sub_account": entry["sub_account"], "debit": entry["debit"],
                             "credit": entry["credit"]} for entry in original["entries"]],
            }
            assert client.delete(f"/api/attachments/{receipt.json()['id']}").status_code == 204
            assert client.put(f"/api/vouchers/{voucher_id}", json=payload).status_code == 409
            restored_receipt = client.post(f"/api/vouchers/{voucher_id}/attachments",
                                           data={"kind": "receipt"},
                                           files={"file": ("payment.pdf", b"payment evidence", "application/pdf")})
            assert restored_receipt.status_code == 201
            assert client.post(f"/api/intake/vouchers/{voucher_id}/review").status_code == 200
            posted = client.put(f"/api/vouchers/{voucher_id}", json=payload)
            assert posted.status_code == 200 and posted.json()["status"] == "posted", posted.text
            final_claim = client.get(f"/api/expense/claims/{claim_id}").json()
            assert final_claim["voucher_status"] == "posted"
            assert final_claim["status"] == "paid"
            assert client.get("/api/expense/claims", params={"status": "voucher_draft"}).json() == []
            assert len(client.get("/api/expense/claims", params={"status": "paid"}).json()) == 1
        finally:
            set_current_tenant(None)
            settings.upload_dir = old_upload_dir
    engine.dispose()


def test_ordinary_approved_claim_keeps_existing_posted_voucher_flow():
    from app.routers.expense import make_voucher

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with TemporaryDirectory() as folder, Session(engine) as db:
        old_upload_dir = settings.upload_dir
        settings.upload_dir = folder
        set_current_tenant(1)
        try:
            debit = models.Account(tenant_id=1, code="6602", name="管理费用",
                                   category="profit", direction="debit")
            bank = models.Account(tenant_id=1, code="1002", name="银行存款",
                                  category="asset", direction="debit")
            definition = models.WorkflowDefinition(tenant_id=1, name="报销审批",
                                                   biz_type="expense", is_active=True)
            db.add_all([debit, bank, definition])
            db.flush()
            instance = models.WorkflowInstance(tenant_id=1, definition_id=definition.id,
                                               biz_type="expense", status="approved")
            claim = models.ExpenseClaim(tenant_id=1, claim_no="报-普通", reason="普通报销",
                                         total_amount=Decimal("100.00"), status="approved")
            claim.items.append(models.ExpenseItem(tenant_id=1, category="租赁费",
                                                   account_id=debit.id,
                                                   amount=Decimal("100.00")))
            db.add_all([instance, claim])
            db.flush()
            claim.workflow_instance_id = instance.id
            db.commit()
            output = make_voucher(claim.id, "1002", db)
            assert output.status == "paid"
            assert output.voucher_status == "posted"
            assert db.get(models.Voucher, output.voucher_id).status == "posted"
        finally:
            set_current_tenant(None)
            settings.upload_dir = old_upload_dir
    engine.dispose()
