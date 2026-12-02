"""草稿预填只取原件与唯一适用规则，金额不明时不编造平衡分录。"""
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.intake_draft_proposal import draft_proposal
from app.intake_router import ProposalSelection, create_auto_draft
from app.intake_models import IntakeDocument
from app.models import Account, CompanyInfo, Customer, SubAccount, Voucher
from app.seed_accounts import ACCOUNTS
from app.seed_financial_rules import seed_financial_rule_presets
from app.tenant import set_current_tenant


def _field(value):
    return {"value": value, "original_text": value, "source": "test"}


def test_proposal_fills_rule_amount_and_party_but_never_uses_invoice_date_as_business_date():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(CompanyInfo(tenant_id=1, name="本公司", tax_number="BUYER123", accounting_standard="小企业会计准则"))
            db.add(Customer(tenant_id=1, name="供应商", tax_number="SELLER123", is_active=True))
            db.add_all(Account(tenant_id=1, code=code, name=name, category=category,
                               direction=direction) for code, name, category, direction in ACCOUNTS)
            db.flush()
            admin = db.scalar(select(Account).where(Account.tenant_id == 1, Account.code == "6602"))
            db.add(SubAccount(tenant_id=1, account_id=admin.id, code="660201", name="办公费", is_active=True))
            seed_financial_rule_presets(db)
            db.add(IntakeDocument(tenant_id=1, sha256="a" * 64, original_name="invoice.xml",
                                  stored_path="/tmp/invoice.xml", mime_type="application/xml", size_bytes=1,
                                  document_type="invoice", warnings=[], extracted_fields={
                                      "buyer_tax_id": _field("BUYER123"), "seller_tax_id": _field("SELLER123"),
                                      "seller_name": _field("供应商"), "description": _field("办公用品"),
                                      "issued_on": _field("2026-11-30"), "total_amount": _field("100.00"),
                                      "tax_amount": _field("0.00"),
                                  }))
            db.commit()
            doc = db.scalar(select(IntakeDocument))
            first = draft_proposal(db, [doc.id])
            assert first["entries"] == []
            assert first["invoice_date"] == "2026-11-30"
            assert first["voucher_date"] is None
            second = draft_proposal(db, [doc.id], "尚未付款")
            assert second["customer_name"] == "供应商"
            assert second["entries"][0]["debit"] == "100.00"
            assert second["entries"][1]["credit"] == "100.00"
            assert second["voucher_date"] is None
            doc.extracted_fields = {**doc.extracted_fields, "tax_amount": _field("9.00")}
            db.flush()
            taxed = draft_proposal(db, [doc.id], "尚未付款")
            assert all(row["debit"] == "0" and row["credit"] == "0" for row in taxed["entries"])
            assert not taxed["ready_to_save"]
    finally:
        set_current_tenant(None)


def test_matching_invoice_and_receipt_create_reviewable_draft(tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(CompanyInfo(tenant_id=1, name="本公司", tax_number="BUYER123", accounting_standard="小企业会计准则"))
            db.add(Customer(tenant_id=1, name="供应商", tax_number="SELLER123", is_active=True))
            db.add_all(Account(tenant_id=1, code=code, name=name, category=category,
                               direction=direction) for code, name, category, direction in ACCOUNTS)
            db.flush()
            admin = db.scalar(select(Account).where(Account.tenant_id == 1, Account.code == "6602"))
            db.add(SubAccount(tenant_id=1, account_id=admin.id, code="660201", name="办公费", is_active=True))
            seed_financial_rule_presets(db)
            invoice_path = tmp_path / "invoice.xml"
            payment_path = tmp_path / "payment.pdf"
            invoice_path.write_bytes(b"invoice")
            payment_path.write_bytes(b"payment")
            db.add_all([
                IntakeDocument(tenant_id=1, sha256="a" * 64, original_name="invoice.xml",
                    stored_path=str(invoice_path), mime_type="application/xml", size_bytes=7,
                    document_type="invoice", warnings=[], extracted_fields={
                        "buyer_tax_id": _field("BUYER123"), "seller_tax_id": _field("SELLER123"),
                        "seller_name": _field("供应商"), "description": _field("办公用品"),
                        "service_period": _field("2026-11"), "total_amount": _field("100.00"),
                        "tax_amount": _field("0.00"),
                    }),
                IntakeDocument(tenant_id=1, sha256="b" * 64, original_name="payment.pdf",
                    stored_path=str(payment_path), mime_type="application/pdf", size_bytes=7,
                    document_type="payment", warnings=[], extracted_fields={
                        "merchant": _field("供应商"), "service_period": _field("2026-11"),
                        "transaction_amount": _field("100.00"), "transaction_on": _field("2026-11-30"),
                    }),
            ])
            db.commit()
            ids = [row.id for row in db.scalars(select(IntakeDocument).order_by(IntakeDocument.id))]
            preview = draft_proposal(db, ids)
            assert preview["business_context"] == "已经付款"
            assert preview["ready_to_save"]
            invoice = db.get(IntakeDocument, ids[0])
            invoice.warnings = ["票面金额冲突"]
            db.flush()
            assert not draft_proposal(db, ids)["ready_to_save"]
            invoice.warnings = []
            db.flush()
            result = create_auto_draft(ProposalSelection(document_ids=ids), db, None)
            assert result["status"] == "draft"
            assert create_auto_draft(ProposalSelection(document_ids=ids), db, None)["voucher_id"] == result["voucher_id"]
            voucher = db.get(Voucher, result["voucher_id"])
            assert {item.kind for item in voucher.attachments} == {"invoice", "receipt"}
    finally:
        set_current_tenant(None)
