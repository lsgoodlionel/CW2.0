"""智能收集原件与元数据的租户级备份往返。"""
import io
import json
import tempfile
import zipfile
from datetime import date
from hashlib import sha256
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import models
from app.config import settings
from app.database import Base
from app.intake_models import IntakeBatch, IntakeDocument
from app.intake_guard import IntakePostingReview
from app.intake_feedback import AccountSuggestionFeedback
from app.financial_rules import FinancialRule, FinancialRulePreset, FinancialRulePresetOverride
from app.intake_group_models import IntakeBatchGroup
from app.routers import data_io
from app.tenant import install_tenant_isolation, set_current_tenant


def test_intake_backup_restore_preserves_evidence_and_voucher_mapping():
    install_tenant_isolation()
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    old_upload_dir = settings.upload_dir
    old_mode = settings.deploy_mode
    with tempfile.TemporaryDirectory() as root:
        settings.upload_dir = root
        settings.deploy_mode = "saas"
        try:
            with Session(engine) as db:
                set_current_tenant(None)
                db.add_all([models.Tenant(id=1, name="甲", code="a"),
                            models.Tenant(id=2, name="乙", code="b")])
                db.commit()
                original = b'<?xml version="1.0"?><Invoice><Fphm>12345678</Fphm></Invoice>'
                source_path = Path(root) / "original.xml"
                source_path.write_bytes(original)
                set_current_tenant(1)
                employee=models.Employee(name='合成报账申请人',employee_no='CLAIM01',status='active')
                db.add(employee);db.flush()
                db.add(models.CompanyInfo(name='合成企业',intake_claimant_employee_id=employee.id,intake_employee_advance=True))
                voucher = models.Voucher(voucher_no="记-202612-001", voucher_date=date(2026, 12, 1),
                                         status="draft")
                db.add(voucher)
                db.flush()
                batch = IntakeBatch(idempotency_key="backup-batch", status="finished")
                db.add(batch)
                db.flush()
                db.add(IntakeDocument(
                    sha256=sha256(original).hexdigest(), original_name="original.xml",
                    stored_path=str(source_path), mime_type="application/xml",
                    size_bytes=len(original), status="assigned", document_type="invoice",
                    extracted_fields={"invoice_no": {"value": "12345678"}},
                    warnings=[], voucher_id=voucher.id, batch_id=batch.id))
                db.add(IntakePostingReview(voucher_id=voucher.id, fingerprint="a" * 64))
                db.commit()
                set_current_tenant(2)
                other = IntakeDocument(
                    sha256="f" * 64, original_name="other.xml", stored_path=str(source_path),
                    mime_type="application/xml", size_bytes=len(original),
                    status="needs_review", document_type="unknown",
                    extracted_fields={}, warnings=[])
                db.add(other)
                db.commit()
                set_current_tenant(1)
                snapshot = data_io.build_backup_zip(db)
                with zipfile.ZipFile(io.BytesIO(snapshot)) as zf:
                    payload = json.loads(zf.read("data.json"))
                    assert len(payload["intake_documents"]) == 1
                    assert len(payload["intake_batches"]) == 1
                    assert len(payload["intake_posting_reviews"]) == 1
                    assert zf.read(payload["intake_documents"][0]["archive_name"]) == original
                    data_io._restore(db, zf, payload)
                restored = db.scalar(select(IntakeDocument).where(IntakeDocument.tenant_id == 1))
                restored_company=db.scalar(select(models.CompanyInfo))
                assert restored_company.intake_employee_advance
                assert db.get(models.Employee,restored_company.intake_claimant_employee_id).name=='合成报账申请人'
                assert restored is not None
                assert Path(restored.stored_path).read_bytes() == original
                assert restored.extracted_fields["invoice_no"]["value"] == "12345678"
                assert restored.voucher_id is not None
                assert db.get(models.Voucher, restored.voucher_id).voucher_no == "记-202612-001"
                assert db.get(IntakeBatch, restored.batch_id).idempotency_key == "backup-batch"
                review = db.scalar(select(IntakePostingReview))
                assert review is not None
                assert review.voucher_id == restored.voucher_id
                assert review.fingerprint == ""
                assert review.reviewer_id is None
                assert review.reviewed_at is None
                # 旧版备份没有批次和智能制证复核记录，旧文件仍可恢复。
                legacy_payload = dict(payload)
                legacy_payload["version"] = 25
                legacy_payload['company'].pop('intake_claimant_employee_id',None)
                legacy_payload['company'].pop('intake_employee_advance',None)
                legacy_payload.pop("intake_batches", None)
                legacy_payload.pop("intake_posting_reviews", None)
                legacy_payload["intake_documents"] = [
                    {key: value for key, value in entry.items() if key != "batch_ref"}
                    for entry in payload["intake_documents"]
                ]
                with zipfile.ZipFile(io.BytesIO(snapshot)) as zf:
                    data_io._restore(db, zf, legacy_payload)
                legacy_document = db.scalar(select(IntakeDocument).where(IntakeDocument.tenant_id == 1))
                assert db.scalar(select(models.CompanyInfo)).intake_claimant_employee_id is None
                assert not db.scalar(select(models.CompanyInfo)).intake_employee_advance
                assert legacy_document is not None and legacy_document.batch_id is None
                set_current_tenant(2)
                assert db.scalar(select(IntakeDocument).where(IntakeDocument.tenant_id == 2)).id == other.id
        finally:
            set_current_tenant(None)
            settings.upload_dir = old_upload_dir
            settings.deploy_mode = old_mode


