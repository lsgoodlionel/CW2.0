"""账套内版本化财务模板：批准后仅产生待人工核对的分录建议。"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Boolean, DateTime, Integer, JSON, String, UniqueConstraint, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import models, auth_svc, reports_cn
from .database import Base, get_db
from .intake_account_rules import Evidence, classify
from .intake_models import IntakeDocument
from .intake_feedback import feedback_bundle
from .tenant import TenantMixin, get_current_tenant, tenant_get
from .config import is_saas
from .seed_accounts import ACCOUNTS
from .subaccounts_svc import get_or_create

CW_CHART = {code: (name, category, direction) for code, name, category, direction in ACCOUNTS}
# 模板语义键，按名称/类别绑定现有科目，不迁号或启动补种；企业准则合同负债与小企预收分开。
CW_CHART["2205"]=("合同负债","liability","credit")


class PresetChart:
    """把系统模板的语义科目与本账套唯一的一级、明细档案对应。"""
    def __init__(self, db, lock=False):
        tenant = _tenant()
        query = select(models.Account).where(models.Account.tenant_id == tenant).order_by(models.Account.code)
        accounts = list(db.scalars(query.with_for_update() if lock else query))
        self.codes = {account.code for account in accounts}
        self.by_name_category = {}
        for account in accounts:
            self.by_name_category.setdefault((account.name, account.category), []).append(account)
        self.details = {}
        for sub in db.scalars(select(models.SubAccount).where(models.SubAccount.tenant_id == tenant)):
            self.details.setdefault((sub.account_id, sub.name), []).append(sub)

    def parent(self, code):
        if code not in CW_CHART:
            return None, "未知模板科目"
        expected, category, direction = CW_CHART[code]
        names = tuple({n for (n, c), key in reports_cn._REPORT_KEYS.items() if c == category and key == code} | {expected})
        candidates = [p for n in names for p in self.by_name_category.get((n, category), ())]
        if len(candidates) > 1:
            return None, "同名同类父科目不唯一"
        if not candidates:
            return None, "同码科目含义不同" if code in self.codes else "缺少匹配父科目"
        parent = candidates[0]
        if not parent.is_active:
            return parent, "父科目已停用"
        if parent.direction != direction:
            return parent, "父科目余额方向不兼容"
        return parent, ""

    def resolve(self, lines, *, settlement_account=None, allow_missing_details=False):
        mapped, problems = [], []
        for line in lines:
            canonical = line["account_code"]
            if canonical in {'1002','1012'} and settlement_account is not None:
                if (settlement_account.tenant_id != _tenant() or not settlement_account.is_active
                        or settlement_account.category != 'asset'):
                    problems.append('实际结算科目不属于本企业启用资产科目')
                mapped.append(dict(line, template_code=canonical, account_code=settlement_account.code))
                continue
            parent, reason = self.parent(canonical)
            mapped.append(dict(line, template_code=canonical, account_code=parent.code if parent and not reason else ""))
            if reason:
                problems.append(f"{canonical} {reason}")
            elif detail := line.get("sub_account_name"):
                rows = self.details.get((parent.id, detail), [])
                if (not rows and not allow_missing_details) or len(rows) > 1 or (rows and not rows[0].is_active):
                    status = "缺失" if not rows else "重名" if len(rows) > 1 else "已停用"
                    problems.append(f"{parent.code} 明细 {detail} {status}")
        return mapped, problems


@dataclass
class MatchedPreset:
    code: str
    name: str
    pack_version: str
    standard: str
    signal: str
    rationale: str
    auto_apply: bool
    lines: list


from .financial_references import references, account_catalog, industry_account_pack, references_for_preset

router = APIRouter(prefix="/api/financial-rules", tags=["financial-rules"])
SIGNALS = {"支付可退押金", "收取可退押金", "员工归还备用金", "采购预付", "办公用品暂估", "审计服务", "财务代理", "公务用车", "业务招待", "银行账户管理费", "银行手续费", "银行利息", "服务器租赁", "车辆租赁", "通讯服务", "车辆燃油", "技术服务", "办公租赁", "软件服务", "办公用品", "物业服务", "办公电费", "办公水费", "差旅服务", "办公维修", "广告推广", "销售运输", "借款利息", "生产材料", "库存商品采购", "股东出资", "短期借款到账", "短期借款归还", "客户回款", "供应商付款", "工资发放", "税费缴纳", "备用金借支", "报销款支付"}
ALIPAY_CONTEXTS = {
    "支付宝订阅分月收入": ("seller", "service_fulfilled"),
    "支付宝手续费": ("neutral", "payment_transaction_confirmed"),
    "支付宝手续费退回": ("neutral", "payment_transaction_confirmed"),
    "支付宝利息": ("neutral", "payment_transaction_confirmed"),
    "支付宝销售": ("seller", "service_fulfilled"),
    "支付宝订阅预收": ("seller", "payment_confirmed"),
    "支付宝开票预收": ("seller", "invoice_only"),
    "支付宝退款": ("neutral", "payment_transaction_confirmed"),
    "支付宝预收退款": ("neutral", "payment_transaction_confirmed"),
}
SIGNALS |= ALIPAY_CONTEXTS.keys()
EVENTS = {"payment_transaction_confirmed","invoice_only", "payment_confirmed", "unpaid", "reimbursement", "service_fulfilled", "advance_fulfilled", "bank_interest_received", "inventory_received_paid", "inventory_received_unpaid", "bank_transaction_confirmed"}
ROLES = {"buyer", "seller", "neutral"}
NEUTRAL_SIGNALS = {"支付可退押金", "收取可退押金", "员工归还备用金", "银行账户管理费", "银行手续费", "银行利息", "股东出资", "短期借款到账", "短期借款归还", "客户回款", "供应商付款", "工资发放", "税费缴纳", "备用金借支", "报销款支付", "交易收款待核", "交易付款待核"}
SIGNALS |= NEUTRAL_SIGNALS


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
    """系统级版本化规则目录；只有 auto_apply 且条件唯一的规则参与建议。"""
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
    standard: Mapped[str] = mapped_column(String(30), default="small", nullable=False)
    industries: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    pack_version: Mapped[str] = mapped_column(String(30), default="2026.12.1", nullable=False)
    auto_apply: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class FinancialAccountPreset(Base):
    """发行版的准则科目原始目录，独立于租户实际科目表。"""
    __tablename__ = "financial_account_presets"
    __table_args__ = (UniqueConstraint("standard", "code", name="uq_financial_account_preset"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    standard: Mapped[str] = mapped_column(String(30), nullable=False)
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    category: Mapped[str] = mapped_column(String(30), nullable=False)
    source_url: Mapped[str] = mapped_column(String(500), nullable=False)
    source_year: Mapped[int] = mapped_column(Integer, nullable=False)
    catalog_version: Mapped[str] = mapped_column(String(40), nullable=False)


class FinancialRulePresetOverride(Base, TenantMixin):
    """账套可停用系统规则；修改口径应新建本账套规则版本。"""
    __tablename__ = "financial_rule_preset_overrides"
    __table_args__ = (UniqueConstraint("tenant_id", "preset_code", name="uq_financial_preset_override"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    preset_code: Mapped[str] = mapped_column(String(60), nullable=False)
    disabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class TemplateLine(BaseModel):
    side: Literal["debit", "credit"]
    account_code: str = Field(min_length=4, max_length=20)
    amount_basis: Literal["net", "tax", "gross", "manual"] = "manual"
    sub_account_name: str = Field(default="", max_length=100)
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
    if alipay_context := ALIPAY_CONTEXTS.get(payload.signal):
        if (payload.role, payload.event) != alipay_context:
            raise HTTPException(422, "支付宝业务标签须使用对应的角色及业务事件")
    elif payload.event == "payment_transaction_confirmed":
        raise HTTPException(422, "该业务标签不适用支付宝资金核实事件")
    elif payload.role == "seller" and payload.event not in {"service_fulfilled", "advance_fulfilled"}:
        raise HTTPException(422, "销售方仅可在已履约场景设模板")
    elif payload.role == "neutral" and not (
            (payload.signal, payload.event) == ("银行利息", "bank_interest_received")
            or (payload.signal in NEUTRAL_SIGNALS and payload.event == "bank_transaction_confirmed")):
        raise HTTPException(422, "中性角色仅可用于已核实的银行/支付渠道资金往来")
    if {line.side for line in payload.lines} != {"debit", "credit"}:
        raise HTTPException(422, "模板须同时有借方和贷方")
    codes = {line.account_code for line in payload.lines}
    accounts = db.scalars(select(models.Account).where(models.Account.tenant_id == _tenant(), models.Account.code.in_(codes), models.Account.is_active.is_(True))).all()
    if {account.code for account in accounts} != codes:
        raise HTTPException(422, "模板包含非本账套启用科目")
    account_by_code = {account.code: account.id for account in accounts}
    for line in payload.lines:
        if line.sub_account_name and db.scalar(select(models.SubAccount.id).where(
                models.SubAccount.tenant_id == _tenant(),
                models.SubAccount.account_id == account_by_code[line.account_code],
                models.SubAccount.name == line.sub_account_name,
                models.SubAccount.is_active.is_(True)).limit(1)) is None:
            raise HTTPException(422, "模板明细科目不属于启用的一级科目")


@router.get("", dependencies=[Depends(_admin)])
def list_rules(db: Session = Depends(get_db)):
    return [_out(row) for row in db.scalars(select(FinancialRule).where(FinancialRule.tenant_id == _tenant()).order_by(FinancialRule.name, FinancialRule.version.desc())).all()]


@router.get("/presets", dependencies=[Depends(_admin)])
def list_presets(db: Session = Depends(get_db)):
    """仅供管理员挑选、编辑后另存为本账套草稿；不表示财务批准。"""
    chart = PresetChart(db)
    return [dict({key: getattr(row, key) for key in (
        "code", "name", "signal", "role", "event", "lines", "rationale",
        "required_evidence", "source_note", "standard", "industries", "pack_version", "auto_apply")},
        lines=chart.resolve(row.lines)[0], references=references_for_preset(row.standard, row.signal, row.lines))
        for row in db.scalars(select(FinancialRulePreset).order_by(FinancialRulePreset.code)).all()]


@router.get("/references", dependencies=[Depends(_admin)])
def list_references():
    """官方 PDF 分类索引；文档内容与哈希固定在当前发行版。"""
    return references()


@router.get("/legal-library", dependencies=[Depends(_admin)])
def legal_library():
    from .legal_library import library
    return library()


@router.get("/legal-library/export", dependencies=[Depends(_admin)])
def export_legal_library(format: Literal['json', 'csv'] = 'json'):
    import json
    from fastapi.responses import Response
    from .legal_library import library
    data = library()
    if format == 'csv':
        import csv
        from io import StringIO
        output = StringIO()
        writer = csv.writer(output)
        standard_labels = {'small': '小企业会计准则', 'enterprise': '企业会计准则', 'common': '通用（含税务）'}
        def archive_label(doc):
            if doc['archive']:
                return doc['archive']['kind']
            return '技术标识，无需法规原文' if doc.get('archive_resolution') else '待留存'
        def usage_method(usage):
            return usage.get('method', '') + ''.join(
                f"\n{t['path']}：输入 {t['inputs']}；步骤 {t['decision']}；输出 {t['outputs']}；入口 {t['screen']}。"
                for t in usage.get('implementation_trace', []))
        writer.writerow(['目录版本', '层级', '机关', '文件', '准则范围', '地域', '文件状态', '官方地址',
                         '算法/规则', '具体条文', '系统使用方法', '边界及待核事项', '实现模块', '原文留存', 'PDF SHA-256'])
        for doc in data['documents']:
            for usage in doc['usages'] or [{}]:
                row = [data['version'], doc['level'], doc['authority'], doc['title'],
                       '/'.join(standard_labels[s] for s in doc['standards']), doc['jurisdiction'], doc['status'], doc['url'],
                       usage.get('title', doc['trace_status']), usage.get('clause', '待逐条核验'),
                       usage_method(usage), usage.get('boundary', doc['verification']),
                       '/'.join(usage.get('paths', [])), archive_label(doc),
                       (doc['archive'] or {}).get('sha256', '')]
                writer.writerow(["'"+str(v) if str(v).startswith(('=', '+', '-', '@')) else v for v in row])
        by_id = {d['id']: d for d in data['documents']}
        for preset in data.get('presets', []):
            for ref in preset['references']:
                doc = by_id[ref['document_id']]
                row = [data['version'], doc['level'], doc['authority'], doc['title'],
                       standard_labels[preset['standard']], doc['jurisdiction'], doc['status'], doc['url'],
                       preset['name']+' ('+preset['code']+')', ref['label']+(f" 第{ref['page']}页" if ref['page'] else ''),
                       preset['rationale'], preset['required_evidence']+' '+preset['boundary'],
                       'seed_financial_rules.py', archive_label(doc),
                       (doc['archive'] or {}).get('sha256', '')]
                writer.writerow(["'"+str(v) if str(v).startswith(('=', '+', '-', '@')) else v for v in row])
        return Response(('\ufeff'+output.getvalue()).encode('utf-8'), media_type='text/csv; charset=utf-8',
                        headers={'Content-Disposition': 'attachment; filename="cw-legal-audit.csv"'})
    return Response(json.dumps(data, ensure_ascii=False, indent=2),
                    media_type='application/json',
                    headers={'Content-Disposition': 'attachment; filename="cw-legal-audit.json"'})


@router.get("/standard-accounts", dependencies=[Depends(_admin)])
def compare_standard_accounts(standard: Literal["small", "enterprise"] | None = None,
                              db: Session = Depends(get_db)):
    """按企业准则对照科目目录；只读，历史凭证与报表均不自动改写。"""
    tenant_id = _tenant()
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant_id).limit(1))
    chosen = standard or _standard(company) or "small"
    catalog = account_catalog(chosen)
    from .account_migration_policy import policy
    from .account_migration import preview as migration_preview
    migration_plan = migration_preview(db, tenant_id) if chosen == _standard(company) else None
    actions = {r['code']: r for r in migration_plan['rows']} if migration_plan else {}
    current_rows = db.scalars(select(models.Account).where(models.Account.tenant_id == tenant_id)).all()
    by_code = {row.code: row for row in current_rows}
    by_name = {row.name: row for row in current_rows}
    usage = dict(db.execute(select(models.VoucherEntry.account_id, func.count(models.VoucherEntry.id))
                            .where(models.VoucherEntry.tenant_id == tenant_id)
                            .group_by(models.VoucherEntry.account_id)).all())
    result = []
    blockers = 0
    for source in catalog["accounts"]:
        row = by_code.get(source["code"])
        same_name = by_name.get(source["name"])
        expected = policy(source)
        status = ("类别或方向待核" if row and row.name == source["name"] and
                  (row.category,row.direction)!=(expected['category'],expected['direction']) else
                  "一致" if row and row.name == source["name"] else
                  "同码异名" if row else "同名异码" if same_name else "尚未设置")
        affected = usage.get(row.id, 0) if row else 0
        action = actions.get(source['code'])
        blocked = False if status == '一致' else bool(action['blocked']) if action else bool(status in {'同码异名','类别或方向待核'} and affected)
        if blocked:
            blockers += 1
        result.append({**source, "current_name": row.name if row else None,
                       "current_code_by_name": same_name.code if same_name else None,
                       "voucher_entry_count": affected, "status": status,
                       "migration_blocker": blocked,
                       "migration_action": 'none' if status == '一致' else 'review' if blocked else action['action'] if action else 'none',
                       "migration_reason": action['reason'] if action else '目录浏览；调整时以企业信息中的执行准则重新预览'})
    source_codes = {row["code"] for row in catalog["accounts"]}
    unmapped = [{"code": row.code, "name": row.name,
                 "voucher_entry_count": usage.get(row.id, 0)}
                for row in current_rows if row.code not in source_codes]
    return {"standard": chosen, "source_title": catalog["source_title"],
            "source_url": catalog["source_url"], "catalog_status": catalog["catalog_status"],
            "document_id": "small_appendix" if chosen == "small" else None,
            "migration": {"mode": "只读预览", "blocking_code_collisions": blockers,
                          "voucher_entry_count": sum(usage.values()),
                          "unmapped_legacy_accounts": unmapped,
                          "report_status": "现有报表使用 CW 旧科目映射；准则切换后须逐项核对报表口径"},
            "accounts": result}


@router.get("/account-pack", dependencies=[Depends(_admin)])
def account_pack(standard: Literal["small", "enterprise"],
                 industry: Literal["general", "technology", "manufacturing", "trade", "service",
                                   "hospitality", "logistics", "finance", "insurance", "construction", "agriculture", "energy", "leasing"] = "general"):
    """按行业提供可筛选的官方科目候选集；不变更账套。"""
    pack = industry_account_pack(standard, industry)
    return {"standard": standard, **pack, "mode": "建议目录；实际业务、适用准则和报表口径需核定"}


def _standard(company: models.CompanyInfo | None) -> str | None:
    return {"小企业会计准则": "small", "企业会计准则": "enterprise"}.get(
        company.accounting_standard if company else "")


PACK_VERSION = "2026.12.15-saas-monthly-1"
INDUSTRIES = {
    "technology": ("科技信息", ("软件", "信息技术", "科技", "互联网")),
    "manufacturing": ("制造", ("制造", "工业")),
    "trade": ("商贸", ("贸易", "批发", "零售", "电商", "商贸", "电子商务")),
    "construction": ("建筑施工", ("建筑", "施工", "土木工程")),
    "agriculture": ("农林牧渔", ("农业", "林业", "牧业", "渔业", "种植", "养殖", "农林牧渔")),
    "logistics": ("物流运输", ("物流", "运输", "仓储", "邮政", "快递")),
    "hospitality": ("住宿餐饮", ("餐饮", "住宿", "酒店", "宾馆")),
    "energy": ("能源", ("能源", "石油开采", "油气", "电力", "燃气")),
    "leasing": ("租赁", ("租赁",)),
    "insurance": ("保险", ("保险",)),
    "finance": ("金融", ("金融", "银行", "证券")),
    "service": ("商务服务", ()),
    "general": ("通用", ()),
}


def _industry(company: models.CompanyInfo | None) -> str:
    name = "".join(((company.industry or "") if company else "").lower().split()).replace("、", "")
    if name in INDUSTRIES:
        return name
    matches = [slug for slug, (label, words) in INDUSTRIES.items()
               if name == label or any(word in name for word in words)]
    if matches:
        return matches[0] if len(matches) == 1 else "general"
    if "技术" in name or "信息" in name:
        return "technology"
    if "生产" in name:
        return "manufacturing"
    return "service" if "服务" in name or "咨询" in name else "general"


# CW 业务明细建议。字典键指向 CW 标准名称，实际安装以本账套的名称、类别及方向核对。
DETAIL_PACKS = {
    "general": {
        "6001": "商品销售收入 服务收入",
        "6051": "材料销售收入 租赁收入",
        "6401": "商品销售成本 劳务成本", "6402": "材料销售成本 租赁成本",
        "1601": "房屋及建筑物 机器设备 办公设备 电子设备 运输工具",
        "1602": "房屋及建筑物 机器设备 办公设备 电子设备 运输工具",
        "1701": "软件著作权 专利权 商标权", "1703": "软件著作权 专利权 商标权",
        "2211": "工资 职工福利费 社会保险费 住房公积金 工会经费 职工教育经费",
        "5301": "费用化支出 资本化支出",
        "6601": "广告宣传费 运输费 展览费 差旅费 工资 职工福利费",
        "6602": "办公费 邮电通讯费 差旅费 租赁费 水电费 车辆费用 业务招待费 审计费 咨询费 "
                "工资 职工福利费 社会保险费 住房公积金 工会经费 职工教育经费 研发费用 折旧费 无形资产摊销",
        "6603": "银行手续费 利息支出 利息收入 汇兑损益",
    },
    "manufacturing": {"5001": "直接材料 直接人工 燃料和动力 制造费用",
                      "5101": "车间折旧费 车间水电费 车间管理人员薪酬"},
    "trade": {"1405": "外购商品", "6601": "广告宣传费 展览费 包装费", "6001": "商品销售收入"},
    "construction": {"1403": "工程材料", "6001": "工程收入", "6401": "工程成本"},
    "agriculture": {"1403": "种苗 肥料 饲料", "5001": "种植成本 养殖成本", "1405": "农产品"},
    "hospitality": {"1403": "餐饮原料", "6001": "住宿收入 餐饮收入", "6401": "客房成本 餐饮成本"},
    "logistics": {"6001": "运输收入 仓储收入", "6401": "运输成本 仓储成本"},
    "leasing": {"6001": "经营租赁收入", "6401": "经营租赁成本"},
    "energy": {"1403": "燃料 备品备件", "5001": "直接人工 燃料和动力"},
    "technology": {"5301": "费用化支出 资本化支出", "6602": "软件服务费"},
    "service": {"5201": "直接人工 外包服务费", "6001": "服务收入"},
}


def _detail_plan(db, lock=False):
    tenant = _tenant()
    query = select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant)
    company = db.scalar(query.with_for_update() if lock else query)
    industry = _industry(company)
    rows = []
    needed = {}
    for group in dict.fromkeys(("general", industry)):
        details = dict(DETAIL_PACKS.get(group, {}))
        if group == "general":
            details["6711"] = "税收滞纳金"
            details["2221"] = "应交企业所得税 应交个人所得税 应交印花税 应交城市维护建设税 应交教育费附加 应交地方教育费附加 应交消费税 应交房产税 应交城镇土地使用税 应交车船税 应交资源税 应交土地增值税 应交契税 应交环境保护税"
            if company and company.taxpayer_kind == "small":
                details["2221"] += " 应交增值税"
            if company and company.taxpayer_kind == "general":
                details["2221"] += " 应交增值税（进项税额） 应交增值税（销项税额） 应交增值税（进项税额转出） 待认证进项税额 待抵扣进项税额 待转销项税额 简易计税 预交增值税 未交增值税"
        for code, names in details.items():
            for name in names.split():
                needed[code, name] = "通用明细" if group == "general" else "行业明细"
    # 含尚缺明细的规则，排除本账套停用和已覆盖项。按科目与明细去重。
    for rule in list_rule_packs(db)["rules"]:
        if rule["disabled"] or rule["overridden"]:
            continue
        for line in rule["lines"]:
            if line.get("sub_account_name"):
                needed[line["template_code"], line["sub_account_name"]] = "规则必需"
    chart = PresetChart(db, lock)
    for (code, name), source in sorted(needed.items()):
        expected = CW_CHART[code][0]
        parent, status = chart.parent(code)
        if not status:
            details = chart.details.get((parent.id, name), [])
            status = ("可补齐" if not details else "明细重名" if len(details) > 1 else
                      "已设置" if details[0].is_active else "已停用")
        rows.append(dict(parent_id=parent.id if parent else None, code=parent.code if parent else code,
                         template_code=code, source=source, parent=parent.name if parent else expected,
                         name=name, status=status))
    return dict(version=PACK_VERSION, tenant=tenant, industry=industry, industry_label=INDUSTRIES[industry][0],
                standard=_standard(company), rows=rows)


@router.get("/detail-pack", dependencies=[Depends(_admin)])
def detail_preview(db: Session = Depends(get_db)):
    return _detail_plan(db)


@router.post("/detail-pack", dependencies=[Depends(_admin)])
def install_details(preview: dict, db: Session = Depends(get_db)):
    plan = _detail_plan(db, lock=True)
    if not plan["standard"] or plan != preview:
        raise HTTPException(409, "企业资料或科目已变化，请核对执行准则并重新预览")
    for row in plan["rows"]:
        if row["status"] == "可补齐":
            get_or_create(db, row["parent_id"], row["name"])
    db.commit()
    return _detail_plan(db)


def match_system_preset(db: Session, evidence: Evidence,
                        company: models.CompanyInfo | None = None, *,
                        settlement_account=None, allow_missing_details=False) -> MatchedPreset | None:
    """只有条件唯一、科目可用的适配包才形成建议；账套规则始终优先。"""
    if evidence.blocked or len(evidence.signals) != 1 or evidence.role not in ROLES:
        return None
    tenant_id = _tenant()
    company = company or db.scalar(select(models.CompanyInfo).where(
        models.CompanyInfo.tenant_id == tenant_id).limit(1))
    standard = _standard(company)
    from .financial_automation import matching_missing
    if not standard or matching_missing(company, evidence.role):
        return None
    approved = db.scalar(select(FinancialRule.id).where(
        FinancialRule.tenant_id == tenant_id,
        FinancialRule.status == "approved", FinancialRule.role == evidence.role,
        FinancialRule.event == evidence.event,
        FinancialRule.signal == evidence.signals[0]).limit(1))
    if approved is not None:
        return None
    disabled = set(db.scalars(select(FinancialRulePresetOverride.preset_code).where(
        FinancialRulePresetOverride.tenant_id == tenant_id,
        FinancialRulePresetOverride.disabled.is_(True))).all())
    rows = db.scalars(select(FinancialRulePreset).where(
        FinancialRulePreset.auto_apply.is_(True), FinancialRulePreset.standard == standard,
        FinancialRulePreset.signal == evidence.signals[0],
        FinancialRulePreset.role == evidence.role,
        FinancialRulePreset.event == evidence.event)).all()
    industry = _industry(company)
    rows = [row for row in rows if row.code not in disabled
            and (not row.industries or industry in row.industries)]
    if len(rows) != 1:
        return None
    preset = rows[0]
    lines, problems = PresetChart(db).resolve(preset.lines, settlement_account=settlement_account,
                                             allow_missing_details=allow_missing_details)
    if problems:
        return None
    return MatchedPreset(preset.code, preset.name, preset.pack_version, preset.standard,
                         preset.signal, preset.rationale, preset.auto_apply, lines)


def system_pack_disabled(db: Session, evidence: Evidence) -> bool:
    """停用系统规则时不能再由旧内置候选或模型悄悄给出同条件结论。"""
    if len(evidence.signals) != 1:
        return False
    company = db.scalar(select(models.CompanyInfo).where(
        models.CompanyInfo.tenant_id == _tenant()).limit(1))
    standard = _standard(company)
    if not standard:
        return False
    disabled = db.scalars(select(FinancialRulePreset).join(
        FinancialRulePresetOverride, FinancialRulePreset.code == FinancialRulePresetOverride.preset_code).where(
        FinancialRulePresetOverride.tenant_id == _tenant(),
        FinancialRulePresetOverride.disabled.is_(True),
        FinancialRulePreset.standard == standard,
        FinancialRulePreset.signal == evidence.signals[0],
        FinancialRulePreset.role == evidence.role,
        FinancialRulePreset.event == evidence.event))
    return any(not row.industries or _industry(company) in row.industries for row in disabled)


@router.get("/packs", dependencies=[Depends(_admin)])
def list_rule_packs(db: Session = Depends(get_db)):
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == _tenant()).limit(1))
    standard, industry = _standard(company), _industry(company)
    disabled = set(db.scalars(select(FinancialRulePresetOverride.preset_code).where(
        FinancialRulePresetOverride.tenant_id == _tenant(),
        FinancialRulePresetOverride.disabled.is_(True))).all())
    rows = db.scalars(select(FinancialRulePreset).where(
        FinancialRulePreset.auto_apply.is_(True),
        FinancialRulePreset.standard == standard).order_by(FinancialRulePreset.code)).all() if standard else []
    from collections import Counter

    rows = [row for row in rows if not row.industries or industry in row.industries]
    chart = PresetChart(db)

    def condition(rule):
        return rule.role, rule.event, rule.signal

    counts = Counter(condition(row) for row in rows if row.code not in disabled)
    approved = {condition(r): r for r in db.scalars(select(FinancialRule).where(
        FinancialRule.tenant_id == _tenant(), FinancialRule.status == "approved"))}

    def availability(row):
        from .financial_automation import matching_basis, matching_missing
        reasons = []
        override = approved.get(condition(row))
        if override:
            reasons.append("同条件已有账套批准版本")
            if override.company_tax_id != company.tax_number.strip().upper():
                reasons.append("账套批准版本税号已变化，请重新核定")
        if row.code in disabled:
            reasons.append("本账套已停用")
        if counts[condition(row)] > 1:
            reasons.append("多个启用模板条件相同")
        lines, issues = chart.resolve(row.lines)
        reasons.extend(issues)
        reasons.extend('企业资料待补：'+r['label'] for r in matching_missing(company, row.role))
        state = ('blocked' if override and override.company_tax_id != company.tax_number.strip().upper() else
                 'overridden' if override else 'disabled' if row.code in disabled else
                 'enabled' if not reasons else
                 'pending_details' if all(' 明细 ' in r and r.endswith(' 缺失') for r in reasons) else 'blocked')
        return dict(lines=lines, usable=not reasons, unavailable_reasons=list(dict.fromkeys(reasons)),
                    activation_state=state, matching_basis=matching_basis(company, INDUSTRIES[industry][0]),
                    overridden=bool(override), override_name=override.name if override else None,
                    override_id=override.id if override else None, override_version=override.version if override else None)

    return {"standard": standard, "industry": industry, "industry_label": INDUSTRIES[industry][0],
            "pack_version": PACK_VERSION, "rules": [
                {"code": row.code, "name": row.name, "signal": row.signal,
                 "role": row.role, "event": row.event, "lines": row.lines,
                 "rationale": row.rationale,
                 "required_evidence": row.required_evidence,
                 "source_note": row.source_note,
                 "references": references_for_preset(row.standard, row.signal, row.lines),
                 "standard": row.standard, "industries": row.industries, "pack_version": row.pack_version,
                 "disabled": row.code in disabled, **availability(row)}
                for row in rows]}


@router.get("/coverage", dependencies=[Depends(_admin)])
def account_rule_coverage(db: Session = Depends(get_db)):
    """展示当前账套全部一级/二级科目和可用系统候选覆盖；不伪造通用分录。"""
    pack = list_rule_packs(db)
    accounts = db.scalars(select(models.Account).where(
        models.Account.tenant_id == _tenant()).order_by(models.Account.code)).all()
    subs = db.scalars(select(models.SubAccount).where(
        models.SubAccount.tenant_id == _tenant()).order_by(models.SubAccount.code)).all()
    # Match named details only inside their own parent. Parent-only entries do not cover every child.
    from collections import defaultdict
    from .financial_automation import account_policy
    references = defaultdict(set)
    usable = defaultdict(set)
    for rule in pack["rules"]:
        for line in rule["lines"]:
            code, name = line["account_code"], line.get("sub_account_name") or ""
            keys = [(code, None), (code, name)]
            for key in keys:
                references[key].add(rule["code"])
                if rule["usable"]:
                    usable[key].add(rule["code"])
    referenced = {code for (code, name), rules in usable.items() if name is None and rules}
    by_account: dict[int, list] = {}
    codes = {account.id: account.code for account in accounts}
    by_id = {account.id: account for account in accounts}
    for sub in subs:
        key = codes.get(sub.account_id), sub.name
        by_account.setdefault(sub.account_id, []).append({"code": sub.code, "name": sub.name,
            "active": sub.is_active, "rule_count": len(references[key]), "usable_count": len(usable[key]),
            "policy": account_policy(by_id[sub.account_id], sub)})
    return {"account_count": len(accounts), "subaccount_count": len(subs),
            "policy_covered_count": len(accounts), "policy_subaccount_count": len(subs),
            "auto_account_count": sum(account.code in referenced for account in accounts),
            "accounts": [{"code": account.code, "name": account.name,
                          "report_key": reports_cn.report_key(account.name, account.category),
                          "active": account.is_active, "auto_candidate": account.code in referenced,
                          "rule_count": len(references[(account.code, None)]),
                          "policy": account_policy(account),
                          "subaccounts": by_account.get(account.id, [])}
                         for account in accounts]}


@router.get('/automation', dependencies=[Depends(_admin)])
def automation_overview(db: Session = Depends(get_db)):
    from .financial_automation import overview
    return overview(db)


class PackSwitchIn(BaseModel):
    disabled: bool


@router.put("/packs/{code}", dependencies=[Depends(_admin)])
def switch_rule_pack(code: str, payload: PackSwitchIn, db: Session = Depends(get_db)):
    preset = db.get(FinancialRulePreset, code)
    if preset is None or not preset.auto_apply:
        raise HTTPException(404, "系统规则不存在")
    row = db.scalar(select(FinancialRulePresetOverride).where(
        FinancialRulePresetOverride.tenant_id == _tenant(),
        FinancialRulePresetOverride.preset_code == code).limit(1))
    if row is None:
        row = FinancialRulePresetOverride(tenant_id=_tenant(), preset_code=code)
        db.add(row)
    row.disabled = payload.disabled
    db.commit()
    return {"code": code, "disabled": row.disabled}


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


def approved_matches(db: Session, evidence: Evidence) -> list[FinancialRule]:
    if evidence.blocked or evidence.role not in ROLES or evidence.event not in EVENTS:
        return []
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == _tenant()).order_by(models.CompanyInfo.id).limit(1))
    if not company or not company.tax_number.strip():
        return []
    return list(db.scalars(select(FinancialRule).where(FinancialRule.tenant_id == _tenant(), FinancialRule.company_tax_id == company.tax_number.strip().upper(), FinancialRule.status == "approved", FinancialRule.role == evidence.role, FinancialRule.event == evidence.event, FinancialRule.signal.in_(evidence.signals)).order_by(FinancialRule.id.desc())).all())


def match_approved(db: Session, evidence: Evidence) -> FinancialRule | None:
    rows = approved_matches(db, evidence)
    return rows[0] if len(rows) == 1 else None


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
    business_context: Literal["未说明", "已经付款", "尚未付款", "费用报销", "采购全额预付未交付", "办公用品本期已领用未付款不抵扣", "单税种已计提并缴清", "管理差旅报销", "公务用车报销", "业务招待报销", "服务已经完成", "预收服务已经完成", "仅开票尚未履约", "银行手续费", "银行利息", "银行利息已入账", "材料已验收且已付款", "材料已验收尚未付款", "商品已验收且已付款", "商品已验收尚未付款", "银行回单业务已核实", "退款或红冲"] = "未说明"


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
    preset = None if rule is not None else match_system_preset(db, evidence, company)
    if rule is None and preset is None:
        return {"matched": False, "signal": evidence.signals[0] if len(evidence.signals) == 1 else None,
                "role": evidence.role, "event": evidence.event,
                "warnings": list(evidence.warnings) + ["没有唯一适配的账套或系统规则，请打开财务规则调整"]}
    chosen = rule or preset
    codes = {line["account_code"] for line in chosen.lines}
    accounts = db.scalars(select(models.Account).where(models.Account.tenant_id == _tenant(), models.Account.code.in_(codes), models.Account.is_active.is_(True))).all()
    account_by_code = {account.code: account for account in accounts}
    if len(account_by_code) != len(codes):
        return {"matched": False, "warnings": ["模板中的科目已停用，请管理员更新规则版本"]}
    return {"matched": True, "source": "tenant" if rule else "system",
            "rule_id": rule.id if rule else None, "preset_code": preset.code if preset else None,
            "name": chosen.name, "version": rule.version if rule else preset.pack_version,
            "signal": evidence.signals[0] if len(evidence.signals) == 1 else None,
            "role": evidence.role, "event": evidence.event,
            "rationale": chosen.rationale,
            "lines": [{**line, "account_id": account_by_code[line["account_code"]].id,
                       "account_name": account_by_code[line["account_code"]].name,
                       "amount": None, "requires_manual_review": True} for line in chosen.lines],
            "warnings": list(evidence.warnings) + ["各行金额、税务和结算证据须人工核对，预览不会创建或过账凭证"]}


class AccountMigrationIn(BaseModel):
    token: str = Field(min_length=64, max_length=64)
    account_ids: list[int] = Field(min_length=1, max_length=500)
    sync_subaccounts: bool = Field(default=True, strict=True)


@router.get('/account-migration', dependencies=[Depends(_admin)])
def account_migration_preview(db: Session = Depends(get_db)):
    from .account_migration import preview
    return preview(db, _tenant())


@router.post('/account-migration', dependencies=[Depends(_admin)])
def account_migration_apply(payload: AccountMigrationIn, db: Session = Depends(get_db)):
    from .account_migration import apply
    return apply(db, _tenant(), payload.token, payload.account_ids, sync_subaccounts=payload.sync_subaccounts)
