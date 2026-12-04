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
from app.financial_references import account_catalog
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
PUBLIC_ACCOUNT_CODES = set(ACCOUNTS_BY_CODE)
PUBLIC_ACCOUNT_NAMES = {name for name, _, _ in ACCOUNTS_BY_CODE.values()}
for standard in ("small", "enterprise"):
    PUBLIC_ACCOUNT_CODES.update(row["code"] for row in account_catalog(standard)["accounts"])
    PUBLIC_ACCOUNT_NAMES.update(row["name"] for row in account_catalog(standard)["accounts"])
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
    "claim_approved": {"已通过"}, "attachment_type": {"费用报销单","银行回单", "税收缴款凭证", "订单", "合同", "支付记录", "验收入库", "零售小票", "铁路电子客票", "航空行程单", "记账凭证副本", "费用分割单", "分割结算确认单", "委托代领授权书"},
    "is_red": {"true", "1", "yes", "是", "false", "0"},
    "invoice_type": {"普通发票","红字", "红字发票", "红票", "电子发票", "增值税专用发票", "增值税普通发票"},
    "tax_type": {"企业所得税", "个人所得税", "印花税", "城市维护建设税", "教育费附加", "地方教育费附加"},
}
TYPES = {"journal_reference","expense_claim","invoice", "payment", "payment_proof", "acceptance", "tax_payment", "contract",
         "retail_receipt", "order", "ticket", "unknown", "claim_authorization", "expense_split", "split_settlement"}
REASONS = ("业务日期", "日期", "期间", "付款", "购方", "身份", "往来", "摘要", "金额", "税额",
           "税务", "跨期", "规则", "重复", "归属", "报销", "验收", "冲突", "核对", "回单")
SAFE_WARNINGS = {
    "完税证明涉及多行、滞纳金或合计不一致，请分项核对", "价税合计与未税金额、税额不一致，请核对原件",
    "税率与未税金额、税额不一致，可能含多税率或免税项目", "金额或税率无法校验，请人工核对",
    "附件类型冲突，请核对或拆分原件", "分割资料与其他原件混排，请分开上传", "委托书与其他原件混排，请拆分后上传",
    "报销单和发票混排，请分开上传", "零售小票仅作辅助材料，请核对原币金额、千位符及币种，不自动折算记账",
    "回单缺少交易日期或金额", "Word 正文仅供预填，请核对签署版、修订与表格内容",
    "交易金额不一致，请对照回单大小写金额和交易明细", "unsupported", "failed",
}