def test_v27_claim_and_approved_financial_rule_roundtrip_with_v26_compatibility():
    install_tenant_isolation()
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    old_upload_dir, old_mode = settings.upload_dir, settings.deploy_mode
    with tempfile.TemporaryDirectory() as root:
        settings.upload_dir = root
        settings.deploy_mode = "private"
        try:
            set_current_tenant(None)
            with Session(engine) as db:
                db.add(models.Tenant(id=1, name="甲", code="a"))
                db.add_all([
                    models.Account(tenant_id=1, code="6602", name="管理费用", category="profit", direction="debit"),
                    models.Account(tenant_id=1, code="2202", name="应付账款", category="liability", direction="credit"),
                ])
                claim = models.ExpenseClaim(tenant_id=1, claim_no="TEST-1", reason="测试", total_amount=10)
                db.add(claim)
                db.flush()
                content = b'<?xml version="1.0"?><Invoice><Fphm>12345678</Fphm></Invoice>'
                source = Path(root) / "claim.xml"
                source.write_bytes(content)
                batch = IntakeBatch(tenant_id=1, idempotency_key="claim-batch", status="finished",
                                    grouping_status="completed", grouping_attempts=1)
                db.add(batch)
                db.flush()
                document = IntakeDocument(tenant_id=1, sha256=sha256(content).hexdigest(),
                    original_name="claim.xml", stored_path=str(source), mime_type="application/xml",
                    size_bytes=len(content), status="assigned", document_type="invoice",
                    extracted_fields={}, warnings=[], expense_claim_id=claim.id, batch_id=batch.id)
                db.add(document)
                db.flush()
                db.add(AccountSuggestionFeedback(tenant_id=1, document_id=document.id,
                    model_name="test-model", signals=["服务器租赁"], role="buyer", event="unpaid",
                    suggested_account_code="6602", final_account_code="6602",
                    status="accepted", review_note="财务核对过用途"))
                db.add(IntakeBatchGroup(tenant_id=1, batch_id=batch.id,
                    member_key="test-member", document_ids=[document.id],
                    reasons=["测试关联"], warnings=[], status="needs_review", version=2))
                db.add(FinancialRule(tenant_id=1, name="租赁未付款", version=1,
                    status="approved", signal="服务器租赁", role="buyer", event="unpaid",
                    lines=[{"side": "debit", "account_code": "6602", "amount_basis": "manual"},
                           {"side": "credit", "account_code": "2202", "amount_basis": "manual"}],
                    rationale="已批准的测试规则", company_tax_id="TESTTAX12345678901",
                    approval_note="财务确认本账套测试场景使用此模板"))
                db.add(FinancialRulePreset(code="test_pack", name="测试规则包", signal="服务器租赁",
                    role="buyer", event="unpaid", lines=[
                        {"side": "debit", "account_code": "6602", "amount_basis": "manual"},
                        {"side": "credit", "account_code": "2202", "amount_basis": "manual"}],
                    rationale="测试", required_evidence="测试", source_note="测试",
                    standard="small", industries=[], pack_version="2026.12.1", auto_apply=True))
                db.add(FinancialRulePresetOverride(tenant_id=1, preset_code="test_pack", disabled=True))
                db.commit()
                snapshot = data_io.build_backup_zip(db)
                with zipfile.ZipFile(io.BytesIO(snapshot)) as zf:
                    payload = json.loads(zf.read("data.json"))
                    assert payload["version"] == 38
                    assert payload["intake_documents"][0]["claim_ref"] == claim.id
                    assert payload["intake_batch_groups"][0]["document_refs"] == [document.id]
                    assert payload["intake_batches"][0]["grouping_status"] == "completed"
                    assert len(payload["financial_rules"]) == 1
                    assert len(payload["account_suggestion_feedback"]) == 1
                    assert payload["financial_rule_preset_overrides"] == [
                        {"tenant_ref": 1, "preset_code": "test_pack", "disabled": True}]
                    data_io._restore(db, zf, payload)
                restored_doc = db.scalar(select(IntakeDocument))
                restored_rule = db.scalar(select(FinancialRule))
                assert restored_doc.expense_claim_id is not None
                assert db.get(models.ExpenseClaim, restored_doc.expense_claim_id).claim_no == "TEST-1"
                assert restored_rule.status == "approved" and restored_rule.version == 1
                assert restored_rule.lines[0]["account_code"] == "6602"
                assert restored_rule.company_tax_id == "TESTTAX12345678901"
                assert restored_rule.approval_note == "财务确认本账套测试场景使用此模板"
                assert db.scalar(select(FinancialRulePresetOverride)).disabled
                restored_group = db.scalar(select(IntakeBatchGroup))
                assert restored_group.document_ids == [restored_doc.id]
                assert restored_group.version == 2 and restored_group.reasons == ["测试关联"]
                restored_batch = db.scalar(select(IntakeBatch))
                assert restored_batch.grouping_status == "completed"
                assert restored_batch.grouping_attempts == 1
                feedback = db.scalar(select(AccountSuggestionFeedback))
                assert feedback.document_id == restored_doc.id and feedback.status == "accepted"
                previous = dict(payload)
                previous["version"] = 28
                previous.pop("financial_rule_preset_overrides")
                with zipfile.ZipFile(io.BytesIO(snapshot)) as zf:
                    data_io._restore(db, zf, previous)
                assert db.scalar(select(FinancialRulePresetOverride)) is None
                legacy = dict(payload)
                legacy["version"] = 26
                legacy.pop("financial_rules")
                legacy.pop("intake_batch_groups")
                legacy.pop("account_suggestion_feedback")
                legacy.pop("financial_rule_preset_overrides")
                legacy["intake_batches"] = [{key: value for key, value in entry.items()
                    if not key.startswith("grouping_")} for entry in payload["intake_batches"]]
                legacy["intake_documents"] = [{key: value for key, value in entry.items()
                    if key != "claim_ref"} for entry in payload["intake_documents"]]
                with zipfile.ZipFile(io.BytesIO(snapshot)) as zf:
                    data_io._restore(db, zf, legacy)
                assert db.scalar(select(FinancialRule)) is None
                assert db.scalar(select(AccountSuggestionFeedback)) is None
                assert db.scalar(select(FinancialRulePresetOverride)) is None
                assert db.scalar(select(IntakeBatchGroup)) is None
                assert db.scalar(select(IntakeBatch)).grouping_status == "queued"
                assert db.scalar(select(IntakeDocument)).expense_claim_id is None
        finally:
            set_current_tenant(None)
            settings.upload_dir = old_upload_dir
            settings.deploy_mode = old_mode
