"""整单多票报销只建议补附件，仍由有权人员确认，不生成第二张费用凭证。"""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
import hashlib
from pathlib import Path
import re

from sqlalchemy import select

from . import models
from .intake_grouping import amount, business_date, field, invoice_identity, is_red
from .intake_models import IntakeDocument
from .tenant import get_current_tenant


def claim_groups(db, pool, can_claim):
    """仅按每张原件明示的同一单号归组。缺权限或有异常时仍保留整组供核对。"""
    grouped = defaultdict(list)
    tenant = get_current_tenant() or 1
    for doc in pool:
        number = field(doc, "claim_no")
        if doc.tenant_id == tenant and doc.document_type == "invoice" and number:
            grouped[number].append(doc)
    return [sorted(group, key=lambda doc: doc.id) for group in grouped.values() if len(group) > 1]


def _attachment_issue(db, tenant, docs):
    hashes = {doc.sha256 for doc in docs}
    sizes = {doc.size_bytes for doc in docs}
    paths = db.scalars(select(models.Attachment.stored_path).where(
        models.Attachment.tenant_id == tenant, models.Attachment.size_bytes.in_(sizes)))
    for path in paths:
        try:
            with Path(path).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() in hashes:
                    return "相同原件已归属历史业务，请先核对原附件"
        except OSError:
            return "同大小的历史附件不可读，请先核对重复归属"
    return None


