"""同批独立归组、跨批次补件和失败重试。"""
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import HTTPException

from app import intake_reconcile, models
from app.intake_models import IntakeBatch
from app.intake_router import (UploadSelection, ReconcileApply, complete_upload, reconcile_apply,
                               reconcile_preview)
from tests.test_intake_reconcile import ledger  # noqa: F401


def acceptance(doc, number="123"):
    return doc("acceptance", order_no="ORDER" + number, acceptance_no="YS123" + number,
               acceptance_on="2026-11-21", acceptance_status="合格", settlement_status="未付款",
               seller_name="供应商", buyer_name="本企业", total_amount="200.00")


def another(doc, invoice):
    values = {key: field["value"] for key, field in invoice.extracted_fields.items()}
    return doc("invoice", **dict(values, order_no="ORDER456", invoice_no="87654321"))


def upload(db, *docs):
    return complete_upload(UploadSelection(document_ids=[d.id for d in docs], include_related=True), db, None)


def test_two_orders_one_upload_and_retry(ledger):
    db, doc, invoice = ledger
    docs = [invoice, another(doc, invoice), acceptance(doc, "456"), acceptance(doc)]
    result = upload(db, *docs)
    assert result["status"] == "batch" and result["draft_count"] == 2, result
    assert result["review_count"] == 0
    assert docs[0].voucher_id == docs[3].voucher_id != docs[1].voucher_id == docs[2].voucher_id
    assert len({v.voucher_no for v in db.query(models.Voucher)}) == 2
    assert all(item["existing"] for item in upload(db, *reversed(docs))["items"])
    assert db.query(models.Attachment).count() == 4


def test_supplement_missing_group_across_batches_both_orders(ledger):
    db, doc, invoice = ledger
    previous = IntakeBatch(tenant_id=1, idempotency_key="first", status="finished")
    later = IntakeBatch(tenant_id=1, idempotency_key="second", status="open")
    db.add_all([previous, later])
    db.flush()
    invoice.batch_id = previous.id
    first = upload(db, invoice)
    assert first["status"] == "prefill" and "验收" in (first["next_step"] + "".join(first["issues"]))
    record = acceptance(doc)
    record.batch_id = later.id
    result = upload(db, record)
    assert result["status"] == "draft" and result["related_ids"] == [invoice.id], result
    assert upload(db, record)["existing"]
    assert invoice.batch_id == previous.id and record.batch_id == later.id
    before = acceptance(doc, "456")
    before.batch_id = previous.id
    assert upload(db, before)["status"] == "review"
    second = another(doc, invoice)
    second.batch_id = later.id
    assert upload(db, second)["related_ids"] == [before.id]
    assert db.query(models.Voucher).count() == 2


def test_mixed_missing_attachment_keeps_success_and_retries_only_failed(ledger):
    db, doc, invoice = ledger
    docs = [invoice, acceptance(doc), another(doc, invoice), acceptance(doc, "456")]
    path = Path(docs[-1].stored_path)
    original = path.read_bytes()
    path.write_bytes(b"changed")
    first = upload(db, *docs)
    assert first["draft_count"] == first["review_count"] == 1
    assert any("变更" in "".join(row.get("issues", [])) for row in first["items"])
    assert db.query(models.Voucher).count() == 1 and not docs[-1].voucher_id
    path.write_bytes(original)
    second = upload(db, *docs)
    assert sorted(row["existing"] for row in second["items"]) == [False, True]
    assert db.query(models.Voucher).count() == 2 and db.query(models.Attachment).count() == 4


