"""跨批次强证据核对，执行时重建计划；没有模型调用或自动过账。"""

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
import hashlib
import json
import re
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import or_, select

from . import models
from .intake_account_rules import classify
from .intake_grouping import field, amount, business_date, invoice_identity, is_red, service_period
from .intake_models import IntakeDocument


def _party_key(doc):
    names = (
        ("payer_name", "payee_name")
        if doc.document_type == "payment"
        else ("buyer_name", "seller_name")
    )
    return (*(field(doc, name) for name in names), amount(doc))


def payment_match(invoice, receipt):
    key = _party_key(invoice)
    if (
        not all(key)
        or key[-1] <= 0
        or key != _party_key(receipt)
        or key[0] == key[1]
        or not business_date(receipt)
        or is_red(receipt)
    ):
        return False
    order, other = field(invoice, "order_no"), field(receipt, "order_no")
    if order and other:
        return order == other and len(order) >= 6
    try:
        issued = date.fromisoformat(field(invoice, "issued_on"))
    except ValueError:
        return False
    return abs((issued - business_date(receipt)).days) <= 3


def acceptance_context(invoice, receipt, record, company):
    """只接受同订单、双方、同含税金额和明确合格结论的整笔采购。"""
    order = field(invoice, "order_no")
    key = _party_key(invoice)
    try:
        when = date.fromisoformat(field(record, "acceptance_on"))
        issued = date.fromisoformat(field(invoice, "issued_on"))
    except ValueError:
        raise ValueError("验收日或开票日期缺失")
    if (
        not company
        or not company.tax_number
        or field(invoice, "buyer_tax_id") != company.tax_number
        or not all(key)
        or key[0] != company.name
        or key[-1] <= 0
        or key != _party_key(record)
        or len(order) < 6
        or order != field(record, "order_no")
        or not field(record, "acceptance_no")
        or is_red(record)
        or field(record, "acceptance_status")
        not in {"合格", "验收合格", "全部验收合格"}
        or any(
            field(record, k) and field(record, k) != field(invoice, k)
            for k in ("buyer_tax_id", "seller_tax_id")
        )
    ):
        raise ValueError(
            "验收单须有编号、合格结论，且订单、购销双方和价税合计均与发票一致"
        )
    if when.strftime("%Y-%m") != issued.strftime("%Y-%m"):
        raise ValueError("验收与开票跨期，请核对暂估或原期入库")
    settlement = field(record, "settlement_status")
    if receipt:
        if not payment_match(invoice, receipt) or settlement not in {
            "",
            "已付款",
            "已付清",
        }:
            raise ValueError("回单与验收结算状态或购销双方不一致")
        if when != business_date(receipt):
            raise ValueError("验收与付款不同日，请分别确认入库和结算")
    elif settlement not in {"未付款", "尚未付款"}:
        raise ValueError("缺少付款回单或明确未付款记录")
    evidence = classify(invoice, company.name, company.tax_number)
    prefix = {("生产材料",): "材料", ("库存商品采购",): "商品"}.get(evidence.signals)
    if not prefix:
        raise ValueError("无法唯一确定材料或商品采购用途")
    return prefix + ("已验收且已付款" if receipt else "已验收尚未付款"), when


