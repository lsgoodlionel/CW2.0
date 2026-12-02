"""账套内版本化财务模板：批准后仅产生待人工核对的分录建议。"""
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Integer, JSON, String, UniqueConstraint, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import models, auth_svc
from .database import Base, get_db
from .intake_account_rules import Evidence, classify
from .intake_models import IntakeDocument
from .intake_feedback import feedback_bundle
from .tenant import TenantMixin, get_current_tenant, tenant_get
from .config import is_saas

router = APIRouter(prefix="/api/financial-rules", tags=["financial-rules"])
SIGNALS = {"银行账户管理费", "银行手续费", "银行利息", "服务器租赁", "车辆租赁", "通讯服务", "车辆燃油", "技术服务", "办公租赁", "软件服务", "办公用品"}
EVENTS = {"invoice_only", "payment_confirmed", "unpaid", "reimbursement", "service_fulfilled", "advance_fulfilled", "bank_interest_received"}
ROLES = {"buyer", "seller", "neutral"}


class FinancialRule(Base, TenantMixin):
    __tablename__ = "financial_rules"
    __table_args__ = (UniqueConstraint("tenant_id", "name", "version", name="uq_financial_rule_version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    signal: Mapped[str] = mapped_column(String(80), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    lines: Mapped[list] = mapped_column(JSON, nullable=False)
    rationale: Mapped[str] = mapped_column(String(500), nullable=False)
    company_tax_id: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    approval_note: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)


class FinancialRulePreset(Base):
    """系统级示例目录。预置内容不能直接参与账套匹配。"""
    __tablename__ = "financial_rule_presets"
    code: Mapped[str] = mapped_column(String(60), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    signal: Mapped[str] = mapped_column(String(80), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    lines: Mapped[list] = mapped_column(JSON, nullable=False)
    rationale: Mapped[str] = mapped_column(String(500), nullable=False)
    required_evidence: Mapped[str] = mapped_column(String(500), nullable=False)
    source_note: Mapped[str] = mapped_column(String(500), nullable=False)


class TemplateLine(BaseModel):
    side: Literal["debit", "credit"]
    account_code: str = Field(min_length=4, max_length=20)
    amount_basis: Literal["net", "tax", "gross", "manual"] = "manual"
    note: str = Field(default="", max_length=200)


class ApprovalIn(BaseModel):
    confirmed_accounting_policy: Literal[True]
    approval_note: str = Field(min_length=10, max_length=500)


class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    signal: str
    role: Literal["buyer", "seller", "neutral"]
    event: str
    lines: list[TemplateLine] = Field(min_length=2, max_length=8)
    rationale: str = Field(min_length=1, max_length=500)


def _tenant() -> int:
    tenant = get_current_tenant()
    if tenant is None and is_saas():
        raise HTTPException(400, "请先选择账套")
    return tenant or 1


def _admin(request: Request) -> None:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(401, "未登录")
    if not (user.is_super_admin or getattr(user, "_is_tenant_admin", False)):
        raise HTTPException(403, "仅账套管理员可管理财务规则")


def _out(rule: FinancialRule) -> dict:
    return {key: getattr(rule, key) for key in ("id", "name", "version", "status", "signal", "role", "event", "lines", "rationale", "company_tax_id", "approval_note", "created_at", "approved_at")}


def _validate(db: Session, payload: RuleIn) -> None:
    if payload.signal not in SIGNALS or payload.event not in EVENTS:
        raise HTTPException(422, "业务标签或事件不受支持")
    if payload.role == "seller" and payload.event not in {"service_fulfilled", "advance_fulfilled"}:
        raise HTTPException(422, "销售方仅可在已履约场景设模板")
    if payload.role == "neutral" and (payload.signal, payload.event) != ("银行利息", "bank_interest_received"):
        raise HTTPException(422, "中性角色仅可用于已核实的银行利息")
    if {line.side for line in payload.lines} != {"debit", "credit"}:
        raise HTTPException(422, "模板须同时有借方和贷方")
    codes = {line.account_code for line in payload.lines}
    accounts = db.scalars(select(models.Account).where(models.Account.tenant_id == _tenant(), models.Account.code.in_(codes), models.Account.is_active.is_(True))).all()
    if {account.code for account in accounts} != codes:
        raise HTTPException(422, "模板包含非本账套启用科目")


@router.get("", dependencies=[Depends(_admin)])
def list_rules(db: Session = Depends(get_db)):
    return [_out(row) for row in db.scalars(select(FinancialRule).where(FinancialRule.tenant_id == _tenant()).order_by(FinancialRule.name, FinancialRule.version.desc())).all()]


@router.get("/presets", dependencies=[Depends(_admin)])
def list_presets(db: Session = Depends(get_db)):
    """仅供管理员挑选、编辑后另存为本账套草稿；不表示财务批准。"""
    return [{key: getattr(row, key) for key in (
        "code", "name", "signal", "role", "event", "lines", "rationale",
        "required_evidence", "source_note")}
        for row in db.scalars(select(FinancialRulePreset).order_by(FinancialRulePreset.code)).all()]


@router.get("/model-feedback/export", dependencies=[Depends(_admin)])
def export_model_feedback(db: Session = Depends(get_db)):
    """管理员下载汇总反馈，供开发者改进内置规则；不含原件、原文和个人信息。"""
    return feedback_bundle(db, _tenant())


@router.post("", status_code=201, dependencies=[Depends(_admin)])
def create_rule(payload: RuleIn, db: Session = Depends(get_db)):
    _validate(db, payload)
    previous = db.scalar(select(FinancialRule).where(FinancialRule.tenant_id == _tenant(), FinancialRule.name == payload.name).order_by(FinancialRule.version.desc()).limit(1))
    if previous and previous.status == "draft":
        raise HTTPException(409, "已有待审核版本，请先处理该版本")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == _tenant()).order_by(models.CompanyInfo.id).limit(1))
    if not company or not company.tax_number.strip():
        raise HTTPException(422, "请先在企业信息中配置本账套税号")
    row = FinancialRule(tenant_id=_tenant(), company_tax_id=company.tax_number.strip().upper(), name=payload.name, version=(previous.version + 1 if previous else 1), status="draft", signal=payload.signal, role=payload.role, event=payload.event, lines=[line.model_dump() for line in payload.lines], rationale=payload.rationale)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _out(row)


@router.post("/{rule_id}/approve", dependencies=[Depends(_admin)])
def approve_rule(rule_id: int, payload: ApprovalIn, db: Session = Depends(get_db)):
    rule = tenant_get(db, FinancialRule, rule_id)
    if not rule or rule.tenant_id != _tenant():
        raise HTTPException(404, "财务规则不存在")
    if rule.status != "draft":
        raise HTTPException(409, "仅待审核版本可批准")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == _tenant()).order_by(models.CompanyInfo.id).limit(1))
    if not company or company.tax_number.strip().upper() != rule.company_tax_id:
        raise HTTPException(409, "企业税号已变更，请重新建立本账套规则版本")
    conflicting = db.scalar(select(FinancialRule).where(
        FinancialRule.tenant_id == _tenant(), FinancialRule.status == "approved",
        FinancialRule.name != rule.name, FinancialRule.signal == rule.signal,
        FinancialRule.role == rule.role, FinancialRule.event == rule.event).limit(1))
    if conflicting:
        raise HTTPException(409, "同一业务条件已有其他已批准规则，请先停用冲突规则")
    codes = {line["account_code"] for line in rule.lines}
    active = db.scalars(select(models.Account).where(models.Account.tenant_id == _tenant(), models.Account.code.in_(codes), models.Account.is_active.is_(True))).all()
    if {account.code for account in active} != codes:
        raise HTTPException(409, "模板科目已停用，请建立新版本")
    for older in db.scalars(select(FinancialRule).where(FinancialRule.tenant_id == _tenant(), FinancialRule.name == rule.name, FinancialRule.status == "approved")).all():
        older.status = "retired"
    rule.status = "approved"
    rule.approval_note = payload.approval_note.strip()
    rule.approved_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    return _out(rule)


