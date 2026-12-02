"""只补缺的系统级官方科目目录；不会写入任何租户的实际账簿科目。"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from .financial_references import account_catalog
from .financial_rules import FinancialAccountPreset


def seed_financial_account_presets(db: Session) -> None:
    existing = set(db.execute(select(FinancialAccountPreset.standard, FinancialAccountPreset.code)).all())
    for standard, year, version in (("small", 2011, "2011-appendix"),
                                    ("enterprise", 2006, "2006-guide-baseline")):
        catalog = account_catalog(standard)
        for row in catalog["accounts"]:
            key = (standard, row["code"])
            if key in existing:
                continue
            db.add(FinancialAccountPreset(
                standard=standard, code=row["code"], name=row["name"],
                category=row["category"], source_url=catalog["source_url"],
                source_year=year, catalog_version=version))
