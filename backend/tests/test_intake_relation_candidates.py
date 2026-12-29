from decimal import Decimal

import pytest
from fastapi import HTTPException

from app import models
from app.intake_models import IntakeDocument
from app.intake_relation_candidates import relation_candidates, manual_proposal
from tests.test_intake_reconcile import ledger  # noqa: F401
from tests.test_intake_settlement import bank, bill, setup


REASON = "逐张核对订单和回单"
ORDER = "BIZ20261001"


def change(doc, **fields):
    doc.extracted_fields = {**doc.extracted_fields, **{k: {"value": v} for k, v in fields.items()}}


def purchase(ledger, purpose="办公用品"):
    db, doc, _ = ledger
    setup(db)
    bills = [bill(doc, str(i), purpose, v, order_no=ORDER, tax_amount="0")
             for i, v in enumerate(("120", "180"), 10000001)]
    payment = bank(doc, purpose, "供应商", order_no=ORDER)
    order = doc("order", order_no=ORDER, total_amount="300.00", seller_name="供应商", buyer_name="本企业")
    return db, doc, [*bills, payment, order]


def test_whole_order_group_and_manual_proposal(ledger):
    db, _, docs = purchase(ledger)
    result = relation_candidates(db, docs[::-1], {docs[-1].id})
    assert len(result) == 1 and result[0]["strength"] == "strong" and not result[0]["missing"]
    assert result[0]["document_ids"] == sorted(d.id for d in docs)
    assert all(item["present"] for item in result[0]["checklist"])
    proposal = manual_proposal(db, docs, REASON)
    assert proposal["ready_to_save"], proposal["missing"]
    assert len(proposal["entries"]) == 3
    assert sum(Decimal(e["credit"]) for e in proposal["entries"]) == 300
    assert proposal["document_ids"] == result[0]["document_ids"]
    assert db.query(models.Voucher).count() == 0 and all(not d.voucher_id for d in docs)


@pytest.mark.parametrize("paid", [True, False])
def test_combined_acceptance_must_cover_all_invoices(ledger, paid):
    db, doc, docs = purchase(ledger, "原材料采购")
    if not paid:
        db.delete(docs.pop(2))
        db.flush()
    accepted = doc("acceptance", order_no=ORDER, acceptance_no="YS110101", acceptance_status="合格",
                   acceptance_on="2026-10-31", settlement_status="已付款" if paid else "未付款",
                   buyer_name="本企业", seller_name="供应商", total_amount="300")
    docs.append(accepted)
    proposal = manual_proposal(db, docs, REASON)
    assert proposal["ready_to_save"], proposal["missing"]
    assert sum(Decimal(e["debit"]) for e in proposal["entries"]) == 300
    assert ("已付款" if paid else "未付款") in proposal["business_context"]
    change(accepted, total_amount="120")
    assert not manual_proposal(db, docs, REASON)["ready_to_save"]
    change(accepted, total_amount="300", acceptance_status="拒收")
    assert not manual_proposal(db, docs, REASON)["ready_to_save"]


def test_file_name_date_and_amount_are_never_payment_authorization(ledger):
    db, doc, _ = ledger
    setup(db)
    invoice = bill(doc, "20261088", "办公用品", "300", tax_amount="0")
    pay = bank(doc, "办公用品", "供应商")
    invoice.original_name = "办公采购-2026-发票.pdf"
    pay.original_name = "办公采购-2026-回单.jpg"
    row, = relation_candidates(db, [invoice, pay], [invoice.id])
    assert row["strength"] == "weak" and row["missing"]
    assert any("文件名" in x for x in row["reasons"])
    assert not manual_proposal(db, [invoice, pay], "我确认已经付款并且可以抵扣")["ready_to_save"]
    change(invoice, order_no="AA000111")
    change(pay, order_no="BB000222")
    assert relation_candidates(db, [invoice, pay], [invoice.id]) == []


