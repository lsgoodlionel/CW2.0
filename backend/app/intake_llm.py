"""可选模型科目建议。模型只返回候选；账务数据始终由 CW 校验和人工确认。"""

import json
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .config import is_saas
from .intake_account_rules import classify, rule_candidate, safe_model_signals, model_eligible
from .financial_rules import PresetChart, match_approved, match_system_preset, system_pack_disabled
from .intake_models import IntakeDocument
from .intake_feedback import AccountSuggestionFeedback, record_model_suggestion
from .llm_settings import LlmSettings, _NoRedirect, _fernet, _public_gateway
from .tenant import get_current_tenant


@dataclass(frozen=True)
class AccountSuggestion:
    account_id: int
    account_code: str
    account_name: str
    reason: str
    confidence: float | None
    source: str = "model"
    business_event: str = "invoice_only"
    party_role: str = "unknown"
    warnings: tuple[str, ...] = ()
    feedback_id: int | None = None
    feedback_status: str | None = None


def _ask_model(base_url: str, model: str, api_key: str, description: str,
               context: str, allowed_accounts: list[dict]) -> dict | None:
    payload = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": (
                "你是会计科目候选助手。输入仅包含脱敏业务标签，不含原始凭证。"
                "仅选择主业务科目，不能推断收付款、借贷方向、税额或自动入账。"
                "仅根据给定科目编码、类别和方向选择一个 account_id。"
                "只返回 JSON 对象，包含 account_id、reason、confidence。"
                "不得生成分录、金额、税额或凭证。角色或业务事实不足时返回 account_id=null。")},
            {"role": "user", "content": json.dumps({
                "business_signals": description[:200],
                "verified_context": context[:100],
                "allowed_accounts": allowed_accounts,
            }, ensure_ascii=False)},
        ],
    }
    request = Request(
        base_url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Authorization": "Bearer " + api_key,
                 "Content-Type": "application/json"},
        method="POST",
    )
    with build_opener(_NoRedirect()).open(request, timeout=8) as response:
        raw = response.read(16_385)
    if len(raw) > 16_384:
        return None
    response_data = json.loads(raw)
    content = response_data["choices"][0]["message"]["content"]
    return json.loads(content) if isinstance(content, str) else None


def _allowed_model_accounts(accounts: list[models.Account], role: str,
                            event: str) -> list[models.Account]:
    """模型只选业务科目；资金、往来和税务科目须由财务依据单据确认。"""
    if role == "unknown":
        return []
    if role == "seller":
        if event != "service_fulfilled":
            return []
        selected = [account for account in accounts
                    if account.category == "profit" and account.direction == "credit"
                    and account.code.startswith("6")]
    else:
        selected = [account for account in accounts
                    if account.category in ("profit", "cost") and account.direction == "debit"
                    and account.code not in {"6403"}]
    return selected[:24]


def _reviewed_candidate(db: Session, tenant_id: int, document_id: int,
                        evidence, accounts: list[models.Account]) -> AccountSuggestion | None:
    """相同证据的已审核判断可复用；跨原件至少三份一致且没有反例。"""
    rows = db.scalars(select(AccountSuggestionFeedback).where(
        AccountSuggestionFeedback.tenant_id == tenant_id,
        AccountSuggestionFeedback.role == evidence.role,
        AccountSuggestionFeedback.event == evidence.event,
        AccountSuggestionFeedback.status != "pending")).all()
    rows = [row for row in rows if row.signals == list(evidence.signals)]
    if not rows:
        return None
    same = [row for row in rows if row.document_id == document_id
            and row.status in {"accepted", "corrected"}]
    pool = same or rows
    if not same and (len({row.document_id for row in pool}) < 3
                     or any(row.status == "rejected" for row in pool)):
        return None
    codes = {row.final_account_code for row in pool if row.status in {"accepted", "corrected"}}
    if len(codes) != 1:
        return None
    account = next((item for item in accounts if item.code in codes), None)
    if account is None:
        return None
    reason = ("本原件已审核的模型判断" if same else
              "同账套至少三份不同原件在相同业务标签和场景下审核结果一致")
    return AccountSuggestion(account.id, account.code, account.name,
                             reason, None, "reviewed_feedback", evidence.event,
                             evidence.role, evidence.warnings +
                             ("审核反馈仅是科目候选，不是已批准分录规则",))