def test_multi_claim_apply_keeps_every_attachment_and_no_second_voucher(ledger):
    db, doc, invoice = ledger
    other = another(doc, invoice)
    claim = models.ExpenseClaim(tenant_id=1, claim_no="BX123456", total_amount=400, status="draft")
    db.add(claim)
    db.flush()
    keys = [invoice.id, other.id]
    for item in (invoice, other):
        item.extracted_fields = dict(item.extracted_fields, claim_no={"value": claim.claim_no})
    db.flush()
    rows = reconcile_preview(UploadSelection(document_ids=[invoice.id]), db, None)
    assert len(rows) == 1 and rows[0]["action"] == "claim", rows
    row = rows[0]
    assert row["document_ids"] == keys
    assert upload(db, invoice, other)["status"] == "review"
    assert not claim.attachments
    with pytest.raises(HTTPException) as exc:
        reconcile_apply(ReconcileApply(**dict(row, document_ids=keys[:1])), db, None)
    assert exc.value.status_code == 409
    claim.status = "rejected"
    db.flush()
    with pytest.raises(HTTPException) as outdated:
        reconcile_apply(ReconcileApply(**row), db, None)
    assert outdated.value.status_code == 409 and not claim.attachments
    claim.status = "draft"
    db.flush()
    result = reconcile_apply(ReconcileApply(**row), db, None)
    assert result["expense_claim_id"] == claim.id and len(claim.attachments) == 2
    assert all(item.expense_claim_id == claim.id for item in [invoice, other])
    assert not db.query(models.Voucher).count()


def test_shared_attachment_does_not_create_any_draft(ledger, monkeypatch):
    db, doc, invoice = ledger
    entry = acceptance(doc)
    ids = [invoice.id, entry.id]
    row = reconcile_preview(UploadSelection(document_ids=ids), db, None)[0]
    assert row["action"] == "draft"
    monkeypatch.setattr(intake_reconcile, "reconcile", lambda *args: [row, row])
    result = upload(db, invoice, entry)
    assert result["draft_count"] == 0 and result["review_count"] == 2
    assert not db.query(models.Voucher).count()


def test_failed_group_savepoint_leaves_no_orphan_attachment(ledger, monkeypatch):
    from app import intake_router
    db, doc, invoice = ledger
    docs = [invoice, acceptance(doc), another(doc, invoice), acceptance(doc, "456")]
    save = intake_router._save_reconciled_draft

    def simulate_group_error(group, keys, proposal):
        if invoice.id in keys:
            group.add(models.Customer(tenant_id=1, name="不应保留的写入"))
            group.flush()
            raise HTTPException(409, "本组明细停用")
        return save(group, keys, proposal)

    monkeypatch.setattr(intake_router, "_save_reconciled_draft", simulate_group_error)
    result = upload(db, *docs)
    assert result["draft_count"] == result["review_count"] == 1
    assert db.query(models.Customer).count() == 1
    assert not invoice.voucher_id and docs[-1].voucher_id == docs[-2].voucher_id
    assert db.query(models.Attachment).count() == 2