def _single_conflict(db, doc, pool, proposal):
    """单张自动制证前排查同笔流水、相近收付和旧账归属。"""
    day = date.fromisoformat(proposal["voucher_date"])
    period = service_period(doc)
    payment = doc.document_type == "payment"
    key = "transaction_no" if payment else "invoice_no"
    number = field(doc, key).upper()
    order = field(doc, "order_no")
    parties = _party_key(doc)[:2]
    for other in pool:
        if doc.id == other.id:
            continue
        if field(other, key).upper() == number or (order and field(other, "order_no") == order):
            return "存在相同业务编号，请核对原件及已有归属"
        if amount(other) != amount(doc):
            continue
        other_parties = _party_key(other)[:2]
        if any(a and b and a != b for a, b in zip(parties, other_parties)):
            continue
        other_day = business_date(other)
        if not other_day and field(other, "issued_on"):
            try:
                other_day = date.fromisoformat(field(other, "issued_on"))
            except ValueError:
                pass
        other_period = service_period(other)
        same_period = (period and (period == other_period or (other_day and period == other_day.isoformat()[:7])))
        if same_period or other_period == day.isoformat()[:7] or (other_day and abs((day - other_day).days) <= 3):
            return "相近日期或同一账期已有同金额原件，请核对是否同笔业务"

    voucher = models.Voucher
    claim = models.ExpenseClaim
    first_day = day.replace(day=1) if period else date.fromordinal(max(1, day.toordinal() - 3))
    last_day = date.fromordinal(min(date.max.toordinal(), day.toordinal() + 3))
    existing = db.scalar(select(voucher.id).where(
        voucher.tenant_id == doc.tenant_id,
        or_(voucher.note.icontains(number, autoescape=True),
            (voucher.total_debit == amount(doc)) & voucher.voucher_date.between(
                first_day, last_day))).limit(1))
    if existing:
        return "旧账已有同编号或日期相近的同金额凭证，请核对归属"
    if db.scalar(select(claim.id).where(claim.tenant_id == doc.tenant_id,
            or_(claim.reason.icontains(number, autoescape=True),
                claim.note.icontains(number, autoescape=True))).limit(1)):
        return "已有报销单引用业务编号，请先核对归属"
    # 凭证附件已由 draft_proposal 核对。另查尚未形成凭证的报销、申请和合同原件。
    attachment = models.Attachment
    paths = db.scalars(select(attachment.stored_path).where(
        attachment.tenant_id == doc.tenant_id, attachment.voucher_id.is_(None),
        attachment.size_bytes == doc.size_bytes,
        or_(attachment.expense_application_id.is_not(None), attachment.expense_claim_id.is_not(None),
            attachment.contract_id.is_not(None), attachment.tax_filing_id.is_not(None))))
    for path in paths:
        try:
            with Path(path).open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() == doc.sha256:
                    return "相同原件已归属其他业务，请核对原附件"
        except OSError:
            return "同大小的历史附件不可读，请先核对归属"
    return None


def _single_candidate(db, doc, pool, row):
    from .intake_draft_proposal import draft_proposal

    payment = doc.document_type == "payment"
    if doc.status not in (None, "needs_review"):
        return
    if not (field(doc, "description") or field(doc, "item_summary")
            or (payment and field(doc, "bank_service"))):
        return
    if payment:
        if not field(doc, "transaction_no") or not field(doc, "transaction_on") or not business_date(doc):
            return
    elif not service_period(doc):
        return
    proposal = draft_proposal(db, [doc.id], allow_model=False)
    basis = "bank_receipt" if payment else "telecom_bill"
    if (proposal.get("auto_basis") != basis or not proposal["ready_to_save"]
            or proposal["missing"] or not proposal["voucher_date"]):
        return
    conflict = _single_conflict(db, doc, pool, proposal)
    if conflict:
        row["issues"].append(conflict)
        return
    row.update(action="draft", proposal=proposal, context=proposal["business_context"])
    row["evidence"].append("银行流水及交易日已识别" if payment else "通信服务账期 " + service_period(doc))


def _seal_action(row, documents):
    if row["action"]:
        row["token"] = hashlib.sha256(
            json.dumps([row, [doc.sha256 for doc in documents]], sort_keys=True).encode()
        ).hexdigest()