def test_numbered_uploads_offer_cross_batch_clue_without_authorizing_draft(ledger):
    db, doc, _ = ledger
    setup(db)
    invoice = bill(doc, "20261088", "办公用品", "300", tax_amount="0")
    invoice.original_name = "25_办公用品_发票.pdf"
    order = doc("order", order_no="ORDER99901")
    order.original_name = "25_订单截图.jpeg"
    row, = relation_candidates(db, [invoice, order], [invoice.id])
    assert row["strength"] == "weak"
    assert row["document_ids"] == sorted((invoice.id, order.id))
    assert any("序号一致" in reason for reason in row["reasons"])
    assert row["missing"]
    assert not manual_proposal(db, [invoice, order], REASON)["ready_to_save"]

    unrelated = doc("invoice", invoice_no="20261089")
    unrelated.original_name = "25_另一张发票.pdf"
    assert not any("序号一致" in reason for row in relation_candidates(
        db, [invoice, order, unrelated], [invoice.id]) for reason in row["reasons"])


def test_no_bridge_between_different_orders_or_tenants(ledger):
    db, doc, docs = purchase(ledger)
    other = doc("invoice", invoice_no="30300010", order_no="DIFF1234", total_amount="300")
    other.tenant_id = 2
    assert not relation_candidates(db, docs + [other], {other.id})
    with pytest.raises(HTTPException):
        manual_proposal(db, [docs[0], other], REASON)
    other.tenant_id = 1
    change(other, order_no=ORDER)
    db.flush()
    assert not manual_proposal(db, docs, REASON)["ready_to_save"]
    other.voucher_id = 1
    assert not relation_candidates(db, [other, docs[0]], {docs[0].id})


@pytest.mark.parametrize("changes", [
    {"transaction_amount": "150"}, {"transaction_status": "失败"}, {"transaction_no": ""},
    {"payee_name":"其他企业"}, {"payee_tax_id":"BADTAX"}, {"transaction_on":"2026-11-01"},
    {"currency":"USD"}, {"transaction_amount":"NaN"}, {"description":"冲正"},
])
def test_matching_order_number_does_not_override_evidence(ledger, changes):
    db, _, docs = purchase(ledger)
    change(docs[2], **changes)
    row, = relation_candidates(db, docs, {docs[2].id})
    assert row["missing"]
    proposal = manual_proposal(db, docs, REASON)
    assert not proposal["ready_to_save"] and proposal["missing"]


def test_claim_items_match_as_a_multiset_never_as_a_subset(ledger):
    db, doc, _ = ledger
    invoices = [bill(doc, str(i), "汽油", "100") for i in range(11001100, 11001102)]
    claim = doc("expense_claim", claim_no="BX20260001", description="油费", claim_items="100|100",
                service_period="2026-10", total_amount="200", claimant_name="职工甲")
    row, = relation_candidates(db, [*invoices, claim], {claim.id})
    assert row["strength"] == "weak" and row["missing"]
    assert row["document_ids"] == sorted(d.id for d in invoices + [claim])
    invoices.append(bill(doc, "11001102", "汽油", "100"))
    assert not relation_candidates(db, [*invoices, claim], {claim.id})


def test_tax_amount_and_return_trip_are_only_review_hints(ledger):
    db, doc, _ = ledger
    tax = doc("tax_payment", taxpayer_id="BUYER", total_amount="129", occurred_on="2026-10-12")
    paid = doc("payment", taxpayer_id="BUYER", transaction_amount="129", transaction_on="2026-10-12", description="缴税")
    forward = doc("payment", payer_name="本企业", payee_name="职工", transaction_amount="10", transaction_on="2026-11-10")
    reverse = doc("payment", payer_name="职工", payee_name="本企业", transaction_amount="10", transaction_on="2026-11-10",
                  description="转账退款")
    docs = [tax, paid, forward, reverse]
    result = relation_candidates(db, docs, [d.id for d in docs])
    assert len(result) == 2 and all(r["strength"] == "weak" and r["missing"] for r in result)
    assert any("缴税日期" in x for r in result for x in r["reasons"])
    assert any("退款" in x for r in result for x in r["reasons"])
    change(paid, taxpayer_id="OTHER")
    change(reverse, payee_name="其他企业")
    assert not relation_candidates(db, docs, [d.id for d in docs])