def suggest_account(db: Session, document_id: int,
                    business_context: str = "") -> AccountSuggestion | None:
    """规则优先，模型仅对脱敏业务标签兜底；结果不得用于自动制证。"""
    tenant_id = get_current_tenant()
    if tenant_id is None and is_saas():
        raise HTTPException(status_code=400, detail="请先选择账套")
    tenant_id = tenant_id or 1
    document = db.scalar(select(IntakeDocument).where(
        IntakeDocument.id == document_id,
        IntakeDocument.tenant_id == tenant_id,
    ))
    if document is None:
        raise HTTPException(status_code=404, detail="收集资料不存在")
    company = db.scalar(select(models.CompanyInfo).where(
        models.CompanyInfo.tenant_id == tenant_id).order_by(models.CompanyInfo.id).limit(1))
    evidence = classify(document, company.name if company else "",
                        company.tax_number if company else "", business_context)
    if evidence.blocked or not evidence.signals:
        return None
    accounts = db.scalars(select(models.Account).where(
        models.Account.tenant_id == tenant_id,
        models.Account.is_active.is_(True)).order_by(models.Account.code)).all()
    if not accounts:
        return None
    approved = match_approved(db, evidence)
    if approved is not None:
        business = [line for line in approved.lines if line["account_code"].startswith("6")]
        if len(business) == 1:
            account = next((item for item in accounts if item.code == business[0]["account_code"]), None)
            if account is not None:
                return AccountSuggestion(account.id, account.code, account.name,
                                         f"已批准模板 {approved.name} v{approved.version}；各行金额与结算仍须人工核对", None,
                                         "approved_rule", evidence.event, evidence.role,
                                         evidence.warnings + ("模板分录需人工逐行审核，不会自动入账",))
    preset = match_system_preset(db, evidence, company)
    if preset is not None:
        business = ([line for line in preset.lines if line["template_code"] != "1002"]
                    if evidence.role == "neutral" else
                    [line for line in preset.lines if line["template_code"].startswith("6")])
        if len(business) == 1:
            account = next((item for item in accounts if item.code == business[0]["account_code"]), None)
            if account is not None:
                return AccountSuggestion(account.id, account.code, account.name,
                                         f"系统规则包 {preset.name}（{preset.pack_version}）；请核对用途、金额和结算", None,
                                         "system_pack", evidence.event, evidence.role,
                                         evidence.warnings + ("可在财务规则页停用或建立账套覆盖版本",))
    if system_pack_disabled(db, evidence):
        return None
    candidate = rule_candidate(evidence)
    if candidate is not None:
        account, issue = PresetChart(db).parent(candidate.account_code)
        if issue:
            return None
        if account is not None:
            return AccountSuggestion(account.id, account.code, account.name,
                                     candidate.reason, None, "rule", evidence.event,
                                     evidence.role, evidence.warnings + (
                                         "内置规则仅供本账套财务核对，不代表当前账套已批准的会计政策",))
    if not model_eligible(evidence):
        return None
    reviewed = _reviewed_candidate(db, tenant_id, document_id, evidence, accounts)
    if reviewed is not None:
        return reviewed
    configuration = db.scalar(select(LlmSettings).where(
        LlmSettings.tenant_id == tenant_id).order_by(LlmSettings.id).limit(1))
    if (not configuration or not configuration.enabled or not configuration.encrypted_api_key
            or not configuration.model.strip()):
        return None
    model_accounts = _allowed_model_accounts(accounts, evidence.role, evidence.event)
    if not model_accounts:
        return None
    allowed = [{"account_id": account.id, "code": account.code,
                "category": account.category, "direction": account.direction}
               for account in model_accounts]
    context = f"role={evidence.role};event={evidence.event}"
    try:
        if not _public_gateway(configuration.base_url):
            return None
        api_key = _fernet().decrypt(configuration.encrypted_api_key.encode()).decode()
        output = _ask_model(configuration.base_url, configuration.model, api_key,
                            safe_model_signals(evidence), context, allowed)
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError, IndexError,
            TypeError, InvalidToken, HTTPException, OSError):
        return None
    if not isinstance(output, dict):
        return None
    account_id = output.get("account_id")
    if isinstance(account_id, bool) or not isinstance(account_id, int):
        return None
    account = next((item for item in model_accounts if item.id == account_id), None)
    if account is None:
        return None
    reason = output.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return None
    confidence = output.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (float, int)):
        confidence = None
    elif not 0 <= confidence <= 1:
        confidence = None
    feedback = record_model_suggestion(db, tenant_id, document_id,
                                       configuration.model.strip(), evidence.signals,
                                       evidence.role, evidence.event, account.code)
    return AccountSuggestion(account.id, account.code, account.name,
                             reason.strip()[:500], confidence, "model", evidence.event,
                             evidence.role,
                             evidence.warnings + ("模型给出的置信度未经本账套样本校准，仅供人工核对",),
                             feedback.id, feedback.status)