def claim_row(db, docs, can_claim):
    tenant = get_current_tenant() or 1
    keys = [doc.id for doc in docs]
    row = dict(invoice_id=None, document_ids=keys, action=None, claim_id=None,
               open_prefill=False, context="费用报销", evidence=[], issues=[])

    def stop(message):
        row["issues"].append(message)
        return row

    if not can_claim:
        return stop("请由有报销查看权限的经办人核对该组发票")
    if not 2 <= len(keys) <= 100 or len(set(keys)) != len(keys):
        return stop("整单发票数量异常，请核对是否存在重复或超出 100 份上限")
    number = field(docs[0], "claim_no")
    if not number or len(number) > 40 or any(
            d.tenant_id != tenant or d.document_type != "invoice" or field(d, "claim_no") != number
            for d in docs):
        return stop("报销单号或所属账套不一致，请核对整组归属")
    claims = db.scalars(select(models.ExpenseClaim).where(
        models.ExpenseClaim.tenant_id == tenant, models.ExpenseClaim.claim_no == number)).all()
    if len(claims) != 1:
        return stop("未找到唯一同号报销单，请核对编号及报销申请")
    claim = claims[0]
    stages = {"draft": "草稿", "pending": "审批中", "approved": "已通过"}
    if claim.status not in stages or claim.voucher_id or any(a.kind == "invoice" for a in claim.attachments):
        return stop("报销单已制证、已有发票或审批状态不允许补件，请核对原业务")
    names = {field(doc, "claimant_name") for doc in docs} - {""}
    if names:
        applicant = db.scalar(select(models.Employee.name).where(
            models.Employee.tenant_id == tenant, models.Employee.id == claim.applicant_employee_id))
        if not applicant or names != {applicant.strip()}:
            return stop("票面申请人与报销单人员档案不符，请核对垫付人")
    if claim.items and (any(item.tenant_id != tenant or item.amount <= 0 for item in claim.items)
                        or sum(item.amount for item in claim.items) != claim.total_amount):
        return stop("报销明细与单据合计不符，请先核对报销单")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    if not company or not company.tax_number.strip() or not company.name.strip():
        return stop("请补齐本账套企业名称及税号")
    identities = [invoice_identity(doc) for doc in docs]
    if not all(identities) or len({identity[0] for identity in identities}) != len(docs):
        return stop("报销发票号码重复或购销方税号不全，请核对原件")
    parties = defaultdict(list)
    for customer in db.scalars(select(models.Customer).where(models.Customer.tenant_id == tenant)):
        parties[customer.tax_number.strip().upper()].append(customer)
    dates = set()
    total = Decimal("0")
    for doc, identity in zip(docs, identities):
        if (doc.voucher_id or doc.expense_claim_id or doc.status not in (None, "needs_review", "unassigned", "recognized") or is_red(doc)
                or doc.warnings or any(isinstance(v, dict) and v.get("conflicts")
                                       for v in (doc.extracted_fields or {}).values())):
            return stop(f"原件 #{doc.id} 已有归属、红冲或字段冲突，请核对后再匹配整单")
        if (identity[2] != company.tax_number.strip().upper() or identity[1] == identity[2]
                or field(doc, "buyer_name") != company.name.strip()):
            return stop(f"原件 #{doc.id} 购方名称或税号与本账套不符")
        sellers = parties[identity[1]]
        if (len(sellers) != 1 or not sellers[0].is_active or not field(doc, "seller_name")
                or sellers[0].name.strip() != field(doc, "seller_name")):
            return stop(f"原件 #{doc.id} 销方名称及税号未匹配唯一启用的往来档案")
        try:
            dates.add(date.fromisoformat(field(doc, "issued_on")))
        except ValueError:
            return stop(f"原件 #{doc.id} 开票日期不完整，请核对报销期间")
        face = field(doc, "total_amount")
        if (not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,2})?", face) or Decimal(face) <= 0
                or field(doc, "currency") not in {"", "人民币", "人民币元", "CNY", "RMB"}
                or field(doc, "transaction_amount")):
            return stop(f"原件 #{doc.id} 需核对价税合计、币种或混入的结算信息")
        total += Decimal(face)
    pool = db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id == tenant)).all()
    counts = Counter(invoice_identity(doc) for doc in pool)
    if any(counts[identity] != 1 for identity in identities):
        return stop("同一发票身份多次出现，请先核对重复原件")
    from .intake_reconcile import payment_match
    orders = {field(doc, "order_no") for doc in docs} - {""}
    single_seller = len({identity[1] for identity in identities}) == 1
    for peer in pool:
        if peer.id in keys:
            continue
        direct_total = (peer.document_type == "payment" and single_seller
                        and field(peer, "payer_name") == company.name.strip()
                        and field(peer, "payee_name") == field(docs[0], "seller_name")
                        and amount(peer) == total and (not business_date(peer) or
                            any(abs((business_date(peer) - day).days) <= 3 for day in dates)))
        if (direct_total or field(peer, "claim_no") == number
                or (peer.document_type == "payment" and any(payment_match(doc, peer) for doc in docs))
                or (peer.document_type in {"payment", "acceptance"} and field(peer, "order_no") in orders)):
            return stop("另有同单号原件、银行付款或验收记录，请核对企业直付与个人垫付，避免重复报销")
    numbers = {identity[0] for identity in identities}
    for other in db.scalars(select(models.ExpenseClaim).where(models.ExpenseClaim.tenant_id == tenant)):
        refs = set(re.findall(r"(?:发票号码|发票号|票号)\s*[:：]?\s*([0-9]{8,20})(?![0-9])",
                              f"{other.reason} {other.note}"))
        if (other.id != claim.id and refs & numbers) or (other.id == claim.id and refs - numbers):
            return stop("报销单引用的发票不齐或其他报销单引用同一票号，请核对归属")
    if issue := _attachment_issue(db, tenant, docs):
        return stop(issue)
    row["evidence"].append(f"报销单 {number} · {stages[claim.status]} · {len(keys)} 张发票合计 {total:.2f} 元")
    if total != claim.total_amount:
        if total < claim.total_amount:
            return stop(f"与报销单相差 {claim.total_amount-total:.2f} 元，请补传同报销单号发票或核对非票费用")
        return stop(f"超过报销单金额 {total-claim.total_amount:.2f} 元，请核对重复票据或部分报销")
    row.update(action="claim", claim_id=claim.id)
    row["evidence"].append("购方、销方档案及整单合计一致，仅补附件，保留审批状态")
    return row
