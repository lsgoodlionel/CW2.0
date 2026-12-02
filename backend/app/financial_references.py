"""财政部原文索引。页码以本仓库校验过的 PDF 页码为准。"""
from __future__ import annotations

import json
from pathlib import Path

_CATALOG = json.loads((Path(__file__).with_name("financial_references.json")).read_text(encoding="utf-8"))


def references() -> list[dict]:
    return _CATALOG["documents"]


def standard_accounts() -> list[dict]:
    return _CATALOG["small_enterprise_accounts"]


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
    return result
