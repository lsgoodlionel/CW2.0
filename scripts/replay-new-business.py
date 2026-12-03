#!/usr/bin/env python3
"""将本地单账套备份的原件在隔离内存账套逐次作为新业务回放。

backend/.venv/bin/python scripts/replay-new-business.py /private/backup.zip
只向备份旁的 new-business-report.json 输出匿名逐项对照。历史分组是已知条件，
不用于推断单张原件的业务场景，历史分录仅作为弱标签。
"""
from collections import Counter, defaultdict
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from decimal import Decimal, InvalidOperation
import argparse
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile
import unicodedata
from unittest.mock import patch
import zipfile

os.environ["DATABASE_URL"] = "sqlite://"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app import models, attach_svc
from app.database import Base
from app.financial_rules import _industry, _standard
from app.intake_account_rules import _PURPOSES, _SIGNALS
from app.intake_draft_proposal import draft_proposal
from app.intake_models import IntakeDocument
from app.intake_router import DocumentSelection, complete_upload
from app.intake_service import detect_file_type, recognize
from app.seed_accounts import ACCOUNTS
from app.seed_financial_rules import seed_financial_rule_presets
from app.seed_subaccounts import SUB_ACCOUNTS
from app.tenant import set_current_tenant

MIGRATION = runpy.run_path(str(Path(__file__).with_name("rehearse-migration.py")))
ACCOUNTS_BY_CODE = {c: (name, category, direction) for c, name, category, direction in ACCOUNTS}
DETAILS = {name for rows in SUB_ACCOUNTS.values() for name, _ in rows}
DETAILS.update({"通讯费", "通信费", "手续费", "专用户", "邮电通讯费", "银行手续费", "利息收入", "应交增值税（进项税额）"})
TERMS = {term for _, values in [*_SIGNALS, *_PURPOSES.values()] for term in values}
TERMS.update("投资 注册 资本金 缴税 退款 代发 金融 银行 转账汇款 报销 油费 加油费 车辆租赁费 服务器租赁费 金融服务 转账汇款 企业银行服务费 结息 通讯 通信 电信服务 月结账单 付款 充值 已付 已缴 预付 未付款 退款 红冲 退货 冲销 福利 招待 餐饮 娱乐 贷款 个人 失败 未成功 未完成 未到账 未入账 未扣款 已撤销 冲正 退回 待处理 处理中 仅供查询 已作废 回退 退汇 撤回 拒绝 FAILED PENDING".split())
CATEGORIES = {
    "billing_type": {"通信月结账单","车辆租赁","服务器租赁"}, "tax_display": {"星号","免税"},
    "bank_kind": {"企业银行收费", "活期结息"},
    "bank_service": {"企业银行服务费", "转账手续费", "活期结息"},
    "bank_account_type": {"基本户", "一般户", "专用户"},
    "currency": {"CNY", "RMB", "人民币", "人民币元"},
    "transaction_status": {"成功", "交易成功", "已完成", "已入账", "已扣款", "已到账", "SUCCESS"},
    "settlement_status": {"已付款", "已付清", "未付款", "尚未付款"},
    "acceptance_status": {"合格", "验收合格", "全部验收合格"},
    "claim_approved": {"已通过"}, "attachment_type": {"费用报销单","银行回单", "税收缴款凭证", "订单", "合同", "支付记录", "验收入库", "零售小票", "铁路电子客票", "航空行程单"},
    "is_red": {"true", "1", "yes", "是", "false", "0"},
    "invoice_type": {"普通发票","红字", "红字发票", "红票", "电子发票", "增值税专用发票", "增值税普通发票"},
    "tax_type": {"企业所得税", "个人所得税", "印花税", "城市维护建设税", "教育费附加", "地方教育费附加"},
}
TYPES = {"journal_reference","expense_claim","invoice", "payment", "payment_proof", "acceptance", "tax_payment", "contract",
         "retail_receipt", "order", "ticket", "unknown"}
REASONS = ("业务日期", "日期", "期间", "付款", "购方", "身份", "往来", "摘要", "金额", "税额",
           "税务", "跨期", "规则", "重复", "归属", "报销", "验收", "冲突", "核对", "回单")


