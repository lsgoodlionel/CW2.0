"""版本化财务模板仅在当前账套批准后产生建议。"""
from fastapi import HTTPException, Request
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.financial_rules import (FinancialRule, RuleIn, ApprovalIn, approve_rule, create_rule,
                                 match_approved, preview_rule, document_preview, DocumentPreviewIn, retire_rule)
from app.intake_account_rules import Evidence
from app.models import Account, CompanyInfo
from app.intake_models import IntakeDocument
from app.tenant import set_current_tenant


def test_rule_versions_approval_and_manual_template():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add_all([
                Account(tenant_id=1, code="6602", name="管理费用", category="profit", direction="debit"),
                Account(tenant_id=1, code="2202", name="应付账款", category="liability", direction="credit"),
                Account(tenant_id=2, code="6603", name="其他账套费用", category="profit", direction="debit"),
            ])
            db.add(CompanyInfo(tenant_id=1, name="本企业", tax_number="BUYERTAX123456789"))
            db.add(IntakeDocument(tenant_id=1, sha256="a" * 64, original_name="test.xml", stored_path="/tmp/test.xml", mime_type="application/xml", size_bytes=1, document_type="invoice", extracted_fields={"buyer_tax_id": {"value": "BUYERTAX123456789"}, "description": {"value": "服务器租赁"}}, warnings=[]))
            db.commit()
            document_id = db.query(IntakeDocument).first().id
            payload = RuleIn(name="租赁未付款", signal="服务器租赁", role="buyer", event="unpaid",
                             rationale="本账套财务审核后适用", lines=[
                                 {"side": "debit", "account_code": "6602", "amount_basis": "manual"},
                                 {"side": "credit", "account_code": "2202", "amount_basis": "manual"}])
            first = create_rule(payload, db)
            evidence = Evidence("buyer", "unpaid", ("服务器租赁",), ())
            assert first["version"] == 1 and match_approved(db, evidence) is None
            preview = preview_rule(first["id"], db)
            assert all(line["amount"] is None and line["requires_manual_review"] for line in preview["lines"])
            approve_rule(first["id"], ApprovalIn(confirmed_accounting_policy=True, approval_note="已由本账套财务核定租赁科目口径"), db)
            assert match_approved(db, evidence).id == first["id"]
            request = Request({"type": "http", "state": {"user": type("User", (), {"is_super_admin": True})()}})
            document_result = document_preview(DocumentPreviewIn(document_id=document_id, business_context="尚未付款"), request, db)
            assert document_result["matched"] is True
            assert len(document_result["lines"]) == 2
            assert all(line["amount"] is None for line in document_result["lines"])
            second = create_rule(payload, db)
            assert second["version"] == 2 and match_approved(db, evidence).id == first["id"]
            approve_rule(second["id"], ApprovalIn(confirmed_accounting_policy=True, approval_note="已由本账套财务核定新版本口径"), db)
            assert db.get(FinancialRule, first["id"]).status == "retired"
            assert match_approved(db, evidence).id == second["id"]
            conflicting = create_rule(payload.model_copy(update={"name": "另一个租赁规则"}), db)
            try:
                approve_rule(conflicting["id"], ApprovalIn(confirmed_accounting_policy=True, approval_note="已由本账套财务核定另一规则口径"), db)
                assert False, "conflicting approved conditions must fail"
            except HTTPException as error:
                assert error.status_code == 409
            company = db.query(CompanyInfo).first()
            original_tax_id = company.tax_number
            company.tax_number = "CHANGEDTAX123456789"
            db.commit()
            assert match_approved(db, evidence) is None
            company.tax_number = original_tax_id
            db.commit()
            assert match_approved(db, evidence).id == second["id"]
            retire_rule(second["id"], db)
            assert match_approved(db, evidence) is None
            set_current_tenant(2)
            assert match_approved(db, evidence) is None
            try:
                approve_rule(second["id"], ApprovalIn(confirmed_accounting_policy=True, approval_note="已由本账套财务核定新版本口径"), db)
                assert False, "cross tenant approval must fail"
            except HTTPException as error:
                assert error.status_code == 404
    finally:
        set_current_tenant(None)
