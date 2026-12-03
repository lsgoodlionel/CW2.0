"""仅为银行收费、活期结息两种单边回单构造草稿依据。"""
from dataclasses import dataclass
import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .intake_account_rules import classify
from .intake_grouping import amount, business_date, field, is_red
from .intake_models import IntakeDocument
from .tenant import get_current_tenant


@dataclass(frozen=True)
class BankContext:
    context: str
    signal: str
    bank_side: str
    summary: str


def _compact(text):
    return "".join(unicodedata.normalize("NFKC", str(text or "")).split()).upper()


def _serials(raw):
    candidates = [raw]
    if isinstance(raw, dict):
        candidates.extend(raw.get("conflicts") or [])
    return {_compact(v.get("value") if isinstance(v, dict) else v) for v in candidates} - {""}


def _duplicate(db, doc, serial, receipt):
    # 跨批次、包含已归属和有冲突的历史资料。只读两个标识，避免加载附件和业务正文。
    fields = IntakeDocument.extracted_fields
    query = select(fields["transaction_no"], fields["receipt_no"]).where(
        IntakeDocument.tenant_id == doc.tenant_id, IntakeDocument.id != doc.id)
    for txn, ref in db.execute(query):
        if serial in _serials(txn) or receipt in _serials(ref):
            return True
    return False


def _in_scope(doc, company):
    tenant = get_current_tenant()
    return (tenant is not None and company is not None and company.tenant_id == tenant
            and doc.tenant_id == tenant and doc.document_type == "payment")


def _account_number(doc):
    key = "payee_account" if field(doc, "bank_kind") == "活期结息" else "payer_account"
    return _compact(field(doc, key) or field(doc, "bank_account"))


def bank_context(db: Session, doc: IntakeDocument, company: models.CompanyInfo | None) -> BankContext | None:
    if (not _in_scope(doc, company) or doc.voucher_id or doc.expense_claim_id
            or doc.status not in (None, "needs_review") or doc.warnings or is_red(doc)):
        return None
    fields = doc.extracted_fields or {}
    if any(isinstance(item, dict) and item.get("conflicts") for item in fields.values()):
        return None
    if field(doc, "attachment_type") not in ("", "银行回单"):
        return None
    kind, service = field(doc, "bank_kind"), field(doc, "bank_service")
    if kind == "企业银行收费" and service in {"企业银行服务费", "转账手续费"}:
        result = BankContext("银行回单业务已核实", "银行手续费", "credit", "支付" + service)
        own, other = "payer", "payee"
    elif kind == service == "活期结息":
        result = BankContext("银行利息已入账", "银行利息", "debit", "收到银行活期存款利息")
        own, other = "payee", "payer"
    else:
        return None
    ours = _compact(company.name)
    if not ours or _compact(field(doc, own + "_name")) != ours or field(doc, other + "_name"):
        return None
    tax_id = _compact(field(doc, own + "_tax_id"))
    if tax_id and tax_id != _compact(company.tax_number):
        return None
    number = _account_number(doc)
    if number and any(_compact(v) and number != _compact(v)
                      for v in (company.bank_account, field(doc, "bank_account"))):
        return None
    status = _compact(field(doc, "transaction_status"))
    if status and status not in {"成功", "交易成功", "已完成", "已入账", "已扣款", "已到账", "SUCCESS"}:
        return None
    raw = " ".join(_compact(field(doc, key)) for key in fields)
    if re.search(r"失败|未成功|未完成|未到账|未入账|未扣款|已撤销|冲正|红冲|退回|待处理|处理中|仅供查询|已作废|回退|退汇|撤回|拒绝|FAILED|PENDING", raw):
        return None
    if field(doc, "currency") not in ("", "CNY", "RMB", "人民币", "人民币元"):
        return None
    if not field(doc, "transaction_on") or not business_date(doc):
        return None
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", field(doc, "transaction_amount")) or amount(doc) <= 0:
        return None
    evidence = classify(doc, company.name, company.tax_number or "", result.context)
    if evidence.blocked or set(evidence.signals) - {result.signal}:
        return None
    serial = _compact(field(doc, "transaction_no"))
    receipt = _compact(field(doc, "receipt_no"))
    if not serial or not receipt or serial == receipt:
        return None
    for code in (serial, receipt):
        if (not re.fullmatch(r"[A-Z0-9_/-]{4,100}", code) or not re.search("[1-9]", code)):
            return None
    if _duplicate(db, doc, serial, receipt):
        return None
    return result


def bank_detail(db: Session, doc: IntakeDocument, company: models.CompanyInfo | None,
                account: models.Account) -> str:
    """仅在票面明确标注本方账户类型、账套有唯一同名启用明细时推荐。"""
    if (not _in_scope(doc, company) or not account or account.tenant_id != doc.tenant_id
            or not account.is_active or account.name != "银行存款" or account.category != "asset"):
        return ""
    kind = field(doc, "bank_account_type")
    if kind not in {"基本户", "一般户", "专用户"}:
        return ""
    evidence = doc.extracted_fields["bank_account_type"]
    if isinstance(evidence, dict) and evidence.get("conflicts"):
        return ""
    rows = db.scalars(select(models.SubAccount).where(
        models.SubAccount.tenant_id == doc.tenant_id, models.SubAccount.account_id == account.id,
        models.SubAccount.name == kind, models.SubAccount.is_active.is_(True))).all()
    return rows[0].name if len(rows) == 1 else ""
