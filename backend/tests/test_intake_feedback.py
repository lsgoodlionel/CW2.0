"""模型建议反馈仅在本账套人工判断后聚合，不能直接成为财务规则。"""
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.intake_feedback import (AccountSuggestionFeedback, FeedbackReviewIn,
                                 feedback_bundle, record_model_suggestion, review_model_suggestion)
from app.intake_models import IntakeDocument
from app.models import Account
from app.financial_rules import FinancialRule
from app.intake_llm import _reviewed_candidate
from app.intake_account_rules import Evidence
from app.tenant import set_current_tenant


def test_model_feedback_review_and_private_aggregate():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add_all([
                Account(tenant_id=1, code="6602", name="管理费用", category="profit", direction="debit"),
                Account(tenant_id=1, code="6401", name="主营业务成本", category="profit", direction="debit"),
                Account(tenant_id=2, code="6603", name="其他账套费用", category="profit", direction="debit"),
                IntakeDocument(tenant_id=1, sha256="a" * 64, original_name="private.xml",
                    stored_path="/tmp/private.xml", mime_type="application/xml", size_bytes=1,
                    document_type="invoice", extracted_fields={}, warnings=[]),
            ])
            db.commit()
            doc = db.scalar(select(IntakeDocument))
            row = record_model_suggestion(db, 1, doc.id, "test-model", ("办公租赁",),
                                          "buyer", "unpaid", "6602")
            assert record_model_suggestion(db, 1, doc.id, "test-model", ("办公租赁",),
                                            "buyer", "unpaid", "6602").id == row.id
            try:
                review_model_suggestion(db, 1, row.id, FeedbackReviewIn(
                    decision="corrected", final_account_code="6603", note="核对业务用途"), 9)
                assert False, "cross-tenant account must be rejected"
            except HTTPException as error:
                assert error.status_code == 422
            result = review_model_suggestion(db, 1, row.id, FeedbackReviewIn(
                decision="corrected", final_account_code="6401", note="核对业务用途"), 9)
            assert result["status"] == "corrected" and result["final_account_code"] == "6401"
            bundle = feedback_bundle(db, 1)
            assert bundle["reviewed_count"] == 1
            assert bundle["groups"][0]["reviewed_account_code"] == "6401"
            assert "private.xml" not in str(bundle) and "核对业务用途" not in str(bundle)
            assert db.scalar(select(FinancialRule)) is None
            set_current_tenant(2)
            assert feedback_bundle(db, 2)["reviewed_count"] == 0
            try:
                review_model_suggestion(db, 2, row.id, FeedbackReviewIn(
                    decision="accepted", note="核对原件"), 10)
                assert False, "cross-tenant feedback must be rejected"
            except HTTPException as error:
                assert error.status_code == 404
    finally:
        set_current_tenant(None)


def test_reviewed_feedback_reuses_exact_evidence_without_creating_rule():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            account = Account(tenant_id=1, code="6602", name="管理费用", category="profit", direction="debit")
            db.add(account)
            for index in range(3):
                db.add(IntakeDocument(tenant_id=1, sha256=str(index) * 64,
                    original_name=f"{index}.xml", stored_path=f"/tmp/{index}.xml",
                    mime_type="application/xml", size_bytes=1,
                    document_type="invoice", extracted_fields={}, warnings=[]))
            db.commit()
            documents = db.scalars(select(IntakeDocument).order_by(IntakeDocument.id)).all()
            evidence = Evidence("buyer", "unpaid", ("办公用品",), ())
            for document in documents:
                row = record_model_suggestion(db, 1, document.id, "test-model", evidence.signals,
                                              evidence.role, evidence.event, account.code)
                review_model_suggestion(db, 1, row.id, FeedbackReviewIn(
                    decision="accepted", note="已核对原件"), 9)
            same = _reviewed_candidate(db, 1, documents[0].id, evidence, [account])
            assert same and same.source == "reviewed_feedback"
            cross = _reviewed_candidate(db, 1, 999, evidence, [account])
            assert cross and cross.account_code == "6602"
            assert _reviewed_candidate(db, 1, 999, Evidence("buyer", "unpaid", ("差旅服务",), ()), [account]) is None
            assert db.scalar(select(FinancialRule)) is None
    finally:
        set_current_tenant(None)
