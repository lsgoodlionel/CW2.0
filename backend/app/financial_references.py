"""财政部原文索引。页码以本仓库校验过的 PDF 页码为准。"""
from __future__ import annotations

import json
from pathlib import Path

_CATALOG = json.loads((Path(__file__).with_name("financial_references.json")).read_text(encoding="utf-8"))
_ENTERPRISE = json.loads((Path(__file__).with_name("enterprise_accounts_2006.json")).read_text(encoding="utf-8"))


def references() -> list[dict]:
    return _CATALOG["documents"]


def standard_accounts() -> list[dict]:
    return _CATALOG["small_enterprise_accounts"]


def account_catalog(standard: str) -> dict:
    """法规目录基线；企业 2006 目录须与后续准则一并核对。"""
    if standard == "small":
        catalog = {"standard": "small", "source_title": "小企业会计准则附录", "source_url":
                next(row["official_url"] for row in references() if row["id"] == "small_appendix"),
                "catalog_status": "财政部附录目录；明细科目依业务设置", "accounts": standard_accounts()}
    elif standard == "enterprise":
        catalog = {**_ENTERPRISE, "standard": "enterprise"}
    else:
        raise ValueError("不支持的会计准则")
    # 基础附录保留原文，实际科目名称叠加已发布的后续修订，不退回营改增前名称。
    catalog["accounts"] = [dict(row, name="税金及附加", original_name=row["name"],
        amendment_source="https://www.mof.gov.cn/zcsjtsgb/gfxwj/201612/t20161203_3583467.htm")
        if row["name"] == "营业税金及附加" else dict(row) for row in catalog["accounts"]]
    catalog['catalog_status'] += '；税金及附加名称已叠加财会〔2016〕22号修订，其他后续专项准则仍须按企业执行情况核对'
    return catalog


_SECTOR_CODES = {
    "finance": {"1003", "1011", "1021", "1031", "1111", "1301", "1302", "1303", "1304", "1311", "1321", "1431", "1441", "2003", "2004", "2011", "2012", "2021", "2111", "2311", "2312", "2313", "2314", "3001", "3002", "3101", "3201", "3202", "4102", "6011", "6021", "6061", "6411", "6421"},
    "insurance": {"1201", "1211", "1212", "1451", "1541", "1821", "2002", "2251", "2261", "2601", "2602", "2611", "2621", "6031", "6201", "6202", "6203", "6501", "6502", "6511", "6521", "6531", "6541", "6542"},
    "construction": {"5401", "5402", "5403"},
    "agriculture": {"1421", "1621", "1622", "1623"},
    "energy": {"1631", "1632", "6604"},
    "leasing": {"1461", "1532", "1611", "6041"},
}


def industry_account_pack(standard: str, industry: str) -> dict:
    """建议启用范围；只是科目目录筛选，不自动增设或迁移科目。"""
    catalog = account_catalog(standard)
    if standard == "small":
        return {"industry": industry, "source": catalog["source_url"], "accounts": catalog["accounts"]}
    selected = _SECTOR_CODES.get(industry, set())
    specialized = set().union(*_SECTOR_CODES.values())
    return {"industry": industry, "source": catalog["source_url"],
            "accounts": [row for row in catalog["accounts"] if row["code"] not in specialized or row["code"] in selected]}


def references_for_preset(standard: str, signal: str, lines: list[dict] | None = None) -> list[dict]:
    """指向与候选业务相关的原文入口，不声称原文直接规定该分录。"""
    if standard == "small":
        from .seed_accounts import ACCOUNTS
        current_names = {code: name for code, name, *_ in ACCOUNTS}
        official_by_name = {row["name"]: row for row in standard_accounts()}
        # CW 历史编号有不同含义，必须按科目名称匹配，不能拿编号直连原文。
        result = []
        for line in lines or []:
            row = official_by_name.get(current_names.get(line["account_code"], ""))
            if row and row["code"] not in {link.get("account_code") for link in result}:
                result.append({"document_id": "small_appendix", "page": row["section_page"],
                               "label": f'{row["code"]} {row["name"]}主要账务处理',
                               "account_code": row["code"]})
        if not result:
            result = [{"document_id": "small_appendix", "page": 1, "label": "科目目录（具体口径待核）"}]
    else:
        result = []  # 企业准则应用指南尚未有经核对的本地完整科目原文。
    if signal in {"技术服务"} and standard == "enterprise":
        result.append({"document_id": "enterprise_revenue", "page": 1, "label": "收入确认原则"})
    if signal in {"税费缴纳", "库存商品采购", "生产材料"}:
        result.append({"document_id": "vat_accounting", "page": 1, "label": "增值税会计处理"})
    if any("研发" in (line.get("sub_account_name") or "") for line in (lines or [])):
        result.extend([
            {"document_id": "rd_finance", "page": 1, "label": "研发项目归集"},
            {"document_id": "rd_guide", "page": 31, "label": "研发费用资本化及摊销"},
        ])
    if signal=='支付宝订阅分月收入':
        result.append(dict(document_id='small_standard' if standard=='small' else 'enterprise_revenue',page=21 if standard=='small' else 6,label='第六十二、六十三条：劳务收入及完工进度，持续服务按月结算' if standard=='small' else '第十一、十二条：时段履约及按进度确认收入，SaaS时间进度按月汇总'))
    if signal.startswith('支付宝'):
        result.append(dict(document_id='accounting_software',page=5,label='第二十一条：授权、核验与可追溯草稿'))
        if signal in {'支付宝销售','支付宝开票预收','支付宝退款'}:
            result.append(dict(document_id='law_d46f4f93c132',page=None,label='2026年第10号第三条（三）6：小规模适用业务/期间，不能套一般纳税人'))
            result.append(dict(document_id='vat_accounting',page=1,label='增值税会计处理；以核实票面净额/税额及实际业务为准'))
        if standard=='enterprise' and signal in {'支付宝销售','支付宝订阅预收','支付宝开票预收','支付宝退款','支付宝预收退款'}:
            result.append(dict(document_id='enterprise_revenue',page=18,label='第四十一条：履约与付款关系，预收不直接确认全部收入'))
    return result
