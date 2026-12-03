"""仅为银行收费、活期结息两种单边回单构造草稿依据。"""
from dataclasses import dataclass
import re
import unicodedata

from sqlalchemy import distinct, func, or_, select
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
        IntakeDocument.tenant_id == doc.tenant_id, IntakeDocument.id != doc.id,
        # 发票备注可能引用本笔流水，不是另一张回单。单张自动保存另查跨单据归属。
        IntakeDocument.document_type != "invoice")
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


def _our_bank(doc, company):
    own = _compact(company.name)
    sides = [side for side in ("payer", "payee") if own and _compact(field(doc, side + "_name")) == own]
    if len(sides) != 1:
        return "", ""
    side = sides[0]
    if field(doc, side + "_tax_id") and _compact(field(doc, side + "_tax_id")) != _compact(company.tax_number):
        return "", ""
    return _compact(field(doc, side + "_account")), _compact(field(doc, side + "_bank"))


def _bank_names(branch, options):
    # 短支行名没有银行主体，不能通过地名或对方开户行推断本方明细。
    return [row for row in options if len(_compact(row.name)) >= 4
            and _compact(row.name).endswith("银行") and branch.startswith(_compact(row.name))]


def _related_names(db, doc, company, number, options):
    fields = IntakeDocument.extracted_fields
    others = db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == doc.tenant_id, IntakeDocument.id != doc.id,
        IntakeDocument.document_type == "payment",
        or_(fields["payer_account"]["value"].as_string() == number,
            fields["payee_account"]["value"].as_string() == number)))
    matches, txns, receipts = set(), set(), set()
    for other in others:
        if (other.warnings or field(other, "attachment_type") != "银行回单" or is_red(other)
                or _compact(field(other, "transaction_status")) not in
                {"", "成功", "交易成功", "已完成", "已入账", "已扣款", "已到账", "SUCCESS"}
                or any(isinstance(v, dict) and v.get("conflicts") for v in other.extracted_fields.values())):
            continue
        own_number, branch = _our_bank(other, company)
        if number != own_number or "银行" not in branch:
            continue
        txn, receipt = _compact(field(other, "transaction_no")), _compact(field(other, "receipt_no"))
        if (not txn or not receipt or txn == receipt or txn == _compact(field(doc, "transaction_no"))
                or receipt == _compact(field(doc, "receipt_no"))):
            continue
        names = _bank_names(branch, options)
        if len(names) != 1 or not names[0].is_active:
            return ""
        matches.add(names[0].name)
        txns.add(txn)
        receipts.add(receipt)
    if len(matches) == 1 and min(len(txns), len(receipts)) >= 2:
        return next(iter(matches))
    return ""


def bank_detail(db: Session, doc: IntakeDocument, company: models.CompanyInfo | None,
                account: models.Account) -> str:
    """先查票面本方户别与银行全名，缺全名时仅复用同账号的独立回单共识。"""
    if (not _in_scope(doc, company) or not account or account.tenant_id != doc.tenant_id
            or not account.is_active or account.name != "银行存款" or account.category != "asset"
            or doc.warnings or any(isinstance(v, dict) and v.get("conflicts")
                                   for v in (doc.extracted_fields or {}).values())):
        return ""
    rows = db.scalars(select(models.SubAccount).where(
        models.SubAccount.tenant_id == doc.tenant_id, models.SubAccount.account_id == account.id)).all()
    kind = field(doc, "bank_account_type")
    number, branch = _our_bank(doc, company)
    if not _compact(company.name) or sum(
            _compact(field(doc, key)) == _compact(company.name) for key in ("payer_name", "payee_name")) != 1:
        return ""
    if kind and field(doc, "payer_name") and field(doc, "payee_name"):
        # 未标注收付侧的户别只在单边凭证使用。
        kind = ""
    if kind in {"基本户", "一般户", "专用户"}:
        options = [row for row in rows if row.name == kind]
        return options[0].name if len(options) == 1 and options[0].is_active else ""
    configured = _compact(company.bank_name) if number and number == _compact(company.bank_account) else ""
    if ("银行" in branch and "银行" in configured
            and branch.split("银行", 1)[0] != configured.split("银行", 1)[0]):
        return ""
    if "银行" not in branch and "银行" in configured:
        branch = configured
    if "银行" in branch:
        options = _bank_names(branch, rows)
        return options[0].name if len(options) == 1 and options[0].is_active else ""
    if (not re.fullmatch(r"[0-9]{8,32}", number)
            or not field(doc, "transaction_no") or not field(doc, "receipt_no")):
        return ""
    return _related_names(db, doc, company, number, rows)


def posted_fee_detail(db: Session, doc: IntakeDocument, account: models.Account) -> str:
    """在两种同义明细之间选择历史唯一口径，审批中、未来或冲突记录不能作为依据。"""
    tenant, day = get_current_tenant(), business_date(doc)
    if not tenant or not day or doc.tenant_id != tenant or account.tenant_id != tenant or not account.is_active:
        return ""
    line, voucher, sub = models.VoucherEntry, models.Voucher, models.SubAccount
    choices = db.execute(select(line.sub_account, func.count(distinct(voucher.id)))
        .join(voucher, line.voucher_id == voucher.id)
        .where(line.tenant_id == tenant, voucher.tenant_id == tenant,
               voucher.status == "posted", voucher.voucher_date < day,
               line.account_id == account.id, line.debit > 0, line.credit == 0,
               line.sub_account.in_(("手续费", "银行手续费")))
        .group_by(line.sub_account)).all()
    if len(choices) != 1 or choices[0][1] < 3:
        return ""
    rows = db.scalars(select(sub).where(sub.tenant_id == tenant, sub.account_id == account.id,
                                         sub.name == choices[0][0])).all()
    return rows[0].name if len(rows) == 1 and rows[0].is_active else ""