def test_contradictory_invoice_reference_never_confirms_payment(ledger):
    db, _, docs = purchase(ledger)
    change(docs[2], invoice_no="98765432")
    assert not manual_proposal(db, docs, REASON)["ready_to_save"]


def test_late_claim_bill_enters_review_not_automatic_posting(ledger):
    db, doc, _ = ledger
    fuel = bill(doc, "99800011", "汽油", "100")
    claim = doc("expense_claim", claim_no="BX20260001", description="油费", claim_items="100",
                service_period="2026-09", total_amount="100", claimant_name="职工甲")
    row, = relation_candidates(db, [fuel, claim], [claim.id])
    assert row["strength"] == "weak" and any("跨期" in m for m in row["missing"])


def test_large_same_price_batch_returns_review_suggestions_not_failure(ledger):
    db,doc,_=ledger
    selected=[]
    for i in range(34):
        invoice=doc('invoice',invoice_no=str(12000000+i),buyer_name='本企业',buyer_tax_id='BUYER',
                    seller_name='供应商',seller_tax_id='SELLER',total_amount='10.00',issued_on='2026-11-20')
        pay=doc('payment',payer_name='本企业',payee_name='供应商',transaction_amount='10.00',transaction_on='2026-11-20')
        selected.extend([invoice.id,pay.id])
    rows=relation_candidates(db,db.query(IntakeDocument).all(),selected)
    assert len(rows)<=100 and rows
    assert all(r['strength']=='weak' for r in rows)


def test_shared_order_does_not_require_checkout_to_repeat_invoice_parties(ledger):
    from app.intake_router import complete_upload, UploadSelection
    db, _, docs = purchase(ledger)
    order=docs[-1]
    order.extracted_fields={k:v for k,v in order.extracted_fields.items() if k not in {'buyer_name','seller_name'}}
    # The invoice and bank receipt still explicitly agree on both parties; order repeats its exact full ID/total.
    proposal=manual_proposal(db,docs,REASON)
    assert proposal['ready_to_save'],proposal['missing']
    saved=complete_upload(UploadSelection(document_ids=[order.id],include_related=True),db,None)
    assert saved['status']=='draft',saved
    assert set(saved['document_ids'])=={d.id for d in docs}
    assert db.query(models.Voucher).count()==1
    again=complete_upload(UploadSelection(document_ids=[order.id],include_related=True),db,None)
    assert again['voucher_id']==saved['voucher_id']
    assert db.query(models.Voucher).count()==1


def test_counterparty_auto_prepare_respects_permissions_identity_inactive_and_idempotency(ledger):
    from types import SimpleNamespace
    from app.intake_counterparties import prepare
    db,doc,_=ledger
    company=db.query(models.CompanyInfo).one();company.tax_number='A'*18
    invoice=doc('invoice',invoice_no='12345678901234567890',buyer_name=company.name,buyer_tax_id='A'*18,
                seller_name='合成供应商乙',seller_tax_id='B'*18,total_amount='100')
    denied=SimpleNamespace(is_super_admin=False,roles=[])
    assert prepare(db,1,[invoice],denied)==0
    root=SimpleNamespace(is_super_admin=True)
    assert prepare(db,1,[invoice],root)==1
    assert prepare(db,1,[invoice],root)==0
    saved=db.query(models.Customer).filter_by(tax_number='B'*18).one()
    saved.is_active=False;db.flush()
    assert prepare(db,1,[invoice],root)==0 and not saved.is_active
    change(invoice,seller_name='同税号不同抬头')
    assert prepare(db,1,[invoice],root)==0 and saved.name=='合成供应商乙'


