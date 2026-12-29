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


def test_intake_prefill_evidence_and_atomic_draft_http(tmp_path, monkeypatch):
    from io import BytesIO
    from pathlib import Path

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen.canvas import Canvas

    from app.intake_models import IntakeDocument
    from app.seed_accounts import ACCOUNTS
    from app.seed_financial_rules import seed_financial_rule_presets

    engine = create_engine("sqlite+pysqlite:///:memory:",
                           connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(intake_router)
    app.include_router(voucher_router)

    def database():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = database
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    buyer, seller = "合成测试企业", "合成测试供应商"
    buyer_tax, seller_tax = "TESTBUYER123456789", "TESTSELLER12345678"
    with Session(engine) as db:
        db.add_all([
            models.CompanyInfo(name=buyer, tax_number=buyer_tax, industry="制造业", accounting_standard="小企业会计准则"),
            models.Customer(name=seller, tax_number=seller_tax),
            *(models.Account(code=c, name=n, category=k, direction=d) for c, n, k, d in ACCOUNTS),
        ])
        seed_financial_rule_presets(db)
        db.commit()

    client = TestClient(app)
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))

    def upload(name, content, kind):
        response = client.post("/api/intake/documents", files={"file": (name, content, kind)})
        assert response.status_code == 201, response.text
        return response.json()["id"]

    def pdf(name, lines):
        buffer = BytesIO()
        page = Canvas(buffer)
        page.setFont("STSong-Light", 12)
        for index, line in enumerate(lines):
            page.drawString(30, 680 - index * 24, line)
        page.save()
        return upload(name, buffer.getvalue(), "application/pdf")

    def invoice(number, order, description, total, net=""):
        xml = f"""<?xml version="1.0" encoding="utf-8"?><Invoice>
        <fphm>{number}</fphm><gfmc>{buyer}</gfmc><gfsh>{buyer_tax}</gfsh>
        <xfmc>{seller}</xfmc><xfsh>{seller_tax}</xfsh><spmc>{description}</spmc>
        <kprq>2026-09-17</kprq><jshj>{total}</jshj><hjje>{net}</hjje>
        <order_no>{order}</order_no><CurrencyCode>CNY</CurrencyCode></Invoice>"""
        return upload(f"invoice-{number}.xml", xml.encode(), "application/xml")

    def order_pdf(number, paid_on, total):
        return pdf(f"{number}.pdf", ["订单详情", f"订单编号：{number}", f"实付款：CNY {total}",
                                     f"支付时间：{paid_on}", "支付方式：银行卡支付", "已完成"])

    def proposal(ids, **kwargs):
        response = client.post("/api/intake/groups/draft-proposal", json={"document_ids": ids, **kwargs})
        assert response.status_code == 200, response.text
        return response.json()

    first = invoice("10000001", "SHOP123456", "日用品", "96.92")
    screenshot = order_pdf("SHOP123456", "2026-09-04", "96.92")
    partial = proposal([first, screenshot])
    assert partial["note"].endswith("日用品")
    assert partial["entries"] == [] and not partial["ready_to_save"] and partial["voucher_date"] == "2026-09-04"
    assert partial["documents"][0]["fields"]["total_amount"]["value"] == "96.92"
    assert "tax_amount" not in partial["documents"][0]["fields"]
    assert partial["documents"][1]["fields"]["order_paid_on"]["value"] == "2026-09-04"
    assert all(client.get(f"/api/intake/documents/{key}/preview").status_code == 200 for key in (first, screenshot))
    other = invoice("10000002", "SHOP123456", "同订单号另一张票", "96.93")
    conflicting = proposal([first, screenshot])
    assert any("不唯一" in issue for issue in conflicting["missing"])
    assert not conflicting["entries"]

    bill = invoice("10000003", "STOCK123456", "原材料采购", "113.00", "100.00")
    order = order_pdf("STOCK123456", "2026-09-17", "113.00")
    receipt = pdf("bank.pdf", ["银行电子回单", f"付款人：{buyer}", f"收款人：{seller}",
                               "交易金额：113.00", "交易日期：2026-09-17", "订单号：STOCK123456"])
    accepted = pdf("acceptance.pdf", ["采购验收单", "验收单号：ACCEPT12345", "订单号：STOCK123456",
                                      "验收日期：2026-09-17", f"销售方名称：{seller}", f"购买方名称：{buyer}",
                                      "验收含税金额：113.00", "验收结论：合格", "结算状态：已付款"])
    ids = [bill, order, receipt, accepted]
    options = {"tax_choices": {bill: "gross"}}
    conflict = proposal(ids, confirmed_date="2026-09-16", **options)
    assert not conflict["entries"] and any("日期" in issue for issue in conflict["missing"])
    ready = proposal(ids, **options)
    assert ready["ready_to_save"], ready["missing"]
    assert ready["voucher_date"] == "2026-09-17"
    assert ready["documents"][0]["fields"]["tax_amount"]["value"] == "13.00"
    for side in ("debit", "credit"):
        assert sum(float(entry[side]) for entry in ready["entries"]) == 113.00

    draft_input = {"document_ids": ids, "voucher": {
        key: ready[key] for key in ("voucher_date", "note", "customer_id", "entries")
    } | {"status": "draft"}}
    with Session(engine) as db:
        foreign = db.get(IntakeDocument, other)
        foreign.tenant_id = 2
        db.commit()
        path = Path(db.get(IntakeDocument, order).stored_path)
    foreign_input = {**draft_input, "document_ids": [bill, other, receipt, accepted]}
    assert client.post("/api/intake/groups/draft", json=foreign_input).status_code == 404
    assert client.get(f"/api/intake/documents/{other}/preview").status_code == 404

    original = path.read_bytes()
    path.unlink()
    assert not next(doc for doc in proposal(ids, **options)["documents"] if doc["id"] == order)["available"]
    assert client.post("/api/intake/groups/draft", json=draft_input).status_code == 409
    assert client.post("/api/intake/groups/auto-draft", json={"document_ids": ids, **options}).status_code == 409
    with Session(engine) as db:
        assert db.query(models.Voucher).count() == db.query(models.Attachment).count() == 0
    path.write_bytes(original)
    response = client.post("/api/intake/groups/draft", json=draft_input)
    assert response.status_code == 201, response.text
    assert client.post("/api/intake/groups/draft", json=draft_input).json() == response.json()
    voucher_id = response.json()["voucher_id"]
    assert client.post("/api/intake/groups/draft", json={**draft_input, "document_ids": [bill]}).status_code == 409
    detail = client.get(f"/api/vouchers/{voucher_id}").json()
    assert detail["status"] == "draft"
    assert len(detail["attachments"]) == 4
    with Session(engine) as db:
        assert db.query(models.Voucher).count() == 1
        assert {item.id for item in db.query(IntakeDocument).filter_by(voucher_id=voucher_id)} == set(ids)
        assert {item.stored_path for item in db.get(models.Voucher, voucher_id).attachments} == {
            db.get(IntakeDocument, key).stored_path for key in ids}

    exempt_xml = f"""<?xml version="1.0" encoding="utf-8"?><Invoice>
    <fphm>10000004</fphm><gfmc>{buyer}</gfmc><gfsh>{buyer_tax}</gfsh>
    <xfmc>{seller}</xfmc><xfsh>{seller_tax}</xfsh><spmc>*印刷品*图书</spmc>
    <kprq>2026-09-17</kprq><jshj>34.60</jshj><hjje>34.60</hjje><tax_display>免税</tax_display>
    <order_no>EXEMPT123456</order_no><CurrencyCode>CNY</CurrencyCode></Invoice>"""
    book = upload("exempt-invoice.xml", exempt_xml.encode(), "application/xml")
    checkout = order_pdf("EXEMPT123456", "2026-09-15", "34.60")
    book_ids = [book, checkout]
    ready = proposal(book_ids)
    assert ready["ready_to_save"] and ready["voucher_date"] == "2026-09-15", ready
    assert ready["documents"][0]["fields"]["tax_amount"]["value"] == "0.00"
    response = client.post("/api/intake/groups/auto-draft", json={"document_ids": book_ids})
    assert response.status_code == 201, response.text
    draft_id = response.json()["voucher_id"]
    state = client.get(f"/api/intake/vouchers/{draft_id}/review-state").json()
    assert "实际付款人" in state["paid_order_review"]
    detail = client.get(f"/api/vouchers/{draft_id}").json()
    assert detail["status"] == "draft" and {item["kind"] for item in detail["attachments"]} == {"invoice", "other"}
    assert client.post(f"/api/intake/vouchers/{draft_id}/review").status_code == 409
    posting = {key: ready[key] for key in ("voucher_date", "note", "entries", "customer_id")}
    assert client.put(f"/api/vouchers/{draft_id}", json={**posting, "status": "posted"}).status_code == 409
    assert client.post("/api/intake/groups/auto-draft", json={"document_ids": book_ids}).json()["voucher_id"] == draft_id