def money(value):
    number = Decimal(str(value))
    if not number.is_finite() or abs(number) >= 10**14:
        raise ValueError("金额无效")
    return number * 7


def shifted(value):
    day = date.fromisoformat(value)
    return day.replace(year=day.year + 28).isoformat()


class Mask:
    def __init__(self):
        self.aliases = defaultdict(dict)
        self.banks = {}

    def alias(self, category, value):
        normalized = "".join(unicodedata.normalize("NFKC", str(value or "")).split()).upper()
        if not normalized:
            return ""
        namespace = self.aliases[category]
        index = namespace.setdefault(normalized, len(namespace) + 1)
        if category == "AC":
            return f"99000000{index:012d}"
        alias = f"{category}{index:08d}"
        if category == "单位":
            banks = [v for k, v in self.banks.items() if normalized.startswith(k)]
            if len(banks) == 1:
                return banks[0] + "分行" + alias
        return alias

    def detail(self, value):
        if value in self.banks:
            return self.banks[value]
        return value if value in DETAILS or not value else self.alias("明细", value)

    def value(self, key, raw):
        value = str(raw).strip() if raw is not None else ""
        if not value:
            return ""
        if key in {"payer_bank", "payee_bank"}:
            matched = [alias for name, alias in self.banks.items() if value.startswith(name)]
            return matched[0] + "支行" if len(matched) == 1 else self.alias("分支机构", value)
        if key == "claim_items":
            return "|".join(str(money(part)) for part in value.split("|"))
        if key in {"journal_company", "claimant_name", "payer_name", "payee_name", "buyer_name", "seller_name", "merchant", "taxpayer_name"}:
            return self.alias("单位", value)
        if key in {"taxpayer_id", "buyer_tax_id", "seller_tax_id", "payer_tax_id", "payee_tax_id"}:
            return self.alias("TAX", value)
        if key in {"bank_account", "payer_account", "payee_account"}:
            return self.alias("AC", value)
        if key in {"reference_voucher_no", "accrual_voucher_no", "tax_payment_no", "transaction_no", "receipt_no", "invoice_no", "invoice_code", "original_invoice_no",
                   "original_invoice_code", "order_no", "claim_no", "contract_no", "acceptance_no", "ticket_no"}:
            if key in {"transaction_no", "receipt_no"}:
                compact = "".join(unicodedata.normalize("NFKC", value).upper().split())
                if not re.fullmatch(r"[A-Z0-9_/-]{4,100}", compact) or not re.search("[1-9]", compact):
                    return "无效"
            return self.alias("REF", value)
        if key in {"journal_debit", "journal_credit", "tax_paid", "total_amount", "transaction_amount", "net_amount", "tax_amount", "amount"}:
            return str(money(value))
        if key in {"journal_date", "issued_on", "occurred_on", "transaction_on", "business_date", "acceptance_on"}:
            return shifted(value)
        if key == "tax_period":
            return "至".join(shifted(part) if len(part)==10 else shifted(part+"-01")[:7] for part in value.split("至"))
        if key == "tax_rate":
            return "已标税率"
        if key == "service_period":
            return shifted(value + "-01")[:7]
        if key in {"description", "item_summary", "item_name", "project_name", "product_name"}:
            text = "".join(value.split())
            return " ".join(sorted(word for word in TERMS if word in text))
        if key in CATEGORIES:
            return value if value in CATEGORIES[key] else "其他"
        return ""

    def fields(self, raw):
        result = {}
        for key, item in raw.items():
            try:
                val = self.value(key, item.get("value"))
            except (ValueError, InvalidOperation, OverflowError):
                val = "无效"
            if val:
                result[key] = {"value": val, "source": "masked"}
                if item.get("conflicts"):
                    result[key]["conflicts"] = [{"value": "冲突"}]
        return result


