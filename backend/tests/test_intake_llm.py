"""模型输出只可引用当前租户已启用的科目。"""
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.intake_llm import suggest_account
from app.intake_account_rules import classify, model_eligible
from app.intake_models import IntakeDocument
from app.intake_feedback import AccountSuggestionFeedback
from app.llm_settings import LlmSettings
from app.models import Account, CompanyInfo
from app.tenant import set_current_tenant


def test_model_account_validation_and_fallback():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add_all([
                CompanyInfo(tenant_id=1, name="本账套企业", tax_number="BUYER-TAX"),
                IntakeDocument(tenant_id=1, sha256="a" * 64, original_name="a.xml",
                               stored_path="/tmp/a", mime_type="application/xml", size_bytes=10,
                               document_type="invoice", extracted_fields={
                                   "description": {"value": "办公租赁"},
                                   "buyer_tax_id": {"value": "BUYER-TAX"}}, warnings=[]),
                Account(tenant_id=1, code="6602", name="管理费用", category="profit",
                        direction="debit", is_active=True),
                Account(tenant_id=1, code="1123", name="预付账款", category="asset",
                        direction="debit", is_active=False),
                Account(tenant_id=2, code="9999", name="其他账套", category="profit",
                        direction="debit", is_active=True),
                LlmSettings(tenant_id=1, base_url="https://example.com/", model="test",
                            encrypted_api_key="encrypted", enabled=True),
            ])
            db.commit()
            document = db.query(IntakeDocument).first()
            active = db.query(Account).filter_by(code="6602").first()
            inactive = db.query(Account).filter_by(code="1123").first()
            foreign = db.scalar(select(Account).where(
                Account.code == "9999").execution_options(skip_tenant=True))
            with patch("app.intake_llm._public_gateway", return_value=True), \
                 patch("app.intake_llm._fernet") as fernet, \
                 patch("app.intake_llm._ask_model") as ask:
                fernet.return_value.decrypt.return_value = b"test-key"
                ask.return_value = {"account_id": foreign.id, "reason": "wrong", "confidence": 1}
                assert suggest_account(db, document.id) is None
                ask.return_value = {"account_id": inactive.id, "reason": "wrong", "confidence": 1}
                assert suggest_account(db, document.id) is None
                ask.return_value = {"account_id": active.id, "reason": "办公", "confidence": 0.7,
                                    "amount": 90000, "entry": "ignored"}
                suggestion = suggest_account(db, document.id)
                assert suggestion.account_id == active.id
                assert suggestion.reason == "办公"
                assert suggestion.source == "model"
                assert suggestion.feedback_id is not None and suggestion.feedback_status == "pending"
                logged = db.get(AccountSuggestionFeedback, suggestion.feedback_id)
                assert logged.signals == ["办公租赁"] and logged.suggested_account_code == "6602"
                assert "办公" not in logged.review_note
                assert not hasattr(suggestion, "amount")
                sent_signals = ask.call_args.args[3]
                assert sent_signals == "办公租赁"
                assert "account_id" not in sent_signals
                assert all(item["code"] != "1123" for item in ask.call_args.args[5])
                assert all("name" not in item for item in ask.call_args.args[5])
                ask.side_effect = TimeoutError()
                assert suggest_account(db, document.id) is None
            set_current_tenant(2)
            with pytest.raises(HTTPException) as error:
                suggest_account(db, document.id)
            assert error.value.status_code == 404
    finally:
        set_current_tenant(None)


def test_historical_narrow_rules_precede_model_and_do_not_infer_payment():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(CompanyInfo(tenant_id=1, name="本账套企业", tax_number="BUYER-TAX"))
            db.add_all([
                Account(tenant_id=1, code="6602", name="管理费用", category="profit",
                        direction="debit", is_active=True),
                Account(tenant_id=1, code="6603", name="财务费用", category="profit",
                        direction="debit", is_active=True),
                Account(tenant_id=1, code="1002", name="银行存款", category="asset",
                        direction="debit", is_active=True),
                Account(tenant_id=1, code="6001", name="主营业务收入", category="profit",
                        direction="credit", is_active=True),
                LlmSettings(tenant_id=1, base_url="https://example.com/", model="test", encrypted_api_key="encrypted", enabled=True),
            ])
            db.add_all([
                IntakeDocument(tenant_id=1, sha256=character * 64, original_name=f"{character}.xml",
                               stored_path="/tmp/not-used", mime_type="application/xml", size_bytes=1,
                               document_type="invoice", extracted_fields={
                                   "description": {"value": description},
                                   "buyer_tax_id": {"value": "BUYER-TAX"}}, warnings=[])
                for character, description in (("a", "服务器租赁费"), ("b", "银行账户管理费"),
                                               ("c", "通讯费"), ("d", "车辆油费"),
                                               ("e", "红字冲销服务器租赁费"),
                                               ("h", "*汽油*95号车用汽油"),
                                               ("i", "*生产生活服务*其他有形 动产经营租赁服务"))
            ])
            db.commit()
            documents = {item.extracted_fields["description"]["value"]: item
                         for item in db.query(IntakeDocument).all()}
            with patch("app.intake_llm._ask_model") as ask:
                rental = suggest_account(db, documents["服务器租赁费"].id)
                assert rental.account_code == "6602" and rental.source == "rule"
                assert rental.confidence is None
                assert "付款" in "".join(rental.warnings)
                assert suggest_account(db, documents["银行账户管理费"].id).account_code == "6603"
                assert suggest_account(db, documents["通讯费"].id).account_code == "6602"
                assert suggest_account(db, documents["车辆油费"].id) is None
                assert suggest_account(db, documents["车辆油费"].id, "费用报销").account_code == "6602"
                assert suggest_account(db, documents["*汽油*95号车用汽油"].id) is None
                assert suggest_account(db, documents["*汽油*95号车用汽油"].id, "费用报销").account_code == "6602"
                generic = classify(documents["*生产生活服务*其他有形 动产经营租赁服务"], "本账套企业", "BUYER-TAX")
                assert "有形动产经营租赁" in generic.signals
                assert "服务器租赁" not in generic.signals
                assert not model_eligible(generic)
                assert suggest_account(db, documents["*生产生活服务*其他有形 动产经营租赁服务"].id) is None
                assert suggest_account(db, documents["服务器租赁费"].id, "已经付款").account_code == "6602"
                assert suggest_account(db, documents["红字冲销服务器租赁费"].id) is None
                assert suggest_account(db, documents["服务器租赁费"].id, "退款或红冲") is None
                ask.assert_not_called()
    finally:
        set_current_tenant(None)


