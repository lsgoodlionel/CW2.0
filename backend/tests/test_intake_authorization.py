"""委托报销只可使用人工核验的授权，使用完全合成的单据。"""
from types import SimpleNamespace
from pathlib import Path
from datetime import date

from fastapi import HTTPException
import pytest
from sqlalchemy import select

from app import models
from app.intake_authorization import TYPE, MARKER, form_issue, verified
from app.intake_authorization_router import authorization_status, decide_authorization, AuthorizationDecision
from app.intake_guard import review_voucher
from app.intake_router import UploadSelection, complete_upload
from app.intake_service import extract_text_fields, _document_type
from app.intake_settlement import settlement_proposal, settlement_issue
from tests.test_intake_reconcile import ledger  # noqa: F401
from tests.test_intake_settlement import setup, bill, bank


LETTER = """报销款代领委托书
付款单位：本企业
委托人：申请人乙
受托人：经办人甲
报销单号：BX300001
授权金额：人民币300.00元
代理权限：仅限代领本笔报销款
授权期限：2026年10月1日至2026年10月31日
代理人收款账号：0000000000000001
委托人签字或盖章：示例"""
ADMIN = SimpleNamespace(id=2, is_super_admin=False, _is_tenant_admin=True)


@pytest.fixture()
def evidence(ledger):
    db, doc, _ = ledger
    setup(db)
    claim = doc("expense_claim", attachment_type="费用报销单", claim_no="BX300001", description="车辆油费",
                claimant_name="申请人乙", claim_approved="已通过", total_amount="300.00",
                service_period="2026-10", claim_items="120|180")
    bills = [bill(doc, str(i), "车用汽油", value, net_amount=value, tax_amount="0")
             for i, value in enumerate(("120", "180"), 10000001)]
    pay = bank(doc, "报销车辆油费", payee_account="0000000000000001")
    fields = extract_text_fields(LETTER, "pdf")
    assert _document_type(fields, []) == TYPE and MARKER not in fields
    letter = doc(TYPE)
    letter.extracted_fields = fields
    db.flush()
    return db, [*bills, claim, pay, letter]


def decide(db, letter, decision="verify", checked=True, token=None):
    token = token or authorization_status(letter.id, db, ADMIN)["review_token"]
    return decide_authorization(letter.id, AuthorizationDecision(
        review_token=token, signed_original_checked=checked, decision=decision), db, ADMIN)


def test_authority_must_be_verified_and_can_be_revoked_before_posting(evidence):
    db, docs = evidence
    letter = docs[-1]
    select_letter = UploadSelection(document_ids=[letter.id], include_related=True)
    assert complete_upload(select_letter, db, ADMIN)["status"] == "review"
    assert not settlement_proposal(db, docs)
    assert "核对授权原件" in settlement_issue(docs)
    with pytest.raises(HTTPException) as exc:
        decide(db, letter, checked=False)
    assert exc.value.status_code == 422
    assert decide(db, letter)["verified"]
    status = authorization_status(letter.id, db, ADMIN)
    assert status["review_state"] == "verified" and status["reviewed_at"] and "人工核验" in status["review_source"]
    result = complete_upload(select_letter, db, ADMIN)
    assert result["status"] == "draft", result
    voucher = db.get(models.Voucher, result["voucher_id"])
    assert len(voucher.attachments) == 5 and "代领授权" in voucher.note
    assert voucher.voucher_date == date(2026, 10, 31)
    assert review_voucher(db, voucher.id, ADMIN.id).fingerprint
    assert not decide(db, letter, decision="revoke")["verified"]
    assert authorization_status(letter.id, db, ADMIN)["review_state"] == "revoked"
    with pytest.raises(HTTPException) as exc:
        review_voucher(db, voucher.id, ADMIN.id)
    assert exc.value.status_code == 409


@pytest.mark.parametrize("index,key,value", [
    (-2, "payee_account", "0000000000000002"), (-2, "payee_account", "****0001"),
    (-2, "payee_name", "同名代办"), (-2, "transaction_on", "2026-11-01"),
    (-3, "claimant_name", "他人"), (-3, "claim_no", "BX300002"),
    (-1, "total_amount", "100.00"), (-1, "valid_until", "2026-10-10"),
    (-1, "authority", "代交资料"), (-1, "authorization_company", "另一企业"),
])
def test_exact_authority_and_closure(evidence, index, key, value):
    db, docs = evidence
    decide(db, docs[-1])
    assert settlement_proposal(db, docs)
    docs[index].extracted_fields = {**docs[index].extracted_fields, key: {"value": value}}
    assert not settlement_proposal(db, docs)


def test_wrong_company_missing_actor_hash_and_stale_review(evidence):
    db, docs = evidence
    letter = docs[-1]
    company = db.scalar(select(models.CompanyInfo))
    with pytest.raises(HTTPException) as exc:
        authorization_status(letter.id, db, None)
    assert exc.value.status_code == 403
    state = authorization_status(letter.id, db, ADMIN)
    assert not state["verified"] and not state["issue"]
    decide(db, letter, token=state["review_token"])
    with pytest.raises(HTTPException) as exc:
        decide(db, letter, token=state["review_token"])
    assert exc.value.status_code == 409
    company.name = "另一企业"
    assert not verified(letter, company) and form_issue(letter, company)
    company.name = "本企业"
    Path(letter.stored_path).write_bytes(b"changed")
    with pytest.raises(HTTPException) as exc:
        decide(db, letter)
    assert exc.value.status_code == 409


def test_explicit_invalid_authorization_cannot_be_verified(evidence):
    db, docs = evidence
    letter = docs[-1]
    letter.extracted_fields = extract_text_fields(LETTER + "\n本授权已经撤销", "pdf")
    with pytest.raises(HTTPException) as exc:
        decide(db, letter)
    assert exc.value.status_code == 409

def test_restored_letter_requires_fresh_confirmation(evidence, monkeypatch, tmp_path):
    import io
    import json
    import zipfile
    from app.config import settings
    from app.intake_models import IntakeDocument
    from app.routers import data_io
    from app.intake_router import _out
    from app.tenant import install_tenant_isolation
    install_tenant_isolation()
    db, docs = evidence
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(settings, "deploy_mode", "saas")
    db.add(models.Tenant(id=1, name="演示", code="demo"))
    db.flush()
    letter = docs[-1]
    decide(db, letter)
    visible = _out(letter)["extracted_fields"]
    assert MARKER not in visible and visible["agent_account"]["value"] == "****0001"
    with zipfile.ZipFile(io.BytesIO(data_io.build_backup_zip(db))) as archive:
        payload = json.loads(archive.read("data.json"))
        assert any(MARKER in d["extracted_fields"] for d in payload["intake_documents"])
        data_io._restore(db, archive, payload)
    restored = db.scalar(select(IntakeDocument).where(IntakeDocument.document_type == TYPE))
    assert restored and MARKER not in restored.extracted_fields
    assert restored.extracted_fields["principal_name"]["value"] == "申请人乙"