def reconcile(db, tenant, ids, can_claim):
    from .intake_draft_proposal import draft_proposal

    pool = db.scalars(
        select(IntakeDocument)
        .where(IntakeDocument.tenant_id == tenant)
        .order_by(IntakeDocument.id)
        .limit(5001)
    ).all()
    if len(pool) > 5000:
        raise HTTPException(409, "本账套原件超过自动核对上限，请使用所选原件人工归组")
    selected = set(ids)
    if selected - {d.id for d in pool}:
        raise HTTPException(404, "收集原件不存在")
    sheets = [doc for doc in pool if doc.id in selected and doc.document_type == "expense_manifest"]
    if sheets:
        from .intake_manifest import manifest_groups
        for members, _, _ in manifest_groups(sheets, pool):
            selected.update(doc.id for doc in members)
    company = db.scalar(
        select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant)
    )
    invoices = [d for d in pool if d.document_type == "invoice"]
    identities = Counter(invoice_identity(d) for d in invoices)
    claim_refs = Counter(field(d, "claim_no") for d in invoices)
    # 历史报销单没有结构化发票外键。仅识别显式标注的完整票号，
    # 并要求单据文字同时包含销方税号；不能使用金额或模糊摘要归属。
    claims_by_invoice = defaultdict(list)
    for claim in db.scalars(
        select(models.ExpenseClaim).where(models.ExpenseClaim.tenant_id == tenant)
    ):
        content = " ".join([claim.reason or "", claim.note or ""])
        numbers = set(
            re.findall(
                r"(?:发票号码|发票号|票号)\s*[:：]?\s*([0-9]{8,20})(?![0-9])", content
            )
        )
        for number in numbers:
            claims_by_invoice[number].append((claim, content, len(numbers)))
    records, banks = defaultdict(list), defaultdict(list)
    for doc in pool:
        if doc.document_type == "payment":
            banks[_party_key(doc)].append(doc)
        elif doc.document_type == "acceptance":
            records[field(doc, "order_no")].append(doc)
    serials = Counter(
        (doc.document_type, field(doc, k))
        for doc in pool
        for k in ("transaction_no", "acceptance_no")
        if field(doc, k)
    )
    peers, used = {}, Counter()
    for invoice in invoices:
        records_for = (
            records.get(field(invoice, "order_no"), [])
            if field(invoice, "order_no")
            else []
        )
        possible = (
            banks.get(_party_key(invoice), []) if all(_party_key(invoice)) else []
        )
        if len(possible) + len(records_for) > 100:
            raise HTTPException(409, "同主体同金额或订单候选过多，请人工核对")
        matched = [d for d in possible if payment_match(invoice, d)]
        peers[invoice.id] = matched, records_for
        used.update(d.id for d in matched + records_for)
    output, covered = [], set()
    from . import intake_supplements as supplements
    by_id = {d.id: d for d in pool}
    support_links = supplements.candidates(pool)
    # 补传的是辅助件时，也重新核对尚未制证的凭证主体及付款/验收证据。
    selected.update(support_links[key].id for key in tuple(selected)
                    if key in support_links and not support_links[key].voucher_id and not support_links[key].expense_claim_id)
    # 已核对保存的关系须先恢复，后续重识别/补证无需再次选择整组。
    # 关系只证明归属，proposal仍逐次检查付款、税额、期间、科目和专项原件。
    from .intake_manual_groups import relation_rows
    for row,members in relation_rows(db,pool,selected,covered,mode="manual",can_claim=can_claim):
        if len(output)>=100:
            raise HTTPException(409,"关联候选超过100组，请缩小选择范围")
        covered.update(row["document_ids"])
        _seal_action(row,members)
        output.append(row)
    for row, members in supplements.existing_draft_rows(db, tenant, selected, covered, support_links, by_id):
        covered.update(row["document_ids"])
        _seal_action(row, members)
        output.append(row)
    from .intake_evidence import joint_rows, later_evidence, payment_gap
    for row, members in joint_rows(db, tenant, pool, selected, can_claim, identities, claims_by_invoice, peers):
        if covered.intersection(row["document_ids"]):
            continue
        if len(output) >= 100:
            raise HTTPException(409, "关联候选超过 100 组，请缩小选择范围")
        covered.update(row["document_ids"])
        if row["action"] == "draft" and not row.get("proposal", {}).get("origin_voucher_id"):
            for member in members:
                if later_evidence(row, member, pool):
                    row.pop("proposal", None)
                    break
        _seal_action(row, members)
        output.append(row)
    from .contract_accounting import contract_rows
    for row,members in contract_rows(db,pool,selected,covered):
        if len(output)>=100:
            raise HTTPException(409,"关联候选超过100组，请缩小选择范围")
        covered.update(row["document_ids"])
        _seal_action(row,members)
        output.append(row)
    for row,members in relation_rows(db,pool,selected,covered,mode="auto",can_claim=can_claim):
        if len(output)>=100:
            raise HTTPException(409,"关联候选超过100组，请缩小选择范围")
        covered.update(row["document_ids"])
        _seal_action(row,members)
        output.append(row)
    for invoice in invoices:
        if invoice.id in covered:
            continue
        matched, records_for = peers[invoice.id]
        docs = [invoice] + matched + records_for
        keys = [d.id for d in docs]
        if not selected.intersection(keys):
            continue
        covered.update(keys)
        issues = []
        row = dict(
            invoice_id=invoice.id,
            document_ids=keys,
            issues=issues,
            action=None,
            open_prefill=False,
            context="未说明",
            claim_id=None,
            evidence=[],
        )
        output.append(row)
        if len(output) > 100:
            raise HTTPException(409, "关联候选超过 100 组，请缩小选择范围")
        if any(d.voucher_id or d.expense_claim_id or d.status == "assigned" for d in docs):
            issues.append("关联原件已有归属，请核对原业务")
        if (
            len(matched) > 1
            or len(records_for) > 1
            or any(used[d.id] > 1 for d in docs)
        ):
            issues.append("存在多笔相近业务，不能唯一关联")
        if (
            not invoice_identity(invoice)
            or identities[invoice_identity(invoice)] != 1
            or is_red(invoice)
        ):
            issues.append("发票身份不完整、重复或红冲")
        if any(
            d.warnings
            or any(
                isinstance(v, dict) and v.get("conflicts")
                for v in (d.extracted_fields or {}).values()
            )
            for d in docs
        ):
            issues.append("原件含校验提醒或冲突字段")
        # 销项单票可核对收入场景。它不参与购方付款/验收自动归组。
        if (not issues and len(docs) == 1 and company and company.tax_number
                and field(invoice, "seller_tax_id") == company.tax_number
                and field(invoice, "seller_name") == company.name
                and field(invoice, "buyer_tax_id") != company.tax_number
                and not field(invoice, "claim_no") and not claims_by_invoice[field(invoice, "invoice_no")]):
            row["open_prefill"] = True
            issues.append("本企业销项发票，请确认履约、业务期间和结算情况")
            continue
        if (
            not company
            or not company.tax_number
            or field(invoice, "buyer_tax_id") != company.tax_number
        ):
            issues.append("未确认本企业购方身份")
        if any(
            serials[(d.document_type, field(d, k))] > 1
            for d in docs
            for k in ("transaction_no", "acceptance_no")
            if field(d, k)
        ):
            issues.append("银行流水号或验收单号重复")
        if company and (field(invoice, "buyer_name") != company.name
                        or field(invoice, "seller_tax_id") == company.tax_number):
            issues.append("购销双方身份冲突或购方名称不符")
        try:
            date.fromisoformat(field(invoice, "issued_on"))
        except ValueError:
            issues.append("缺少明确开票日，无法核对期间")
        if issues:
            continue
        claim_no = field(invoice, "claim_no")
        reverse = claims_by_invoice[field(invoice, "invoice_no")]
        if reverse:
            seller = re.escape(field(invoice, "seller_tax_id"))
            if (
                len(reverse) != 1
                or reverse[0][2] != 1
                or not can_claim
                or not re.search(
                    r"(?<![A-Za-z0-9])" + seller + r"(?![A-Za-z0-9])", reverse[0][1]
                )
                or (claim_no and reverse[0][0].claim_no != claim_no)
                or (not claim_no and claim_refs[reverse[0][0].claim_no])
            ):
                issues.append("报销单引用票号，须核对唯一归属和销方税号")
                continue
            claim_no = reverse[0][0].claim_no
        if any(field(d, "claim_no") and field(d, "claim_no") != claim_no for d in docs):
            issues.append("报销编号不一致")
        elif claim_no:
            claims = (
                db.scalars(
                    select(models.ExpenseClaim).where(
                        models.ExpenseClaim.tenant_id == tenant,
                        models.ExpenseClaim.claim_no == claim_no,
                    )
                ).all()
                if can_claim
                else []
            )
            if (
                len(claims) != 1
                or claim_refs[claim_no] > 1
                or not amount(invoice)
                or amount(invoice) <= 0
                or claims[0].total_amount != amount(invoice)
                or claims[0].voucher_id
                or claims[0].status not in {"draft", "pending", "approved"}
                or matched
                or records_for
                or any(a.kind == "invoice" for a in claims[0].attachments)
            ):
                if (len(claims) == 1 and not claims[0].voucher_id and amount(invoice)
                        and claims[0].total_amount > amount(invoice)):
                    issues.append("发票不足报销总额，请补传同单号发票或核对非票费用")
                else:
                    issues.append("请核对报销权限、单号、金额、已有附件和付款归属")
            else:
                duplicate_check = draft_proposal(db, keys, allow_model=False)
                if any(
                    "相同原件" in w or "历史附件" in w
                    for w in duplicate_check["warnings"]
                ):
                    issues.extend(duplicate_check["warnings"])
                    continue
                row.update(action="claim", claim_id=claims[0].id)
                basis = "票号、销方税号" if reverse else "报销单号"
                row["evidence"].append(f"报销单 {claim_no} · {basis}及整单金额一致")
        elif later_evidence(row, invoice, pool):
            continue
        elif not matched and not records_for:
            row["open_prefill"] = True
            _single_candidate(db, invoice, pool, row)
            if not row["action"] and not issues:
                from .intake_fee_group import fee_issues
                issues.extend(fee_issues([invoice]) or ["缺少可唯一关联的付款、验收或报销记录"])
        else:
            if matched:
                row["evidence"].append(f"双方和金额一致 · 银行回单 #{matched[0].id}")
                row["context"] = "已经付款"
            if records_for:
                try:
                    row["context"], when = acceptance_context(
                        invoice,
                        matched[0] if matched else None,
                        records_for[0],
                        company,
                    )
                    row["evidence"].append(f"验收合格 #{records_for[0].id} · {when}")
                except ValueError as exc:
                    issues.append(str(exc))
                    continue
            row["open_prefill"] = True
            proposal = draft_proposal(db, keys, row["context"], allow_model=False)
            if proposal["ready_to_save"]:
                if matched:
                    bank_id = db.scalar(select(models.Account.id).where(
                        models.Account.tenant_id == tenant, models.Account.code == "1002",
                        models.Account.name == "银行存款", models.Account.is_active.is_(True)))
                    bank_lines = [line for line in proposal["entries"] if line["account_id"] == bank_id]
                    if len(bank_lines) != 1 or Decimal(bank_lines[0]["credit"]) != amount(invoice):
                        issues.append("结算规则与本次银行付款不一致")
                        continue
                row.update(action="draft", proposal=proposal)
            else:
                issues.extend(dict.fromkeys(proposal["missing"] + proposal["warnings"]))
        if matched and not (field(invoice, "order_no") and
                            field(invoice, "order_no") == field(matched[0], "order_no")):
            row["action"] = None
            issues.append("同主体同金额且日期相近，但缺共同订单号，请核对是否同笔付款")
        _seal_action(row, docs)
    unresolved = selected - covered
    for key in sorted(unresolved):
        doc = by_id[key]
        blocked = (doc.voucher_id or doc.expense_claim_id or doc.status == "assigned" or field(doc, "claim_no")
                   or doc.warnings or is_red(doc) or any(isinstance(v, dict) and v.get("conflicts")
                   for v in (doc.extracted_fields or {}).values()))
        row = dict(
            invoice_id=None, claim_id=None, document_ids=[key], context="未说明",
            open_prefill=doc.document_type in {"payment", "order", "contract", "tax_payment"} and not blocked,
            action=None, evidence=[], issues=[],
        )
        if later_evidence(row, doc, pool):
            output.append(row)
            continue
        if row["open_prefill"] and doc.document_type == "payment":
            _single_candidate(db, doc, pool, row)
        if not row["action"] and not row["issues"]:
            guide = {
                "expense_claim": "请补齐报销明细对应的发票和付款回单，核对申请人与收款人",
                "acceptance": "请补同订单发票；已付款时还需同订单付款回单",
                "tax_payment": "请核对缴款书税种、所属期和原计提凭证，补传扣税回单",
                "contract": "请核对合同号和履约期间，补传发票、验收或付款材料",
                "unknown": "未识别单据类型，请补传清晰原件或手动指定用途",
                "travel_itinerary": "已识别行程日期及合计，请核对对应交通发票、公务用途、垫付人和报销审批；跨期开票须核实际发生期",
                "payment_proof": "已识别消费金额或交易日，仍需核对持卡人、企业/个人结算归属和对应订单；卡末四位不代表本企业账户",
            }
            if field(doc, "merchant_receipt"):
                row["issues"].append("已识别商户收据。请核对收据日期、订阅用途和实际扣款；单独的 $ 无法确认原币，请补支付平台详情或明确换汇依据。")
            elif doc.document_type == "order" and field(doc,"currency") not in ("","CNY","RMB","人民币"):
                row["issues"].append("境外订单请核对本企业用途、服务期间、原币/本币结算与汇率及垫付报销依据，不按异币金额直接匹配")
            elif doc.document_type == "claim_authorization" and not doc.voucher_id:
                row["issues"].append("请补齐同报销单号的费用审批单、发票和银行回单，并由报销审批人员核验委托原件")
            else:
                row["issues"].append("请核对原件及已有归属" if blocked else guide.get(doc.document_type,
                    payment_gap(doc)))
        _seal_action(row, [doc])
        output.append(row)
    from .intake_relation_candidates import focused_review_rows
    output = focused_review_rows(db, pool, selected, output)
    output = supplements.expand_new_drafts(db, tenant, output, support_links, by_id, _seal_action)
    from .intake_pre_vouchers import preliminary_rows
    return preliminary_rows(pool, tenant, selected, output)


def verify_sources(documents):
    for doc in documents:
        try:
            with Path(doc.stored_path).open("rb") as src:
                if hashlib.file_digest(src, "sha256").hexdigest() == doc.sha256:
                    continue
        except OSError:
            pass
        raise HTTPException(409, "关联原件缺失或内容已变更")