def warning_types(warnings, conflict=False):
    out = []
    for warning in warnings:
        if warning in SAFE_WARNINGS:
            out.append(warning)
        elif re.fullmatch(r"(?:[a-z_]+|付款开户行|收款开户行|交易流水|付款账号|收款账号|回单编号) 存在多个不同识别值，请核对原件", str(warning)):
            out.append(warning)
        else:
            out.append("其他识别异常，原文未写入评估报告")
    if conflict and not out:
        out.append("原件字段存在多个冲突值，请先核对")
    return list(dict.fromkeys(out))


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
        self.chart_codes = {}

    def chart_code(self, value):
        return self.chart_codes.get(str(value or ""), "unmapped")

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
        # 往来明细可能直接使用客户/员工全名，须与主体字段保持同一别名，不能断开引用。
        return value if value in DETAILS or not value else self.alias("单位", value)

    def value(self, key, raw):
        value = str(raw).strip() if raw is not None else ""
        if not value:
            return ""
        if key in {"payer_bank", "payee_bank"}:
            matched = [alias for name, alias in self.banks.items() if value.startswith(name)]
            return matched[0] + "支行" if len(matched) == 1 else self.alias("分支机构", value)
        if key == "claim_items":
            return "|".join(str(money(part)) for part in value.split("|"))
        if key in {"journal_company", "claimant_name", "payer_name", "payee_name", "buyer_name", "seller_name", "merchant", "taxpayer_name", "principal_name", "agent_name", "split_issuer", "split_receiver", "authorization_company"}:
            return self.alias("单位", value)
        if key in {"taxpayer_id", "buyer_tax_id", "seller_tax_id", "payer_tax_id", "payee_tax_id", "principal_tax_id", "agent_tax_id", "split_issuer_tax", "split_receiver_tax", "split_seller_tax", "authorization_tax_id"}:
            return self.alias("TAX", value)
        if key in {"bank_account", "payer_account", "payee_account", "agent_account"}:
            return self.alias("AC", value)
        if key in {"reference_voucher_no", "accrual_voucher_no", "tax_payment_no", "transaction_no", "receipt_no", "invoice_no", "invoice_code", "original_invoice_no",
                   "original_invoice_code", "order_no", "claim_no", "contract_no", "acceptance_no", "ticket_no", "settlement_origin", "split_invoice", "split_no"}:
            if key in {"transaction_no", "receipt_no"}:
                compact = "".join(unicodedata.normalize("NFKC", value).upper().split())
                if not re.fullmatch(r"[A-Z0-9_/-]{4,100}", compact) or not re.search("[1-9]", compact):
                    return "无效"
            return self.alias("REF", value)
        if key in {"journal_debit", "journal_credit", "tax_paid", "total_amount", "transaction_amount", "net_amount", "tax_amount", "amount", "split_gross", "issuer_share"}:
            return str(money(value))
        if key in {"journal_date", "issued_on", "occurred_on", "transaction_on", "business_date", "acceptance_on", "split_date", "valid_from", "valid_until"}:
            return shifted(value)
        if key == "tax_period":
            return "至".join(shifted(part) if len(part)==10 else shifted(part+"-01")[:7] for part in value.split("至"))
        if key == "tax_rate":
            normalized = unicodedata.normalize("NFKC", value).strip()
            if re.fullmatch(r"\d{1,3}(?:\.\d{1,8})?%?", normalized):
                rate = Decimal(normalized.rstrip("%"))
                if rate <= (100 if normalized.endswith("%") else 1):
                    return normalized
            return "无效税率"
        if key == "settlement_line":
            return value if re.fullmatch(r"[1-9][0-9]{0,3}", value) else "无效行号"
        if key == "settlement_kind":
            return value if value in {"分次付款", "分次收款", "预付退款", "预收退款", "预付结转", "差额结算"} else "其他"
        if key == "difference_type":
            return value if value in {"本期结算差价", "前期差错", "合同变更"} else "其他"
        if key == "tax_items":
            from app.intake_tax_mixed import _KINDS, _LATE
            rows=json.loads(value)
            if not isinstance(rows,list) or not 2 <= len(rows) <= 50:
                return "无效税款明细"
            return json.dumps([dict(tax_type=r['tax_type'] if r['tax_type'] in (*_KINDS,_LATE) else '其他',
                period=self.value('tax_period',r['period']),amount=f"{money(r['amount']):.2f}",
                origin_no=self.alias('REF',r['origin_no'])) for r in rows],ensure_ascii=False,separators=(',',':'))
        if key in {'split_units','receiver_units'}:
            return value if re.fullmatch(r'\d{1,12}(?:\.\d{1,6})?',value) else '无效权重'
        controlled = {
            'split_purpose': {'办公电费','办公水费','办公物业费','办公软件订阅'},
            'split_basis': {'面积','实际用量','用量','人数','受益比例','表计读数'},
            'split_approval': {'通过','已通过','审批通过'}, 'split_status': {'已付款','已结清','未付款','尚未付款'},
            'split_agreed': {'已确认'}, 'authority': {'代领报销款'},
            'tax_includes_late_fee': {'含税收滞纳金'},
        }
        if key in controlled:
            return value if value in controlled[key] else '待核对'
        if key in {'split_warning','tax_review'}:
            return '存在专项核验提示'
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
            except (ValueError, InvalidOperation, OverflowError, KeyError, TypeError):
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
                   bank_account=mask.alias("AC", original.get("bank_account")),
                   bank_name=mask.value("payer_bank", original.get("bank_name")), industry=_industry(profile),
                   accounting_standard=standard, taxpayer_kind=taxpayer if taxpayer in {"small", "general"} else "unknown")
    customers = [dict(name=mask.alias("单位", row.get("name")), tax_number=mask.alias("TAX", row.get("tax_number")),
                      is_active=bool(row.get("is_active", True))) for row in data.get("customers", [])]
    accounts = []
    for row in data["accounts"]:
        original_code = str(row["code"])
        code = original_code if original_code in PUBLIC_ACCOUNT_CODES else mask.alias("CODE", original_code)
        mask.chart_codes[original_code] = code
        name = row["name"] if row["name"] in PUBLIC_ACCOUNT_NAMES else mask.alias("科目", row["name"])
        accounts.append(dict(code=code, name=name, category=row["category"], direction=row["direction"],
                             is_active=bool(row.get("is_active", True))))
    subs = [dict(account_code=mask.chart_code(row["account_code"]), name=mask.detail(row["name"]),
                 code=mask.alias("SCODE", row.get("code") or f'{row["account_code"]}:{index}'),
                 is_active=bool(row.get("is_active",True)),sort_no=int(row.get("sort_no",0)))
            for index,row in enumerate(data.get("sub_accounts", []),1)
            if row["name"] and mask.chart_code(row["account_code"]) != "unmapped"]
    return company, customers, accounts, subs


