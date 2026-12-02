"""模型输出只可引用当前租户已启用的科目。"""
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.intake_llm import suggest_account
from app.intake_models import IntakeDocument
from app.llm_settings import LlmSettings
from app.models import Account
from app.tenant import set_current_tenant


def test_model_account_validation_and_fallback():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add_all([
                IntakeDocument(tenant_id=1, sha256="a" * 64, original_name="a.xml",
                               stored_path="/tmp/a", mime_type="application/xml", size_bytes=10,
                               document_type="invoice", extracted_fields={
                                   "description": {"value": "办公租赁"}}, warnings=[]),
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
                assert not hasattr(suggestion, "amount")
                ask.side_effect = TimeoutError()
                assert suggest_account(db, document.id) is None
            set_current_tenant(2)
            with pytest.raises(HTTPException) as error:
                suggest_account(db, document.id)
            assert error.value.status_code == 404
    finally:
        set_current_tenant(None)
