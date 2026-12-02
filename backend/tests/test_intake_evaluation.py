"""评估工具只读原件，结果仅为汇总指标。"""

import importlib.util
import json
from pathlib import Path


def _tool():
    path = Path(__file__).resolve().parents[2] / "scripts" / "evaluate-intake.py"
    spec = importlib.util.spec_from_file_location("evaluate_intake", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_evaluation_uses_labeled_local_samples_and_aggregates_only(tmp_path):
    xml = b"""<?xml version="1.0" encoding="utf-8"?>
    <Invoice><fphm>12345678</fphm><xfmc>Test Seller</xfmc>
    <gfmc>Test Buyer</gfmc><spmc>Server rent</spmc><jshj>101.00</jshj>
    <hjje>100.00</hjje><se>1.00</se><sl>1%</sl></Invoice>"""
    (tmp_path / "sample.xml").write_bytes(xml)
    manifest = [{"file": "sample.xml", "expected_fields": {
        "invoice_no": "12345678", "total_amount": "101.00", "tax_amount": "1.00",
    }}, {"file": "../outside.xml", "expected_fields": {"invoice_no": "12345678"}}]
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    result = _tool().evaluate(path)
    assert result["samples"] == 1
    assert result["sample_errors"] == 1
    assert result["field_checks"] == result["field_correct"] == 3
    assert result["field_accuracy"] == 1.0
    assert result["field_metrics"]["invoice_no"] == {"checked": 1, "correct": 1}
    assert result["sample_types"] == {"未分类": 1}
    assert result["sufficient_for_acceptance"] is False
    assert all("Test Seller" not in str(value) for value in result.values())


def test_model_evaluation_sends_only_labels_and_validates_allowed_account(tmp_path, monkeypatch):
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <Invoice><fphm>12345678</fphm><xfmc>Private Seller</xfmc>
    <gfsh>BUYER123456789012</gfsh><spmc>软件订阅</spmc><jshj>100.00</jshj></Invoice>"""
    (tmp_path / "sample.xml").write_text(xml, encoding="utf-8")
    sample = {"file": "sample.xml", "company_tax_id": "BUYER123456789012",
              "expected_account_code": "6602", "allowed_accounts": [
                  {"account_id": 7, "code": "6602", "category": "profit", "direction": "debit"},
                  {"account_id": 8, "code": "1002", "category": "asset", "direction": "debit"},
              ]}
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([sample], ensure_ascii=False), encoding="utf-8")
    tool = _tool()
    sent = []

    def fake_model(base_url, model, api_key, signals, context, accounts):
        sent.append((signals, context, accounts))
        return {"account_id": 7, "reason": "候选"}

    monkeypatch.setattr(tool, "_ask_model", fake_model)
    result = tool.evaluate(manifest, {"base_url": "https://example.test/", "model": "test", "api_key": "secret"})
    assert result["model"] == result["account_correct"] == 1
    assert result["reviewed_account_accuracy"] is None
    assert "软件服务" in sent[0][0]
    assert "Private Seller" not in str(sent)
    assert [item["code"] for item in sent[0][2]] == ["6602"]