def entries(lines, mask):
    return sorted((mask.chart_code(row["account_code"]),
                   mask.detail(row.get("sub_account") or ""), money(row["debit"]), money(row["credit"])) for row in lines)


def collect(path, history_context=None):
    if path.stat().st_size > MIGRATION["MAX_ARCHIVE_BYTES"]:
        raise ValueError("超出备份上限")
    payload, _ = MIGRATION["inspect_backup"](path.read_bytes())
    mask = Mask()
    base = build_master(payload, mask)
    history = {row["ref"]: entries(row["entries"], mask) for row in payload["vouchers"]}
    history_hashes, unavailable = defaultdict(set), set()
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
                if source == "attachments" and row.get("voucher_ref") in history:
                    if blob:
                        history_hashes[row['voucher_ref']].add(hashlib.sha256(blob).hexdigest())
                    else:
                        unavailable.add(row['voucher_ref'])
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
                    masked=mask.fields(fields)
                    docs[label] = dict(document_type=detected if detected in TYPES else "unknown",
                                       extracted_fields=masked, dropped_fields=sorted(set(fields)-set(masked)),
                                       warnings=warning_types(warnings,conflict),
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
    if history_context is not None:
        if 'links' not in payload:
            raise ValueError('历史上下文缺少关系表，不能评价核销')
        customer_names={row['ref']:mask.alias('单位',row.get('name')) for row in payload.get('customers',[])}
        public_terms=TERMS|{'计提','应交','税款','结转','增值税','企业所得税','个人所得税','印花税','城市维护建设税','教育费附加','地方教育费附加','税收滞纳金'}
        history_context.update(document_hashes={label:digest.hex() for digest,label in seen.items() if isinstance(digest,bytes)},
            vouchers=[dict(ref=mask.alias('VR',row['ref']),group=references.get(row['ref']),
                voucher_no=mask.alias('REF',row.get('voucher_no')),date=shifted(row['voucher_date']),status=row.get('status'),
                note=' '.join(sorted(term for term in public_terms if term in str(row.get('note','')))),
                customer_name=customer_names.get(row.get('customer_ref')),
                hashes=sorted(history_hashes[row['ref']]),hashes_complete=row['ref'] not in unavailable,
                entries=[dict(line_no=line.get('line_no',n),account_code=mask.chart_code(line['account_code']),
                    sub_account=mask.detail(line.get('sub_account') or ''),debit=str(money(line['debit'])),credit=str(money(line['credit'])),
                    summary=' '.join(sorted(term for term in public_terms if term in str(line.get('summary','')))))
                    for n,line in enumerate(row['entries'],1)]) for row in payload['vouchers']],
            links=[dict(source=mask.alias('VR',r['source_ref']),target=mask.alias('VR',r['target_ref']),relation_type=r['relation_type'])
                   for r in payload['links']])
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
        for sub in subs:
            if sub["account_code"] in chart:
                values={k:v for k,v in sub.items() if k!='account_code'}
                db.add(models.SubAccount(tenant_id=1, account_id=chart[sub["account_code"]].id, **values))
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


def draft_integrity(db):
    """只检查实际保存的草稿字段，不用历史答案补字段或决定是否完整。"""
    rows=[]
    for voucher in db.query(models.Voucher).filter(models.Voucher.status=='draft').order_by(models.Voucher.id):
        sources=db.query(IntakeDocument).filter(IntakeDocument.voucher_id==voucher.id).all()
        checks=dict(summary=bool(voucher.note.strip()) and all(e.summary.strip() for e in voucher.entries),
            date=bool(voucher.voucher_date), accounts=bool(voucher.entries), details=True,
            debit_credit=len(voucher.entries)>=2 and all((e.debit>0 and e.credit==0) or (e.credit>0 and e.debit==0) for e in voucher.entries),
            balanced=sum((e.debit for e in voucher.entries),Decimal(0))==sum((e.credit for e in voucher.entries),Decimal(0))>0,
            attachments=bool(sources) and len(voucher.attachments)==len(sources),
            counterparty=bool(voucher.customer_id))
        bank_lines=[]
        for entry in voucher.entries:
            account=db.get(models.Account,entry.account_id)
            checks['accounts'] &= bool(account and account.is_active and account.tenant_id==voucher.tenant_id)
            details=db.query(models.SubAccount).filter_by(account_id=entry.account_id,is_active=True).all()
            if details:
                checks['details'] &= entry.sub_account in {row.name for row in details}
            if account and account.name=='银行存款':
                bank_lines.append(entry)
        # 银行收费/结息的交易对方可由已核对的银行明细表示，无需虚建往来单位。
        bank_service=bool(bank_lines) and any(
            (d.extracted_fields.get('bank_kind') or {}).get('value') in {'企业银行收费','活期结息'} for d in sources)
        checks['counterparty'] |= bank_service and all(bool(e.sub_account) for e in bank_lines)
        rows.append(dict(checks=checks,complete=all(checks.values()),source_count=len(sources),line_count=len(voucher.entries),
                         customer_record_present=bool(voucher.customer_id),bank_counterparty=bank_service))
    return rows


def select_prior_ledger(context, docs, labels, target_group):
    """日期来自原件交易日，严格排除本组答案与同原件账务；不使用开票日。"""
    from app.intake_grouping import business_date
    from types import SimpleNamespace
    days=[business_date(SimpleNamespace(extracted_fields=docs[label]['extracted_fields'])) for label in labels]
    days=[day for day in days if day]
    source_hashes={context['document_hashes'].get(label) for label in labels}
    if not days or None in source_hashes:
        return [],dict(reason='缺明确业务日或原件身份，不植入历史账务',excluded={})
    cutoff=min(days).isoformat();selected=[];excluded=Counter()
    for row in context['vouchers']:
        reason=('target' if target_group is not None and row['group']==target_group else
                'shared_source' if source_hashes.intersection(row['hashes']) else
                'not_posted' if row['status']!='posted' else
                'same_day_or_future' if row['date']>=cutoff else
                'incomplete_source' if not row['hashes_complete'] else None)
        if reason:excluded[reason]+=1
        else:selected.append(row)
    return selected,dict(cutoff=cutoff,excluded=dict(excluded))


def prior_ledger_preview(db,folder,docs,labels,target_group,context):
    """缺少历史核销原件快照时仅只读候选，不执行制证、核销或过账。"""
    selected,audit=select_prior_ledger(context,docs,labels,target_group)
    accounts={a.code:a for a in db.query(models.Account)};loaded={};omitted=0
    for row in selected:
        if any(e['account_code'] not in accounts for e in row['entries']):
            omitted+=1;continue
        matches=db.query(models.Customer).filter_by(name=row['customer_name']).all() if row['customer_name'] else []
        voucher=models.Voucher(tenant_id=1,voucher_no=row['voucher_no'],voucher_date=date.fromisoformat(row['date']),
            note=row['note'],status='posted',customer_id=matches[0].id if len(matches)==1 else None,
            total_debit=sum(Decimal(e['debit']) for e in row['entries']),total_credit=sum(Decimal(e['credit']) for e in row['entries']))
        db.add(voucher);db.flush();loaded[row['ref']]=voucher
        for e in row['entries']:
            db.add(models.VoucherEntry(tenant_id=1,voucher_id=voucher.id,account_id=accounts[e['account_code']].id,
                line_no=e['line_no'],summary=e['summary'],sub_account=e['sub_account'],debit=Decimal(e['debit']),credit=Decimal(e['credit'])))
    for link in context['links']:
        if link['source'] in loaded and link['target'] in loaded and link['relation_type'] in {'write_off','reversal','receivable','other'}:
            db.add(models.VoucherLink(tenant_id=1,source_id=loaded[link['source']].id,target_id=loaded[link['target']].id,
                relation_type=link['relation_type'],note=''))
    db.flush()
    ids=load_masked(db,folder,docs,labels)
    from app.intake_perspective import group_perspective
    from app.intake_reconcile import reconcile
    perspective=group_perspective(db,db.query(IntakeDocument).filter(IntakeDocument.id.in_(ids)).order_by(IntakeDocument.id).all())
    by_id=dict(zip(ids,labels));candidates=[];issues=[]
    for row in reconcile(db,1,ids,False):
        proposal=row.get('proposal') or {}
        local=list(dict.fromkeys(row['issues']+proposal.get('missing',[])))
        issues.extend(local)
        candidates.append(dict(documents=[by_id[i] for i in row['document_ids'] if i in by_id],
            action=row['action'],proposal_ready=bool(proposal.get('ready_to_save')),issues=local))
    issues.append('历史核销原件快照及系统关联说明未完整恢复，本模式仅候选预览，不执行自动核销或制证')
    return dict(status='context_preview',relations=dict(count=0,complete=False,strong=0),issues=[],review_points=[],accounts=[],saved_drafts=[],
        exception_details=list(dict.fromkeys(issues)),context=dict(**audit,prior_count=len(loaded),omitted=omitted,preview_only=True),candidates=candidates,
        perspective=dict(blocking=perspective['blocking'],issues=perspective['issues'],documents=[
            {**{k:r[k] for k in ('trade_role','trade_label','cash_direction','cash_label','category','category_label','basis','issues','blocking')},
             'document':by_id[r['document_id']]} for r in perspective['documents']]))


def replay(db, folder, docs, labels, reference):
    ids = load_masked(db, folder, docs, labels)
    from app.intake_relation_candidates import relation_candidates
    links = relation_candidates(db, db.query(IntakeDocument).all(), set(ids))
    result = complete_upload(DocumentSelection(document_ids=ids), db, None)
    status = result["status"]
    output = {"status": status, "relations": dict(count=len(links),
        complete=any(set(c["document_ids"])==set(ids) for c in links),
        strong=sum(c["strength"]=="strong" for c in links))}
    from app.intake_perspective import group_perspective
    perspective=group_perspective(db,db.query(IntakeDocument).filter(IntakeDocument.id.in_(ids)).order_by(IntakeDocument.id).all())
    label_by_id=dict(zip(ids,labels))
    output['perspective']=dict(blocking=perspective['blocking'],issues=perspective['issues'],documents=[
        {**{k:r[k] for k in ('trade_role','trade_label','cash_direction','cash_label','category','category_label','basis','issues','blocking')},
         'document':label_by_id[r['document_id']]} for r in perspective['documents']])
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
    output['exception_details']=list(dict.fromkeys(issues))
    output['saved_drafts']=draft_integrity(db)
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
            output["detail_comparable"] = all(line[0] != "unmapped" for line in reference)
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


def run(path, with_prior_ledger=False):
    history_context={} if with_prior_ledger else None
    master, docs, current, attached, groups, count = collect(path,history_context)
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
                        row.update(prior_ledger_preview(db,Path(tmp),docs,labels,group,history_context) if with_prior_ledger
                                   else replay(db, Path(tmp), docs, labels, reference))
                finally:
                    conn.rollback()
            rows.append(row)
        late = [] if with_prior_ledger else supplements(engine, Path(tmp), docs, groups, rows)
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
        saved=[d for r in selected for d in r['saved_drafts']]
        summary[mode]['saved_completeness']=dict(saved=len(saved),complete=sum(d['complete'] for d in saved),
            missing=Counter(k for d in saved for k,passed in d['checks'].items() if not passed))
        summary[mode]['identity']=dict(blocked=sum(r['perspective']['blocking'] for r in selected),
            roles=Counter(p['trade_role'] for r in selected for p in r['perspective']['documents']),
            cash=Counter(p['cash_direction'] for r in selected for p in r['perspective']['documents']))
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
            "warning_types": doc['warnings'], "dropped_fields": doc['dropped_fields'],
            "categories": {k: v["value"] for k, v in fields.items()
                           if k in CATEGORIES or k in {"description", "item_summary"}},
        }
    summary["supplements"] = dict(cases=len(late), completed=sum(r["after"] == "draft" for r in late),
                                  prior=sum(r["prior_link"] for r in late))
    if with_prior_ledger:
        summary['relation_coverage']=dict(evaluated=False,note='本模式检查历史上下文候选，不以未保存状态评定关联覆盖率')
        summary['prior_ledger_preview']=dict(cases=len(rows),with_prior=sum(bool(r['context']['prior_count']) for r in rows),
            ready_candidates=sum(c['proposal_ready'] for r in rows for c in r['candidates']),saved=0,automatic_settlement_enabled=False,
            note='仅候选，缺历史核销快照/关联说明时不放行自动核销；补件时序未在此模式运行')
    return {"summary": summary, "supplements": late, "cases": rows, "sources": safe_index,
            "evaluation_version":"2", "input_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),
            "context_mode":"prior_ledger_preview" if with_prior_ledger else "new_business",
            "method": ("历史上下文仅只读候选：目标凭证、同原件、未过账、当日/未来记录不植入；缺历史核销原件快照及关系说明，不放行自动核销/制证。" if with_prior_ledger else "默认新业务独立空账套：历史仅供分组和弱标签对照，不反喂角色或场景。")+
            "v2：保留当前账套官方科目编码/名称/类别/方向/启停；自定义名称和非目录编码一致性替换，不重建旧种子。逐组输出角色、资金方向、原件警告和匿名精确例外；完整性仅检查实际保存的草稿。金额统一乘7、日期移28年；保留原始识别的金额/税率警告，不以缩放后四舍五入差额独立重验税率准确率。单张来自多附件凭证时不与整张凭证比对。指标与旧工具存在口径差异，不能将修正评估本身计为产品识别改善。"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--output",type=Path,help="仓库外的私有JSON报告路径，默认与输入同目录")
    parser.add_argument('--with-prior-ledger',action='store_true',help='严格排除本组/同原件/当日未来账务，仅预览先前已过账账务辅助候选，不放行自动核销')
    args=parser.parse_args()
    path = args.backup.resolve()
    root = Path(__file__).resolve().parents[1]
    if path.is_relative_to(root) or not path.is_file():
        parser.error("请提供仓库外的本地私有备份")
    destination = args.output.resolve() if args.output else path.with_name("new-business-report.json")
    if destination == path or destination.is_relative_to(root) or not destination.parent.is_dir():
        parser.error("报告路径须位于仓库外已存在的私有目录，且不能覆盖输入")
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), patch("socket.socket.connect", side_effect=PermissionError):
        result = run(path,args.with_prior_ledger)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=destination.parent, delete=False) as stream:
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
