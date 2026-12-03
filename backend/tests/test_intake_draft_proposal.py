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
            from app.intake_scenes import scene_options
            options = scene_options(db, [doc])
            assert any(s["context"] == "尚未付款" and s["source"] == "system" for s in options)
            assert not any(s["context"] == "银行回单业务已核实" for s in options)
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
            confirmed = draft_proposal(db, [doc.id], "尚未付款", True)
            assert confirmed["entries"][0]["debit"] == "100.00"
            doc.extracted_fields = {**doc.extracted_fields, "net_amount": _field("100.00")}
            assert not draft_proposal(db, [doc.id], "尚未付款", True)["can_confirm_gross"]
            doc.document_type = "payment"
            doc.extracted_fields = {k: _field(v) for k, v in {
                "transaction_amount": "100.00", "transaction_on": "2026-11-30",
                "payer_name": "供应商", "payee_name": "本公司", "description": "客户回款",
            }.items()}
            tentative = draft_proposal(db, [doc.id])
            assert tentative["entries"] and not tentative["ready_to_save"]
            bank = draft_proposal(db, [doc.id], "银行回单业务已核实")
            assert bank["ready_to_save"] and bank["entries"][0]["debit"] == "100.00"
            doc.extracted_fields = {**doc.extracted_fields, "payer_name": _field("本公司"),
                                    "payee_name": _field("供应商")}
            assert not draft_proposal(db, [doc.id], "银行回单业务已核实")["entries"]
    finally:
        set_current_tenant(None)


def test_matching_invoice_and_receipt_create_reviewable_draft(tmp_path, monkeypatch):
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
            from io import BytesIO
            from reportlab.pdfgen.canvas import Canvas
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.cidfonts import UnicodeCIDFont
            from app.config import settings
            from app.intake_service import ingest
            monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
            xml = """<?xml version="1.0" encoding="utf-8"?><Invoice>
            <fphm>12345678</fphm><gfmc>本公司</gfmc><gfsh>BUYER123</gfsh>
            <xfmc>供应商</xfmc><xfsh>SELLER123</xfsh><spmc>办公用品</spmc>
            <kprq>2026-11-29</kprq><jshj>100.00</jshj><se>0.00</se></Invoice>"""
            ingest(db, xml.encode(), "invoice.xml")
            buf = BytesIO()
            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
            page = Canvas(buf)
            page.setFont("STSong-Light", 12)
            for i, line in enumerate(["银行电子回单", "付款人：本公司", "收款人：供应商",
                                      "交易金额：100.00", "交易日期：2026-11-30"]):
                page.drawString(30, 600-i*20, line)
            page.save()
            ingest(db, buf.getvalue(), "payment.pdf")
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



def test_two_party_grouping_without_using_invoice_date_as_business_date():
    from app.intake_grouping import _link_reason, business_date
    bill = IntakeDocument(document_type="invoice", extracted_fields={
        "issued_on": _field("2026-11-30"), "buyer_name": _field("甲"),
        "seller_name": _field("乙"), "total_amount": _field("123")})
    bank = IntakeDocument(document_type="payment", extracted_fields={
        "transaction_on": _field("2026-12-01"), "payer_name": _field("甲"),
        "payee_name": _field("乙"), "transaction_amount": _field("123")})
    assert _link_reason(bill, bank) and business_date(bill) is None
    bank.extracted_fields["payee_name"] = _field("丙")
    assert not _link_reason(bank, bill)