@router.post("/{rule_id}/retire", dependencies=[Depends(_admin)])
def retire_rule(rule_id: int, db: Session = Depends(get_db)):
    """批准后发现口径错误时可立即撤下，保留历史版本供审计。"""
    rule = tenant_get(db, FinancialRule, rule_id)
    if not rule or rule.tenant_id != _tenant():
        raise HTTPException(404, "财务规则不存在")
    if rule.status != "approved":
        raise HTTPException(409, "仅已批准规则可停用")
    rule.status = "retired"
    db.commit()
    return _out(rule)


def match_approved(db: Session, evidence: Evidence) -> FinancialRule | None:
    if evidence.blocked or evidence.role not in ROLES or evidence.event not in EVENTS:
        return None
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == _tenant()).order_by(models.CompanyInfo.id).limit(1))
    if not company or not company.tax_number.strip():
        return None
    rows = db.scalars(select(FinancialRule).where(FinancialRule.tenant_id == _tenant(), FinancialRule.company_tax_id == company.tax_number.strip().upper(), FinancialRule.status == "approved", FinancialRule.role == evidence.role, FinancialRule.event == evidence.event, FinancialRule.signal.in_(evidence.signals)).order_by(FinancialRule.id.desc())).all()
    return rows[0] if len(rows) == 1 else None  # 多条同时命中交回人工，不自选政策。