def build_master(data, mask):
    mask.banks = {row["name"]: mask.alias("明细", row["name"]) + "银行"
                  for row in data.get("sub_accounts", []) if row["account_code"] == "1002"
                  and len(row["name"]) >= 4 and row["name"].endswith("银行")}
    original = data["company"]
    profile = models.CompanyInfo(industry=original.get("industry"), accounting_standard=original.get("accounting_standard"))
    standard = {"small": "小企业会计准则", "enterprise": "企业会计准则"}.get(_standard(profile), "其他")
    taxpayer = original.get("taxpayer_kind")
    company = dict(name=mask.alias("单位", original.get("name")), tax_number=mask.alias("TAX", original.get("tax_number")),
                   bank_account=mask.alias("AC", original.get("bank_account")), industry=_industry(profile),
                   accounting_standard=standard, taxpayer_kind=taxpayer if taxpayer in {"small", "general"} else "unknown")
    customers = [dict(name=mask.alias("单位", row.get("name")), tax_number=mask.alias("TAX", row.get("tax_number")),
                      is_active=bool(row.get("is_active", True))) for row in data.get("customers", [])]
    accounts = []
    for row in data["accounts"]:
        code = row["code"]
        if code not in ACCOUNTS_BY_CODE:
            continue
        name, category, direction = ACCOUNTS_BY_CODE[code]
        valid = (name, category, direction) == (row["name"], row["category"], row["direction"])
        accounts.append(dict(code=code, name=name, category=category, direction=direction,
                             is_active=valid and bool(row.get("is_active", True))))
    subs = [(row["account_code"], mask.detail(row["name"])) for row in data.get("sub_accounts", [])
            if row["name"] and row["account_code"] in ACCOUNTS_BY_CODE and row.get("is_active", True)]
    return company, customers, accounts, subs


def entries(lines, mask):
    return sorted((row["account_code"] if row["account_code"] in ACCOUNTS_BY_CODE else "other",
                   mask.detail(row.get("sub_account") or ""), money(row["debit"]), money(row["credit"])) for row in lines)


def collect(path):
    if path.stat().st_size > MIGRATION["MAX_ARCHIVE_BYTES"]:
        raise ValueError("超出备份上限")
    payload, _ = MIGRATION["inspect_backup"](path.read_bytes())
    mask = Mask()
    base = build_master(payload, mask)
    history = {row["ref"]: entries(row["entries"], mask) for row in payload["vouchers"]}
    seen, docs, groups, current, attached = {}, {}, defaultdict(list), [], []
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory() as tmp:
        names = set(archive.namelist())
        for source in ("intake_documents", "attachments"):
            for row in payload.get(source, []):
                member = MIGRATION["_find_member"](names, row.get("archive_name") or "")
                if not member or archive.getinfo(member).file_size > 20 * 1024**2:
                    blob = b""
                else:
                    blob = archive.read(member)
                digest = hashlib.sha256(blob).digest() if blob else object()
                if digest not in seen:
                    label = f"D{len(seen) + 1:04d}"
                    seen[digest] = label
                    kind = detect_file_type(blob)
                    fields, detected, warnings = {}, "unknown", ["unsupported"]
                    if kind:
                        sample = Path(tmp) / ("sample." + kind)
                        sample.write_bytes(blob)
                        try:
                            fields, detected, warnings = recognize(sample, kind)
                        except Exception:
                            fields, detected, warnings = {}, "unknown", ["failed"]
                        finally:
                            sample.unlink(missing_ok=True)
                    conflict = any(v.get("conflicts") for v in fields.values())
                    docs[label] = dict(document_type=detected if detected in TYPES else "unknown",
                                       extracted_fields=mask.fields(fields),
                                       warnings=["原件待核验"] if warnings or conflict else [],
                                       scan="unsupported" if not kind else "failed" if warnings == ["failed"] else "read")
                label = seen[digest]
                if source == "intake_documents" and not row.get("voucher_ref") and not row.get("claim_ref"):
                    current.append(label)
                elif source == "attachments":
                    category = {"invoice": "invoice", "receipt": "payment", "contract": "contract",
                                "tax_payment": "tax_payment"}.get(row.get("kind"))
                    attached.append((label, row.get("voucher_ref"), category))
                    if row.get("voucher_ref") in history:
                        groups[row["voucher_ref"]].append(label)
    # 所有原始标识、附加原文、历史摘要及映射均在此函数中丢弃。
    references = {ref: f"G{i:04d}" for i, ref in enumerate(groups, 1)}
    return (base, docs, current, [(label, references.get(ref), category) for label, ref, category in attached],
            {references[ref]: (list(dict.fromkeys(labels)), history[ref]) for ref, labels in groups.items()},
            len(history))