def test_rank_original_currency_clue_ahead_of_filename_without_promoting_it(ledger):
    db, doc, _ = ledger
    order = doc("order", currency="USD", total_amount="19.99", order_date="2026-11-20")
    order.original_name = "07_境外软件订单.jpg"
    filename = doc("payment_proof", original_currency="EUR", original_amount="19.99", transaction_on="2026-11-20")
    filename.original_name = "07_消费截图.png"
    actual = doc("payment_proof", original_currency="USD", original_amount="19.99",
                 transaction_amount="142.11", transaction_on="2026-11-21")
    ranked = relation_candidates(db, [order, filename, actual], {order.id})
    assert ranked[0]["document_ids"] == [order.id, actual.id]
    assert any("原币币种" in reason for reason in ranked[0]["reasons"])
    assert all(row["strength"] == "weak" for row in ranked)
    assert not any("原币币种" in reason for reason in ranked[1]["reasons"])
    checklist = {item["label"]:item["present"] for item in ranked[0]["checklist"]}
    assert checklist == {"发票或其他业务凭据":False,"结算或报销依据":False,
                         "订单或业务明细":True,"原币、本币及汇率依据":False}
    assert not manual_proposal(db, [order, actual], REASON)["ready_to_save"]


def test_ride_platform_clue_does_not_link_solely_by_brand(ledger):
    db, doc, _ = ledger
    invoice = doc("invoice", description="交通运输服务客运服务费", seller_name="享道出行合成商家",
                  total_amount="101.69", buyer_name="本企业")
    trip = doc("travel_itinerary", travel_platform="享道", total_amount="101.69")
    row, = relation_candidates(db, [invoice, trip], {trip.id})
    assert row["strength"] == "weak"
    assert "出行平台与销方名称线索一致，仅供核对" in row["reasons"]
    assert not manual_proposal(db, [invoice, trip], REASON)["ready_to_save"]
    change(trip,total_amount="102.00")
    assert not relation_candidates(db, [invoice, trip], {trip.id})


def test_ride_itinerary_is_suggested_without_authorizing_a_voucher(ledger):
    from app.intake_reconcile import reconcile
    from app.intake_relation_candidates import TRAVEL_REVIEW

    db, doc, _ = ledger
    inv = doc("invoice", seller_name="滴滴出行科技有限公司", buyer_name="本企业",
              seller_tax_id="SELLER", buyer_tax_id="BUYER", invoice_no="20261088",
              description="交通运输服务", total_amount="31.80", issued_on="2026-10-03")
    trip = doc("travel_itinerary", travel_platform="滴滴", service_from="2026-09-28",
               service_until="2026-09-28", total_amount="31.80")
    row, = reconcile(db, 1, [inv.id, trip.id], False)
    assert row["document_ids"] == [inv.id, trip.id] and TRAVEL_REVIEW in row["evidence"]
    assert row["action"] is None and not row["open_prefill"]
    duplicate = doc("travel_itinerary", travel_platform="滴滴", service_from="2026-09-28",
                    service_until="2026-09-28", total_amount="31.80")
    assert not any(TRAVEL_REVIEW in r["evidence"] for r in reconcile(db, 1, [inv.id, trip.id, duplicate.id], False))
    change(trip, travel_platform="曹操")
    assert not any(TRAVEL_REVIEW in r["reasons"] for r in relation_candidates(db, [inv, trip], [inv.id]))


def test_apple_paypal_and_real_card_original_currency_match_for_review(ledger):
    from app.intake_reconcile import reconcile
    from app.intake_relation_candidates import APPLE_REVIEW
    from app.intake_service import extract_text_fields

    db, doc, _ = ledger
    source = extract_text_fields(
        "PayPal\nTransaction ID: 1200TEST00001\n交易日期: 2026-10-02\nPaid to: Apple Inc\nAmount paid: USD 9.99",
        "image:ocr")
    pp = doc("payment_proof", **{key:item["value"] for key,item in source.items()})
    card = doc("payment_proof", statement_descriptor="PP*APPLE.COM/BILL", transaction_on="2026-10-03",
               transaction_amount="69.73", currency="CNY", original_currency="USD",
               original_amount="9.99", card_last4="0123")
    row, = reconcile(db, 1, [pp.id, card.id], False)
    assert APPLE_REVIEW in row["evidence"] and row["action"] is None and not row["open_prefill"]
    assert "Apple 收据或订阅订单" in row["issues"][0]
    change(card, original_currency="CNY", original_amount="69.73")
    assert not any(APPLE_REVIEW in r["reasons"] for r in relation_candidates(db, [pp, card], [pp.id]))
