"""组合证据优先于单据预判。任何有歧义的组均保留原件，不能拆成单据自动入账。"""
from collections import Counter
from sqlalchemy import select
from . import models
from .intake_claim_group import claim_groups, claim_row, _attachment_issue
from .intake_grouping import field, invoice_identity, is_red
from .intake_settlement import settlement_groups, settlement_proposal, settlement_issue
from .intake_fee_group import fee_groups, fee_proposal, fee_issues, pending_fee_groups
from fastapi import HTTPException


def joint_rows(db, tenant, pool, selected, can_claim, identities, reverse, peers):
    from .intake_installment import installment_groups, installment_proposal, installment_issue
    from .intake_split import split_groups, split_proposal, split_issue
    from .intake_accrual import accrual_groups, accrual_proposal, accrual_issue
    from .intake_tax_settlement import tax_groups, tax_proposal, tax_issue
    candidates = []
    for kind, groups in (("claim", claim_groups(db, pool, can_claim)),
                         ("expense", settlement_groups(db, pool)), ("fee", fee_groups(db, pool)),
                         ("installment", installment_groups(db, pool)), ("split", split_groups(db, pool)), ("tax", tax_groups(db, pool)), ("accrual", accrual_groups(db, pool))):
        for group in groups:
            candidates.append((kind, group))
    used = Counter(d.id for _, docs in candidates for d in docs)
    related = {d.id for _, docs in candidates for d in docs}
    for pending in pending_fee_groups(db, [d for d in pool if d.id not in related], selected-related):
        candidates.append(("loose", pending))
        related.update(d.id for d in pending)
    remaining = selected - related
    loose = [d for d in pool if d.id in remaining and not d.voucher_id and not d.expense_claim_id
             and (field(d, "bank_kind") == "企业银行收费" or
                  (d.document_type == "invoice" and "金融" in field(d, "description")))]
    if len(loose) > 1 and any(d.document_type == "invoice" for d in loose) and any(
            d.document_type == "payment" for d in loose):
        candidates.append(("loose", loose))
    receipts = Counter((key, field(d, key)) for d in pool if d.document_type == "payment" for key in ("transaction_no", "receipt_no")
                       if field(d, key))
    claim_numbers = set(db.scalars(select(models.ExpenseClaim.claim_no).where(
        models.ExpenseClaim.tenant_id == tenant)))
    for kind, docs in candidates:
        keys = [d.id for d in docs]
        if not selected.intersection(keys):
            continue
        if len(keys) > 100:
            raise HTTPException(409, "同一关联组超过 100 件，请核对编号后分组")
        invoices = [d for d in docs if d.document_type == "invoice"]
        issues = []
        row = dict(document_ids=keys, invoice_id=invoices[0].id if invoices else None,
                   action=None, context="未说明", claim_id=None, open_prefill=False, issues=issues,
                   evidence=[f"已找到 {len(invoices)} 张发票，共 {len(keys)} 份关联资料"])
        if any(used[k] > 1 for k in keys):
            issues.append("同一原件对应多组业务，请按订单、账期和收款人确认归属")
        elif kind == "claim":
            row = claim_row(db, docs, can_claim)
        elif any(d.voucher_id or d.expense_claim_id or d.status == "assigned" for d in docs):
            issues.append("已有归属，请在原凭证或报销单补附件")
        elif any(d.warnings or is_red(d) or any(isinstance(x, dict) and x.get("conflicts")
                 for x in d.extracted_fields.values()) for d in docs):
            issues.append("存在红冲、识别冲突或校验提示，请先核对原件")
        elif any(not invoice_identity(i) or identities[invoice_identity(i)] != 1 for i in invoices):
            issues.append("发票身份不完整或重复，请核对票号与税号")
        elif any(receipts[key, field(d, key)] > 1 for key in ("transaction_no", "receipt_no") for d in docs):
            issues.append("交易流水或回单编号重复，请先查已关联付款")
        elif any(reverse.get(field(i, "invoice_no")) for i in invoices) or any(
                field(d, "claim_no") and (d.document_type not in {"expense_claim", "claim_authorization"} or
                field(d, "claim_no") in claim_numbers) for d in docs):
            issues.append("已有报销线索，请先查报销单及付款归属，避免重复确认费用")
        elif any(other.id not in keys for i in invoices for group in peers[i.id] for other in group):
            issues.append("另有付款或验收候选，请先确认唯一归属")
        elif problem := _attachment_issue(db, tenant, docs):
            issues.append(problem)
        elif kind == "loose":
            issues.extend(fee_issues(docs) or ["核对银行收费汇总发票覆盖的流水、金额及期间，勿重复入账"])
        else:
            proposal = {"installment": installment_proposal, "split": split_proposal, "fee": fee_proposal, "tax": tax_proposal, "accrual": accrual_proposal}.get(kind, settlement_proposal)(db, docs)
            if proposal:
                row.update(proposal=proposal, context=proposal["business_context"], open_prefill=True)
                if proposal["ready_to_save"] and not proposal["missing"]:
                    row.update(action="draft")
                    row["evidence"].append(proposal["matched_rule"]["name"])
                else:
                    issues.extend(proposal["missing"] or ["请复核账套规则和分录金额"])
            else:
                issues.append({"installment": installment_issue, "split": split_issue,"expense": settlement_issue,"tax": tax_issue,"accrual": accrual_issue}.get(kind, lambda d: "请核对银行收费期间及税额")(docs))
        yield row, docs


def later_evidence(row, doc, pool):
    """补件只能引导核对原业务。相同订单或账期不是修改已存凭证的授权。"""
    from .intake_grouping import amount, service_period
    from .intake_settlement import _purpose
    if doc.voucher_id or doc.expense_claim_id:
        return False
    order = field(doc, "order_no")
    period = service_period(doc)
    telecom = doc.document_type == "payment" and _purpose(doc) == "通讯服务"
    links = set()
    for previous in pool:
        if not previous.voucher_id:
            continue
        if order and len(order) >= 6 and field(previous, "order_no") == order:
            links.add(previous.voucher_id)
        if (telecom and period and previous.document_type == "invoice"
                and field(previous, "billing_type") == "通信月结账单"
                and field(previous, "buyer_name") == field(doc, "payer_name")
                and service_period(previous) == period and amount(doc) and amount(doc) == amount(previous)):
            links.add(previous.voucher_id)
        if (field(doc, "transaction_no") and field(doc, "transaction_no") == field(previous, "transaction_no")):
            links.add(previous.voucher_id)
    if not links:
        return False
    row.update(action=None, open_prefill=False, prior_voucher_ids=sorted(links)[:5])
    row["issues"].append("已有相关凭证，请核对后补附件；原来暂估应付的，请核对结算或冲销，不要重复计费")
    return True


def payment_gap(doc):
    text = field(doc, "description")
    if "报销" in text:
        return "请补同账期的报销发票，核对报销单、收款人和原期计提；油费还需审批单及逐项明细"
    if "租赁" in text:
        return "请补同期间租赁发票，核对合同标的、服务期和收款人；代收须查授权"
    if "缴税" in text:
        return "请补税收缴款凭证，核对税种、所属期、原计提及滞纳金，勿重复列支"
    if "投资" in text or "注册资本" in text:
        return "请核对出资人、认缴约定和到账记录，区分实收资本、资本溢价与往来款"
    if "退款" in text:
        return "请补原收付款流水，先核对原往来余额及是否已冲回"
    if field(doc, "order_no"):
        return "请补同订单发票，核对是否需验收单或分次付款"
    return "未关联购方发票，可单独预填或人工归组"