def seed(engine, master):
    Base.metadata.create_all(engine)
    company, customers, accounts, subs = master
    with Session(engine) as db:
        db.add(models.CompanyInfo(tenant_id=1, **company))
        db.add_all(models.Customer(tenant_id=1, **customer) for customer in customers)
        chart = {item["code"]: models.Account(tenant_id=1, **item) for item in accounts}
        db.add_all(chart.values())
        db.flush()
        for index, (code, name) in enumerate(subs, 1):
            if code in chart:
                db.add(models.SubAccount(tenant_id=1, account_id=chart[code].id, name=name, code=f"S{index:05d}"))
        seed_financial_rule_presets(db)
        db.commit()


def signature(lines):
    return sorted((code, "借" if debit else "贷") for code, _, debit, credit in lines if debit or credit)


def load_masked(db, folder, docs, labels):
    ids = []
    for label in labels:
        values = docs[label]
        sample = folder / (label + ".json")
        body = json.dumps([label, values], ensure_ascii=False).encode()
        sample.write_bytes(body)
        source = IntakeDocument(tenant_id=1, sha256=hashlib.sha256(body).hexdigest(),
            original_name=sample.name, stored_path=str(sample), size_bytes=len(body), mime_type="application/json",
            document_type=values["document_type"], extracted_fields=values["extracted_fields"], warnings=values["warnings"])
        db.add(source)
        db.flush()
        ids.append(source.id)
    return ids


def replay(db, folder, docs, labels, reference):
    ids = load_masked(db, folder, docs, labels)
    from app.intake_relation_candidates import relation_candidates
    links = relation_candidates(db, db.query(IntakeDocument).all(), set(ids))
    result = complete_upload(DocumentSelection(document_ids=ids), db, None)
    status = result["status"]
    output = {"status": status, "relations": dict(count=len(links),
        complete=any(set(c["document_ids"])==set(ids) for c in links),
        strong=sum(c["strength"]=="strong" for c in links))}
    issues = list(result.get("issues", []))
    children = result.get("items", [])
    issues.extend(issue for item in children for issue in item.get("issues", []))
    if children:
        output["parts"] = dict(Counter(item["status"] for item in children))
        output["saved_count"] = db.query(models.Voucher).count()
        if output["saved_count"] != output["parts"].get("draft", 0):
            raise RuntimeError("批次保存数量不一致")
    if len(labels) > 1:
        linked = db.query(IntakeDocument).filter(IntakeDocument.voucher_id.is_not(None)).all()
        output["linked_documents"] = len(linked)
        before = {d.id: d.voucher_id for d in linked}
        if before:
            count = db.query(models.Voucher).count()
            complete_upload(DocumentSelection(document_ids=ids), db, None)
            db.expire_all()
            after = {d.id: d.voucher_id for d in db.query(IntakeDocument) if d.voucher_id}
            if before != after or count != db.query(models.Voucher).count():
                raise RuntimeError("批次重试改变归属或重复保存")
            output["idempotent"] = True
    if status == "draft":
        voucher = db.get(models.Voucher, result["voucher_id"])
        if voucher.status != "draft" or len(voucher.attachments) != len(ids):
            raise RuntimeError("草稿状态或附件不符")
        lines = [(db.get(models.Account, r.account_id).code, r.sub_account or "", r.debit, r.credit)
                 for r in voucher.entries]
    elif children:
        # 部分已保存时，不能将已归属附件再次送入整组预填。
        lines = []
    else:
        proposal = draft_proposal(db, ids, result.get("business_context", "未说明"), allow_model=False)
        issues.extend(proposal.get("missing", []))
        issues.extend(proposal.get("warnings", []))
        lines = [(db.get(models.Account, r["account_id"]).code, r["sub_account"] or "",
                  Decimal(r["debit"]), Decimal(r["credit"])) for r in proposal.get("entries", [])]
    output["issues"] = sorted({term for term in REASONS if any(term in issue for issue in issues)})
    checks = {
        "请补充付款": "缺结算、报销或履约依据",
        "业务日期待确认": "缺业务日期，不能只用开票日",
        "未唯一匹配": "往来档案或明细无法唯一匹配",
        "没有唯一适配": "场景与已启用规则无法唯一匹配",
        "税额未可靠": "税额缺失，无法确定价税拆分",
        "金额依据不足": "规则需要的金额字段不齐",
        "跨期": "核对原期计提、预付和本期归属",
        "未核实": "票据主体或交易事实未核实",
        "摘要待确认": "未取得有效业务摘要",
        "唯一证据组": "附件未构成唯一证据组",
        "冲突": "字段或归属存在冲突",
    }
    output["review_points"] = [reason for term, reason in checks.items() if any(term in msg for msg in issues)]
    if status == "draft":
        check = ("暂估应付，核对结算、垫付及前期计提" if "暂估" in voucher.note else
                 "核对报销审批、收款人及原期计提" if "报销" in voucher.note else
                 "核对租赁标的、所属期和费用化条件" if "租赁" in voucher.note else "核对回单及银行账户明细")
        output["review_points"] = [check]
    elif not output["review_points"]:
        output["review_points"].append("核对分组及附件归属" if len(ids) > 1 else "核对单据类别及自动保存条件")
    for phrase in ("申请人与实际收款人不一致", "核对租赁标的", "多笔扣费", "不同月", "汇总发票",
                   "同一原件对应多组", "不抵扣", "补齐", "验收", "扣费回单", "跨期", "已归属"):
        if any(phrase in msg for msg in issues):
            output["review_points"].append(phrase)
    output["accounts"] = signature(lines)
    if reference is not None:
        output["history_accounts"] = signature(reference)
        if lines and reference:
            output["accounts_match"] = signature(lines) == signature(reference)
            output["total_match"] = sum(line[2] for line in lines) == sum(line[2] for line in reference)
            output["detail_comparable"] = all(line[0] != "other" for line in reference)
            if output["detail_comparable"]:
                output["lines_match"] = sorted(lines) == reference
                if not output["total_match"]:
                    output["review_points"].append("历史合计与建议不符，核对原件范围及金额")
                if not output["accounts_match"]:
                    output["review_points"].append("历史科目或方向不同，核对结算路径")
                elif not output["lines_match"]:
                    output["review_points"].append("核对历史明细与分行取数")
    return output