def test_multi_invoice_receipt_mixed_tax_cross_period_and_duplicate():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            company = CompanyInfo(tenant_id=1, name="购方公司", tax_number="BUYER123", taxpayer_kind="general")
            db.add_all([company, Customer(tenant_id=1, name="销方公司", tax_number="SELLER123")])
            db.add_all(Account(tenant_id=1, code=c, name=n, category=k, direction=d)
                       for c, n, k, d in ACCOUNTS)
            db.flush()
            for code, name in [("6602", "办公费"), ("2221", "应交增值税（进项税额）")]:
                parent = db.scalar(select(Account.id).where(Account.code == code))
                db.add(SubAccount(tenant_id=1, account_id=parent, code=code+"01", name=name))
            seed_financial_rule_presets(db)

            def document(kind, key, **values):
                doc = IntakeDocument(tenant_id=1, sha256=key*64, original_name="test.xml",
                    stored_path="/tmp/test.xml", mime_type="application/xml", size_bytes=1,
                    document_type=kind, warnings=[], extracted_fields={k: _field(v) for k,v in values.items()})
                db.add(doc)
                return doc

            first, second = [document("invoice", key, invoice_no=key*20,
                buyer_tax_id="BUYER123", seller_tax_id="SELLER123", seller_name="销方公司",
                description="办公用品", issued_on="2026-11-15", total_amount="113.00",
                tax_amount="13.00", net_amount="100.00") for key in ("1","2")]
            receipt = document("payment", "3", payer_name="购方公司", payee_name="销方公司",
                               transaction_amount="226.00", transaction_on="2026-11-16")
            db.commit()
            def preview():
                db.flush()
                return draft_proposal(db, [first.id, second.id, receipt.id], "已经付款",
                    tax_choices={first.id: "deduct", second.id: "gross"})
            result = preview()
            assert result["ready_to_save"], result["missing"]
            assert [r["debit"] for r in result["entries"]] == ["100.00","13.00","0","113.00","0"]
            company.taxpayer_kind = "small"
            assert not preview()["ready_to_save"]
            company.taxpayer_kind = "general"
            first.extracted_fields = dict(first.extracted_fields, service_period=_field("2026-10"))
            assert any("跨期" in reason for reason in preview()["missing"])
            second.extracted_fields = first.extracted_fields
            assert not preview()["entries"]
    finally:
        set_current_tenant(None)

def test_tenant_scene_and_tax_basis_require_matching_entity():
    from app.financial_rules import FinancialRule
    from app.intake_scenes import scene_options
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(CompanyInfo(tenant_id=1, name="采购方", tax_number="BUYER123"))
            for c, n, k, d in ACCOUNTS:
                db.add(Account(tenant_id=1, code=c, name=n, category=k, direction=d))
            lines = [dict(account_code=c, side=s, amount_basis=b) for c,s,b in (
                ("6602","debit","net"), ("2221","debit","tax"), ("2202","credit","gross"))]
            db.add(FinancialRule(tenant_id=1, company_tax_id="BUYER123", name="本单位办公采购",
                version=1, status="approved", signal="办公用品", role="buyer", event="unpaid",
                lines=lines, rationale="测试已审核规则"))
            doc = IntakeDocument(tenant_id=1, sha256="a"*64, original_name="a.xml", stored_path="/tmp/a.xml",
                mime_type="application/xml", size_bytes=1, document_type="invoice", warnings=[], extracted_fields={
                    k:_field(v) for k,v in dict(buyer_tax_id="BUYER123", seller_tax_id="SELLER123",
                    description="办公用品", total_amount="113.00", tax_amount="13.00").items()})
            db.add(doc)
            db.flush()
            assert scene_options(db,[doc]) == [dict(context="尚未付款", rule_name="本单位办公采购", source="tenant")]
            draft = draft_proposal(db,[doc.id],"尚未付款")
            assert [(v["debit"],v["credit"]) for v in draft["entries"]] == [("100.00","0"),("13.00","0"),("0","113.00")]
            assert not draft["ready_to_save"] and any("价税合计减税额" in v for v in draft["warnings"])
            doc.extracted_fields = {**doc.extracted_fields, "net_amount":_field("无法识别")}
            conflicted = draft_proposal(db,[doc.id],"尚未付款")
            assert all(v["debit"]=="0" and v["credit"]=="0" for v in conflicted["entries"])
            doc.extracted_fields = {**doc.extracted_fields, "buyer_tax_id":_field("OTHER")}
            assert not scene_options(db,[doc])
    finally:
        set_current_tenant(None)
