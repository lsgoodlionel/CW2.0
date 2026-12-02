"""官方 PDF 索引必须与发行文件一致，历史编号不得误指官方同码异义科目。"""
import hashlib
from pathlib import Path

from app.financial_references import references, references_for_preset, standard_accounts


def test_local_official_pdfs_match_catalog():
    root = Path(__file__).parents[2] / "frontend" / "public"
    for doc in references():
        path = root / doc["pdf_url"].lstrip("/")
        assert path.read_bytes().startswith(b"%PDF-")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == doc["sha256"]
        assert doc["official_url"].startswith("https://kjs.mof.gov.cn/")


def test_small_chart_and_preset_links_use_official_name_not_legacy_code():
    accounts = standard_accounts()
    assert len(accounts) == 66
    assert next(row for row in accounts if row["code"] == "5001")["name"] == "主营业务收入"
    links = references_for_preset("small", "办公用品", [{"account_code": "6602"}, {"account_code": "1002"}])
    assert any(link.get("account_code") == "5602" for link in links)
    assert all(link.get("account_code") != "6602" for link in links)
    assert all(1 <= row["section_page"] <= 85 for row in accounts)