def supplements(engine, folder, docs, groups, rows):
    from app.intake_router import UploadSelection
    outcomes = []
    for row in rows:
        if row["mode"] != "historical_group" or row["status"] != "draft" or len(row["documents"]) < 2:
            continue
        labels = groups[row["group"]][0]
        for last in labels:
            with engine.connect() as conn:
                conn.exec_driver_sql("BEGIN")
                try:
                    with Session(conn, join_transaction_mode="create_savepoint") as db:
                        first = load_masked(db, folder, docs, [k for k in labels if k != last])
                        before = complete_upload(UploadSelection(document_ids=first, include_related=True), db, None)
                        more = load_masked(db, folder, docs, [last])
                        result = complete_upload(UploadSelection(document_ids=more, include_related=True), db, None)
                        count = db.query(models.Voucher).count()
                        if count > 1:
                            raise RuntimeError("补件导致同一业务重复制证")
                        outcomes.append(dict(group=row["group"], withheld=last, first=before["status"],
                                             after=result["status"], prior_link=bool(result.get("prior_voucher_ids")),
                                             drafts=count, linked=db.query(IntakeDocument).filter(
                                                 IntakeDocument.voucher_id.is_not(None)).count()))
                finally:
                    conn.rollback()
    return outcomes


def run(path):
    master, docs, current, attached, groups, count = collect(path)
    set_current_tenant(1)
    engine = create_engine("sqlite://")
    seed(engine, master)
    rows = []
    cases = [("current", [label], None, None) for label in current]
    cases.extend(("historical_single", [label], group, category) for label, group, category in attached)
    cases.extend(("historical_group", labels, group, None) for group, (labels, _) in groups.items())
    if len(docs) <= 100:
        cases.append(("mixed_batch", list(docs), None, None))
    with tempfile.TemporaryDirectory() as tmp, patch.object(attach_svc, "upload_root", return_value=Path(tmp)):
        for mode, labels, group, category in cases:
            row = dict(mode=mode, documents=labels, group=group, types=[docs[k]["document_type"] for k in labels])
            if category:
                row["history_kind"] = category
                row["type_match"] = category == row["types"][0]
            reference = groups[group][1] if group else None
            if mode == "historical_single" and group and len(groups[group][0]) != 1:
                reference = None
            with engine.connect() as conn:
                # 外层事务隔离每个业务。应用层的 commit 仅释放 SAVEPOINT。
                conn.exec_driver_sql("BEGIN")
                try:
                    with Session(conn, join_transaction_mode="create_savepoint") as db:
                        if db.query(models.Voucher).count() or db.query(IntakeDocument).count():
                            raise RuntimeError("案例未隔离")
                        row.update(replay(db, Path(tmp), docs, labels, reference))
                finally:
                    conn.rollback()
            rows.append(row)
        late = supplements(engine, Path(tmp), docs, groups, rows)
    engine.dispose()
    summary = {"unique_sources": len(docs), "history_vouchers": count, "history_groups": len(groups),
               "scan": Counter(x["scan"] for x in docs.values())}
    for mode in ("current", "historical_single", "historical_group"):
        selected = [r for r in rows if r["mode"] == mode]
        drafts = [r for r in selected if r["status"] == "draft"]
        metrics = ("accounts_match", "total_match", "detail_comparable", "lines_match")
        summary[mode] = {"cases": len(selected), "status": Counter(r["status"] for r in selected),
                         "draft_comparable": sum("accounts_match" in r for r in drafts),
                         "draft_only": {k: sum(bool(r.get(k)) for r in drafts) for k in metrics},
                         "labeled_types": sum("type_match" in r for r in selected),
                         "type_match": sum(bool(r.get("type_match")) for r in selected),
                         "comparable": sum("accounts_match" in r for r in selected),
                         **{k: sum(bool(r.get(k)) for r in selected) for k in metrics}}
    associated=[r for r in rows if r["mode"]=="historical_group" and len(r["documents"])>1]
    summary["relation_coverage"] = dict(groups=len(associated),
        complete=sum(r["relations"]["complete"] for r in associated),
        partial=sum(bool(r["relations"]["count"]) and not r["relations"]["complete"] for r in associated),
        none=sum(not r["relations"]["count"] for r in associated))
    mixed = next((r for r in rows if r["mode"] == "mixed_batch"), None)
    if mixed:
        summary["mixed_batch"] = {k: mixed[k] for k in ("parts", "linked_documents", "idempotent", "saved_count") if k in mixed}
    safe_index = {}
    for label, doc in docs.items():
        fields = doc["extracted_fields"]
        safe_index[label] = {
            "scan": doc["scan"], "type": doc["document_type"], "fields": sorted(fields),
            "warning": bool(doc["warnings"]),
            "categories": {k: v["value"] for k, v in fields.items()
                           if k in CATEGORIES or k in {"description", "item_summary"}},
        }
    summary["supplements"] = dict(cases=len(late), completed=sum(r["after"] == "draft" for r in late),
                                  prior=sum(r["prior_link"] for r in late))
    return {"summary": summary, "supplements": late, "cases": rows, "sources": safe_index,
            "method": "独立空账套，历史仅供分组和对照。单张来自多附件凭证时不与整张凭证比对。预填与草稿均可参与比对。历史不是财务标准答案。"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    path = parser.parse_args().backup.resolve()
    root = Path(__file__).resolve().parents[1]
    if path.is_relative_to(root) or not path.is_file():
        parser.error("请提供仓库外的本地私有备份")
    destination = path.with_name("new-business-report.json")
    if destination == path:
        parser.error("报告路径冲突")
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), patch("socket.socket.connect", side_effect=PermissionError):
        result = run(path)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    os.replace(stream.name, destination)
    print(json.dumps(result["summary"], ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        import traceback
        frames = traceback.extract_tb(error.__traceback__)
        print(type(error).__name__, [(Path(f.filename).name, f.lineno) for f in frames[-6:]], file=sys.stderr)
        sys.exit(1)
