#!/usr/bin/env python3
"""对授权的本地票样做只读、汇总级识别与科目候选评估。

样本清单保留在仓库外；输出不包含票据原文、公司名称或模型回答。
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.intake_account_rules import classify, model_eligible, rule_candidate, safe_model_signals  # noqa: E402
from app.intake_llm import _allowed_model_accounts, _ask_model  # noqa: E402
from app.intake_models import IntakeDocument  # noqa: E402
from app.intake_service import (  # noqa: E402
    detect_file_type, extract_image_fields, extract_ofd_fields, extract_pdf_fields,
    extract_xml_fields, validation_warnings,
)
from app.llm_settings import _public_gateway  # noqa: E402


def _extract(path: Path) -> dict:
    if not path.is_file() or path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError("样本文件不存在或超过 20 MiB")
    data = path.read_bytes()
    kind = detect_file_type(data)
    if kind == "xml":
        return extract_xml_fields(data)
    if kind == "ofd":
        return extract_ofd_fields(data)
    if kind == "pdf":
        return extract_pdf_fields(path)
    if kind in {"png", "jpeg"}:
        return extract_image_fields(path)
    raise ValueError("不支持的样本类型")


def _account_candidate(sample: dict, fields: dict, model_config: dict | None) -> tuple[str | None, str]:
    document = IntakeDocument(extracted_fields=fields)
    evidence = classify(document, sample.get("company_name", ""),
                        sample.get("company_tax_id", ""), sample.get("business_context", ""))
    if evidence.blocked:
        return None, "blocked"
    allowed = sample.get("allowed_accounts", [])
    allowed_by_code = {item["code"]: item for item in allowed}
    rule = rule_candidate(evidence)
    if rule and rule.account_code in allowed_by_code:
        return rule.account_code, "rule"
    if not model_config or not model_eligible(evidence):
        return None, "manual"
    accounts = [SimpleNamespace(id=item["account_id"], code=item["code"],
                                category=item["category"], direction=item["direction"])
                for item in allowed]
    candidates = [{"account_id": item.id, "code": item.code,
                   "category": item.category, "direction": item.direction}
                  for item in _allowed_model_accounts(accounts, evidence.role, evidence.event)]
    if not candidates:
        return None, "manual"
    answer = _ask_model(model_config["base_url"], model_config["model"], model_config["api_key"],
                        safe_model_signals(evidence),
                        f"role={evidence.role};event={evidence.event}", candidates)
    if not isinstance(answer, dict) or isinstance(answer.get("account_id"), bool):
        return None, "model_abstained"
    selected = next((item for item in candidates if item["account_id"] == answer.get("account_id")), None)
    return (selected["code"] if selected else None), ("model" if selected else "model_abstained")


def evaluate(manifest: Path, model_config: dict | None = None) -> dict:
    samples = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(samples, list) or not samples:
        raise ValueError("样本清单必须是非空 JSON 数组")
    root = manifest.resolve().parent
    result = {"samples": 0, "field_checks": 0, "field_correct": 0,
              "field_metrics": {},
              "sample_types": {}, "financial_gold_reviewed": 0,
              "financial_gold_correct": 0,
              "warnings": 0, "account_labeled": 0, "account_correct": 0,
              "rule": 0, "model": 0, "manual": 0, "blocked": 0,
              "model_abstained": 0, "sample_errors": 0, "model_errors": 0}
    seen = set()
    result["duplicates"] = 0
    reviewed_types = set()
    for sample in samples:
        try:
            relative = Path(sample["file"])
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("样本路径须位于清单目录内")
            path = (root / relative).resolve()
            if not path.is_relative_to(root):
                raise ValueError("样本路径超出清单目录")
            if not path.is_file() or path.stat().st_size > 20 * 1024 * 1024:
                raise ValueError("无效样本")
            digest = hashlib.sha256(path.read_bytes()).digest()
            if digest in seen:
                result["duplicates"] += 1
                continue
            seen.add(digest)
            fields = _extract(path)
            result["samples"] += 1
            sample_type = sample.get("sample_type")
            if sample_type not in {"普票", "专票", "回单", "铁路客票", "航空行程单", "税票", "订单"}:
                sample_type = "未分类"
            result["sample_types"][sample_type] = result["sample_types"].get(sample_type, 0) + 1
            result["warnings"] += len(validation_warnings(fields))
            for name, expected in sample.get("expected_fields", {}).items():
                result["field_checks"] += 1
                item = result["field_metrics"].setdefault(name, {"checked": 0, "correct": 0})
                item["checked"] += 1
                if str(fields.get(name, {}).get("value", "")) == str(expected):
                    result["field_correct"] += 1
                    item["correct"] += 1
            if "expected_account_code" in sample:
                if not isinstance(sample["expected_account_code"], str) or not sample["expected_account_code"].strip():
                    raise ValueError("科目答案不能为空")
                if sample.get("gold_reviewed") is True:
                    result["financial_gold_reviewed"] += 1
                    if sample_type != "未分类":
                        reviewed_types.add(sample_type)
                result["account_labeled"] += 1
                code, source = _account_candidate(sample, fields, model_config)
                result[source] += 1
                if code == sample["expected_account_code"]:
                    result["account_correct"] += 1
                if sample.get("gold_reviewed") is True:
                    if code == sample["expected_account_code"]:
                        result["financial_gold_correct"] += 1
        except (HTTPError, URLError, TimeoutError):
            result["model_errors"] += 1
        except (KeyError, OSError, ValueError, TypeError, json.JSONDecodeError):
            result["sample_errors"] += 1
    result["field_accuracy"] = (result["field_correct"] / result["field_checks"]
                                if result["field_checks"] else None)
    result["account_accuracy"] = (result["account_correct"] / result["account_labeled"]
                                  if result["account_labeled"] else None)
    result["reviewed_account_accuracy"] = (
        result["financial_gold_correct"] / result["financial_gold_reviewed"]
        if result["financial_gold_reviewed"] else None)
    result["sufficient_for_acceptance"] = (result["samples"] >= 100
                                            and result["financial_gold_reviewed"] >= 50
                                            and len(reviewed_types) >= 4
                                            and not result["sample_errors"] and not result["model_errors"])
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="仓库外的本地脱敏样本清单 JSON")
    parser.add_argument("--model", help="启用真实模型评估时填写模型 ID")
    parser.add_argument("--base-url", default="https://newapi.lsgood.cn:15008/")
    args = parser.parse_args()
    model_config = None
    if args.model:
        key = os.environ.get("CW2_EVAL_MODEL_API_KEY", "")
        if not key or not args.base_url.startswith("https://") or not _public_gateway(args.base_url):
            parser.error("模型评估需要环境变量 CW2_EVAL_MODEL_API_KEY 和可访问的 HTTPS 网关")
        model_config = {"model": args.model, "base_url": args.base_url, "api_key": key}
    print(json.dumps(evaluate(args.manifest, model_config), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
