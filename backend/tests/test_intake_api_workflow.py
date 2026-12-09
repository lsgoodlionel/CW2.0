"""从 HTTP 收件到人工复核和过账的最小真实流程。"""
from tempfile import TemporaryDirectory

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app import models
from app.config import settings
from app.database import Base, get_db
from app.intake_router import router as intake_router
from app.routers.vouchers import router as voucher_router


def test_batch_upload_draft_review_post_http():
    engine = create_engine("sqlite+pysqlite:///:memory:",
                           connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(intake_router)
    app.include_router(voucher_router)
    app.dependency_overrides[get_db] = lambda: sessions()
    with TemporaryDirectory() as folder:
        old_dir = settings.upload_dir
        settings.upload_dir = folder
        try:
            with Session(engine) as db:
                db.add_all([
                    models.CompanyInfo(name="测试账套", tax_number="BUYERTAX123456789"),
                    models.Account(code="6602", name="管理费用", category="profit", direction="debit"),
                    models.Account(code="2202", name="应付账款", category="liability", direction="credit"),
                ])
                db.commit()
                ids = {account.code: account.id for account in db.query(models.Account).all()}
            client = TestClient(app)
            batch = client.post("/api/intake/batches", json={"idempotency_key": "http-flow"})
            assert batch.status_code == 201
            batch_id = batch.json()["id"]
            content = ('''<?xml version="1.0"?><Invoice><Fphm>12345678</Fphm>
                       <Jshj>800.00</Jshj><Xfmc>Supplier</Xfmc>
                       <Gfsh>BUYERTAX123456789</Gfsh><Spmc>服务器租赁费</Spmc></Invoice>''').encode()
            uploaded = client.post(f"/api/intake/documents?batch_id={batch_id}",
                                   files={"file": ("invoice.xml", content, "application/xml")})
            assert uploaded.status_code == 201
            document_id = uploaded.json()["id"]
            assert uploaded.json()["batch_id"] == batch_id
            again = client.post(f"/api/intake/documents/{document_id}/recognize")
            assert again.status_code == 200
            assert again.json()["extracted_fields"] == uploaded.json()["extracted_fields"]
            # Ending collection stops uploads, not processing or supplementing unassigned evidence.
            finished=client.post(f"/api/intake/batches/{batch_id}/finish")
            assert finished.status_code==200 and finished.json()['grouping_status']=='completed'
            assert client.post(f"/api/intake/documents/{document_id}/recognize").status_code==200
            assert client.get(f"/api/intake/batches/{batch_id}").json()['grouping_attempts']==2
            suggestion = client.post(f"/api/intake/documents/{document_id}/account-suggestion",
                                     json={"business_context": "尚未付款"})
            assert suggestion.status_code == 200
            assert suggestion.json()["source"] == "rule"
            assert suggestion.json()["account_code"] == "6602"
            # 识别字段必须通过受控业务场景进入建议接口；非法自由文本被拒绝。
            invalid_context = client.post(f"/api/intake/documents/{document_id}/account-suggestion",
                                          json={"business_context": "客户身份证号"})
            assert invalid_context.status_code == 422
            assert client.get(f"/api/intake/batches/{batch_id}").json()["total"] == 1
            preview = client.post("/api/intake/groups/preview", json={"document_ids": [document_id]})
            assert preview.status_code == 200 and preview.json()[0]["document_ids"] == [document_id]
            proposal = client.post("/api/intake/groups/draft-proposal", json={
                "document_ids": [document_id], "business_context": "尚未付款"})
            assert proposal.status_code == 200
            assert proposal.json()["voucher_date"] is None
            assert proposal.json()["ready_to_save"] is False
            assert client.post("/api/intake/groups/auto-draft", json={
                "document_ids": [document_id], "business_context": "尚未付款"}).status_code == 409
            assert client.post("/api/intake/groups/draft-proposal", json={
                "document_ids": [document_id], "business_context": "任意猜测"}).status_code == 422
            voucher = {
                "voucher_date": "2026-12-02", "note": "购入服务", "status": "draft",
                "entries": [
                    {"account_id": ids["6602"], "debit": "800", "credit": "0"},
                    {"account_id": ids["2202"], "debit": "0", "credit": "800"},
                ],
            }
            draft = client.post("/api/intake/groups/draft", json={"document_ids": [document_id], "voucher": voucher})
            assert draft.status_code == 201, draft.text
            assert client.post(f"/api/intake/documents/{document_id}/recognize").status_code == 409
            voucher_id = draft.json()["voucher_id"]
            state = client.get(f"/api/intake/vouchers/{voucher_id}/review-state")
            assert state.status_code == 200 and state.json() == {
                "is_intake_voucher": True, "reviewed_at": None, "contract_evidence": []}
            blocked = client.put(f"/api/vouchers/{voucher_id}", json={**voucher, "status": "posted"})
            assert blocked.status_code == 409
            reviewed = client.post(f"/api/intake/vouchers/{voucher_id}/review")
            assert reviewed.status_code == 200, reviewed.text
            assert client.get(f"/api/intake/vouchers/{voucher_id}/review-state").json()["reviewed_at"]
            posted = client.put(f"/api/vouchers/{voucher_id}", json={**voucher, "status": "posted"})
            assert posted.status_code == 200 and posted.json()["status"] == "posted", posted.text
        finally:
            settings.upload_dir = old_dir