def test_real_xml_upload_batch_and_later_supplement_http(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app import attach_svc
    from app.database import Base, get_db
    from app.intake_router import router
    from app.seed_accounts import ACCOUNTS
    from app.seed_financial_rules import seed_financial_rule_presets
    from app.tenant import set_current_tenant

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(attach_svc, "upload_root", lambda: tmp_path)
    app = FastAPI()
    app.include_router(router)

    def session():
        with Session(engine, autoflush=False, expire_on_commit=False) as db:
            yield db

    app.dependency_overrides[get_db] = session

    @app.middleware("http")
    async def ledger_scope(request, call_next):
        set_current_tenant(1)
        return await call_next(request)

    with Session(engine) as db:
        db.add(models.CompanyInfo(tenant_id=1, name="本企业", tax_number="BUYER", industry="制造业"))
        db.add(models.Customer(tenant_id=1, name="供应商", tax_number="SELLER"))
        db.add_all(models.Account(tenant_id=1, code=c, name=n, category=k, direction=d)
                   for c, n, k, d in ACCOUNTS)
        seed_financial_rule_presets(db)
        db.commit()

    with TestClient(app) as client:
        def send(number, invoice):
            fields = (dict(Fphm="12345"+number, Xfsh="SELLER", Gfsh="BUYER", Se="0.00",
                           Kprq="2026-11-20", Spmc="原材料采购") if invoice else
                      dict(acceptance_no="YS123"+number, acceptance_on="2026-11-21",
                           acceptance_status="合格", settlement_status="未付款"))
            fields.update(order_no="ORDER"+number, Xfmc="供应商", Gfmc="本企业", Jshj="200.00")
            content = '<?xml version="1.0"?><Bill>' + ''.join(
                f"<{key}>{value}</{key}>" for key, value in fields.items()) + '</Bill>'
            response = client.post("/api/intake/documents", files={"file": ("单据.xml", content.encode(), "application/xml")})
            assert response.status_code == 201
            return response.json()["id"]

        def complete(ids):
            response = client.post("/api/intake/groups/complete-upload",
                                   json={"document_ids": ids, "include_related": True})
            assert response.status_code == 200
            return response.json()

        first = [send("123", True), send("456", True), send("123", False)]
        mixed = complete(first)
        assert mixed["draft_count"] == mixed["review_count"] == 1, mixed
        later = send("456", False)
        assert complete([later])["related_ids"] == [first[1]]
        assert complete(first + [later])["draft_count"] == 2
    with Session(engine) as db:
        assert db.query(models.Voucher).filter_by(status="draft").count() == 2
        assert db.query(models.Attachment).count() == 4
    engine.dispose()


def test_two_batches_produce_one_draft_and_supplement_reuses_it(ledger):
    from app.intake_guard import IntakePostingReview
    db, doc, invoice = ledger
    original_batch = IntakeBatch(tenant_id=1, idempotency_key="original", status="finished")
    extra_batch = IntakeBatch(tenant_id=1, idempotency_key="extra", status="open")
    db.add_all([original_batch, extra_batch])
    db.flush()
    invoice.batch_id = original_batch.id
    accepted = acceptance(doc)
    accepted.batch_id = original_batch.id
    itinerary = doc("travel_itinerary", reference_invoice_no="12345678", total_amount="200.00")
    itinerary.batch_id = extra_batch.id
    completed = upload(db, invoice, accepted)
    assert completed["status"] == "draft", completed
    assert set(completed["document_ids"]) == {invoice.id, accepted.id, itinerary.id}
    voucher = db.get(models.Voucher, completed["voucher_id"])
    assert voucher.status == "draft" and len(voucher.attachments) == 3
    assert voucher.total_debit == voucher.total_credit == 200
    before = [(e.account_id, e.debit, e.credit) for e in voucher.entries]
    assert upload(db, itinerary)["existing"]

    order = doc("order", order_no="ORDER123", total_amount="200.00")
    order.batch_id = extra_batch.id
    late = upload(db, invoice, order)
    assert late["status"] == "draft" and late["supplemented"] and late["voucher_id"] == voucher.id, late
    db.refresh(voucher)
    assert len(voucher.attachments) == 4
    assert [(e.account_id, e.debit, e.credit) for e in voucher.entries] == before
    assert upload(db, order)["existing"] and db.query(models.Voucher).count() == 1
    assert db.query(models.OperationLog).filter_by(action="自动补入凭证附件").count() == 1

    review = db.query(IntakePostingReview).filter_by(voucher_id=voucher.id).one()
    review.reviewed_at = datetime(2026, 12, 20)
    protected = doc("order", order_no="ORDER123", total_amount="200.00")
    assert upload(db, protected)["status"] == "review"
    assert protected.voucher_id is None


@pytest.mark.parametrize("problem", ["weak", "amount", "currency", "ambiguous", "duplicate_support", "cross_tenant", "recorded"])
def test_supplement_conflict_leaves_original_and_requires_review(ledger, problem):
    db, doc, invoice = ledger
    result = upload(db, acceptance(doc))
    voucher = db.get(models.Voucher, result["voucher_id"])
    fields = {"order_no": "ORDER123", "total_amount": "200.00"}
    if problem == "weak":
        fields.pop("order_no")
    elif problem == "amount":
        fields["total_amount"] = "201.00"
    elif problem == "currency":
        fields["currency"] = "USD"
    elif problem == "ambiguous":
        duplicate = doc("invoice", order_no="ORDER123", invoice_no="87654321", total_amount="201.00")
        assert duplicate.id != invoice.id
    elif problem == "duplicate_support":
        doc("order", **fields)
    elif problem == "cross_tenant":
        fields["buyer_name"] = "另一账套"
    elif problem == "recorded":
        voucher.status = "posted"
    support = doc("order", **fields)
    assert upload(db, support)["status"] in {"review", "prefill"}
    assert support.voucher_id is None and db.query(models.Voucher).count() == 1
    assert len(voucher.attachments) == 2


def test_uploading_only_auxiliary_rechecks_older_pending_group(ledger):
    db, doc, invoice = ledger
    accepted = acceptance(doc)
    original = IntakeBatch(tenant_id=1, idempotency_key="older", status="open")
    later = IntakeBatch(tenant_id=1, idempotency_key="later", status="open")
    db.add_all([original, later])
    db.flush()
    invoice.batch_id = accepted.batch_id = original.id
    itinerary = doc("travel_itinerary", reference_invoice_no="12345678", total_amount="200.00")
    itinerary.batch_id = later.id
    result = upload(db, itinerary)
    assert result["status"] == "draft", result
    assert set(result["document_ids"]) == {invoice.id, accepted.id, itinerary.id}
    assert db.query(models.Voucher).count() == 1


def test_linked_travel_material_stays_with_group_when_payment_missing(ledger):
    db, doc, invoice = ledger
    itinerary = doc("travel_itinerary", reference_invoice_no="12345678", total_amount="200.00")
    result = upload(db, itinerary)
    assert result["status"] in {"review", "prefill"}, result
    assert result["document_ids"] == [invoice.id, itinerary.id]
    assert not db.query(models.Voucher).count()


def test_manual_supplement_to_selected_draft_keeps_original_number_and_requires_review(ledger):
    from app.intake_guard import IntakePostingReview
    from app.intake_router import AttachSelection, confirm_attachment
    db, doc, invoice = ledger
    draft = models.Voucher(tenant_id=1,voucher_no="ORIGINAL-1",voucher_date=datetime(2026, 11, 21).date(),
                           status="draft",total_debit=200,total_credit=200)
    db.add(draft)
    db.flush()
    order = doc("order", order_no="ORDER123", total_amount="200.00")
    request = AttachSelection(document_ids=[order.id], voucher_id=draft.id, draft_only=True)
    assert confirm_attachment(request, db, None) == {"voucher_id": draft.id, "status": "draft"}
    assert confirm_attachment(request, db, None)["voucher_id"] == draft.id
    assert order.voucher_id == draft.id and db.query(models.Attachment).count()==1
    assert draft.voucher_no=="ORIGINAL-1" and draft.total_debit==draft.total_credit==200
    review=db.query(IntakePostingReview).filter_by(voucher_id=draft.id).one()
    review.fingerprint="old"
    review.reviewed_at=datetime(2026,12,21)
    fresh=doc("order", order_no="ORDER123", total_amount="200.00")
    confirm_attachment(AttachSelection(document_ids=[fresh.id],voucher_id=draft.id,draft_only=True),db,None)
    assert review.reviewed_at is None and review.fingerprint==""
    draft.status="posted"
    db.commit()
    with pytest.raises(HTTPException,match="已提交审批或已入账"):
        confirm_attachment(AttachSelection(document_ids=[invoice.id],voucher_id=draft.id,draft_only=True),db,None)
    assert invoice.voucher_id is None