@router.post("/{rule_id}/preview", dependencies=[Depends(_admin)])
def preview_rule(rule_id: int, db: Session = Depends(get_db)):
    rule = tenant_get(db, FinancialRule, rule_id)
    if not rule or rule.tenant_id != _tenant():
        raise HTTPException(404, "财务规则不存在")
    return {"rule_id": rule.id, "version": rule.version, "status": rule.status,
            "lines": [{**line, "amount": None, "requires_manual_review": True} for line in rule.lines],
            "warnings": ["模板仅用于人工审核，金额、税务和结算证据须逐行核对；不会自动制证或过账"]}


class DocumentPreviewIn(BaseModel):
    document_id: int = Field(gt=0)
    business_context: Literal["未说明", "已经付款", "尚未付款", "费用报销", "服务已经完成", "预收服务已经完成", "仅开票尚未履约", "银行手续费", "银行利息", "银行利息已入账", "退款或红冲"] = "未说明"


@router.post("/document-preview")
def document_preview(payload: DocumentPreviewIn, request: Request, db: Session = Depends(get_db)):
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(401, "未登录")
    if not (user.is_super_admin or getattr(user, "_is_tenant_admin", False)
            or auth_svc.user_has(user, "voucher", "view")):
        raise HTTPException(403, "无权查看凭证模板")
    document = tenant_get(db, IntakeDocument, payload.document_id)
    if not document or document.tenant_id != _tenant():
        raise HTTPException(404, "收集资料不存在")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == _tenant()).order_by(models.CompanyInfo.id).limit(1))
    evidence = classify(document, company.name if company else "", company.tax_number if company else "", payload.business_context)
    rule = match_approved(db, evidence)
    if rule is None:
        return {"matched": False, "warnings": list(evidence.warnings) + ["当前账套没有唯一匹配的已批准模板，请人工填写分录"]}
    codes = {line["account_code"] for line in rule.lines}
    accounts = db.scalars(select(models.Account).where(models.Account.tenant_id == _tenant(), models.Account.code.in_(codes), models.Account.is_active.is_(True))).all()
    account_by_code = {account.code: account for account in accounts}
    if len(account_by_code) != len(codes):
        return {"matched": False, "warnings": ["模板中的科目已停用，请管理员更新规则版本"]}
    return {"matched": True, "rule_id": rule.id, "name": rule.name, "version": rule.version,
            "rationale": rule.rationale,
            "lines": [{**line, "account_id": account_by_code[line["account_code"]].id,
                       "account_name": account_by_code[line["account_code"]].name,
                       "amount": None, "requires_manual_review": True} for line in rule.lines],
            "warnings": list(evidence.warnings) + ["各行金额、税务和结算证据须人工核对，预览不会创建或过账凭证"]}
