"""官方 PDF 索引必须与发行文件一致，历史编号不得误指官方同码异义科目。"""
import hashlib
from pathlib import Path
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.financial_references import account_catalog, industry_account_pack, references, references_for_preset, standard_accounts
from app.database import Base
from app.financial_rules import FinancialAccountPreset
from app.seed_financial_accounts import seed_financial_account_presets


def test_local_official_pdfs_match_catalog():
    root = Path(__file__).parents[2] / "frontend" / "public"
    for doc in references():
        path = root / doc["pdf_url"].lstrip("/")
        assert path.read_bytes().startswith(b"%PDF-")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == doc["sha256"]
        assert doc["official_url"].startswith(("https://kjs.mof.gov.cn/", "https://www.gov.cn/",
                                               "https://zcgls.mof.gov.cn/", "https://www.mof.gov.cn/"))


def test_small_chart_and_preset_links_use_official_name_not_legacy_code():
    accounts = standard_accounts()
    assert len(accounts) == 66
    assert next(row for row in accounts if row["code"] == "5001")["name"] == "主营业务收入"
    links = references_for_preset("small", "办公用品", [{"account_code": "6602"}, {"account_code": "1002"}])
    assert any(link.get("account_code") == "5602" for link in links)
    assert all(link.get("account_code") != "6602" for link in links)
    assert all(1 <= row["section_page"] <= 85 for row in accounts)


def test_enterprise_2006_baseline_and_industry_filters():
    catalog = account_catalog("enterprise")
    rows = catalog["accounts"]
    assert len(rows) == 156
    assert len({row["code"] for row in rows}) == 156
    assert [row["sequence"] for row in rows] == list(range(1, 157))
    assert "2006" in catalog["catalog_status"] or catalog["issued_year"] == 2006
    general = {row["code"] for row in industry_account_pack("enterprise", "general")["accounts"]}
    construction = {row["code"] for row in industry_account_pack("enterprise", "construction")["accounts"]}
    finance = {row["code"] for row in industry_account_pack("enterprise", "finance")["accounts"]}
    assert "1001" in general and "5401" not in general
    assert "5401" in construction and "1003" not in construction
    assert "1003" in finance and "5401" not in finance
    assert len(industry_account_pack("small", "general")["accounts"]) == 66


def test_system_account_catalog_seed_is_idempotent_and_not_tenant_chart():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        seed_financial_account_presets(db)
        db.commit()
        seed_financial_account_presets(db)
        db.commit()
        assert db.scalar(select(func.count(FinancialAccountPreset.id))) == 222
        assert db.scalar(select(FinancialAccountPreset.source_year).where(
            FinancialAccountPreset.standard == "enterprise").limit(1)) == 2006