def test_seller_rule_requires_fulfillment_and_model_receives_only_safe_labels():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(CompanyInfo(tenant_id=1, name="本账套企业", tax_number="SELLER-TAX"))
            db.add_all([
                Account(tenant_id=1, code="6001", name="主营业务收入", category="profit",
                        direction="credit", is_active=True),
                Account(tenant_id=1, code="6602", name="管理费用", category="profit",
                        direction="debit", is_active=True),
                LlmSettings(tenant_id=1, base_url="https://example.com/", model="test",
                            encrypted_api_key="encrypted", enabled=True),
                IntakeDocument(tenant_id=1, sha256="f" * 64, original_name="f.xml",
                               stored_path="/tmp/not-used", mime_type="application/xml", size_bytes=1,
                               document_type="invoice", extracted_fields={
                                   "description": {"value": "技术服务"},
                                   "seller_tax_id": {"value": "SELLER-TAX"}}, warnings=[]),
                IntakeDocument(tenant_id=1, sha256="g" * 64, original_name="g.xml",
                               stored_path="/tmp/not-used", mime_type="application/xml", size_bytes=1,
                               document_type="invoice", extracted_fields={
                                   "description": {"value": "办公租赁 客户王某 电话13812345678"},
                                   "buyer_tax_id": {"value": "SELLER-TAX"}}, warnings=[]),
            ])
            db.commit()
            document = db.query(IntakeDocument).first()
            buyer_document = db.query(IntakeDocument).filter_by(original_name="g.xml").first()
            with patch("app.intake_llm._ask_model") as ask:
                recognized = suggest_account(db, document.id, "服务已经完成")
                assert recognized.account_code == "6001" and recognized.source == "rule"
                assert recognized.business_event == "service_fulfilled"
                assert suggest_account(db, document.id, "仅开票尚未履约") is None
                ask.assert_not_called()
            with patch("app.intake_llm._public_gateway", return_value=True), \
                 patch("app.intake_llm._fernet") as fernet, \
                 patch("app.intake_llm._ask_model") as ask:
                fernet.return_value.decrypt.return_value = b"test-key"
                ask.return_value = {"account_id": None}
                assert suggest_account(db, buyer_document.id) is None
                assert ask.call_args.args[3] == "办公租赁"
                assert "王某" not in str(ask.call_args)
                assert "13812345678" not in str(ask.call_args)
                assert ask.call_args.args[4] == "role=buyer;event=invoice_only"
    finally:
        set_current_tenant(None)


def test_seller_name_alone_cannot_trigger_a_financial_account():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add_all([
                Account(tenant_id=1, code="6602", name="管理费用", category="profit",
                        direction="debit", is_active=True),
                Account(tenant_id=1, code="6603", name="财务费用", category="profit",
                        direction="debit", is_active=True),
                LlmSettings(tenant_id=1, base_url="https://example.com/", model="test",
                            encrypted_api_key="encrypted", enabled=True),
                IntakeDocument(tenant_id=1, sha256="h" * 64, original_name="h.xml",
                               stored_path="/tmp/not-used", mime_type="application/xml", size_bytes=1,
                               document_type="invoice", extracted_fields={
                                   "seller_name": {"value": "某通信服务公司"},
                                   "amount": {"value": "100.00"}}, warnings=[]),
                IntakeDocument(tenant_id=1, sha256="i" * 64, original_name="i.xml",
                               stored_path="/tmp/not-used", mime_type="application/xml", size_bytes=1,
                               document_type="unknown", extracted_fields={
                                   "description": {"value": "银行账户管理费"}}, warnings=[]),
                IntakeDocument(tenant_id=1, sha256="j" * 64, original_name="j.xml",
                               stored_path="/tmp/not-used", mime_type="application/xml", size_bytes=1,
                               document_type="invoice", extracted_fields={
                                   "description": {"value": "办公租赁"}}, warnings=[]),
            ])
            db.commit()
            document = db.query(IntakeDocument).first()
            with patch("app.intake_llm._ask_model") as ask:
                assert suggest_account(db, document.id, "银行手续费") is None
                bank_document = db.query(IntakeDocument).filter_by(original_name="i.xml").first()
                bank = suggest_account(db, bank_document.id)
                assert bank.account_code == "6603" and bank.party_role == "unknown"
                assert "角色" in "".join(bank.warnings)
                unknown_document = db.query(IntakeDocument).filter_by(original_name="j.xml").first()
                assert suggest_account(db, unknown_document.id) is None
                ask.assert_not_called()
    finally:
        set_current_tenant(None)
