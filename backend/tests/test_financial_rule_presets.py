"""预置目录须幂等、只读展示，且不自动变成任何账套的已批准规则。"""
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from app.database import Base
from app.financial_rules import FinancialRule, FinancialRulePreset, RuleIn, _validate, list_presets, match_approved, match_system_preset, FinancialRulePresetOverride, account_rule_coverage, list_rule_packs
from app.intake_account_rules import Evidence
from app.intake_account_rules import classify
from app.models import Account, CompanyInfo, SubAccount
from app.intake_models import IntakeDocument
from app.seed_accounts import ACCOUNTS
from app.seed_subaccounts import SUB_ACCOUNTS
from app.seed_financial_rules import AUTO_LEGACY, PRESETS, PACK_PRESETS, seed_financial_rule_presets
from app.tenant import set_current_tenant
from app.init_db import _migrate


def test_existing_preset_table_adds_pack_metadata_without_replacing_rows():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE financial_rule_presets (code VARCHAR(60) PRIMARY KEY, name VARCHAR(100), signal VARCHAR(80), role VARCHAR(20), event VARCHAR(40), lines JSON, rationale VARCHAR(500), required_evidence VARCHAR(500), source_note VARCHAR(500))"))
        conn.execute(text("INSERT INTO financial_rule_presets (code, name) VALUES ('old', '历史目录')"))
    _migrate(engine)
    _migrate(engine)
    columns = {item["name"] for item in inspect(engine).get_columns("financial_rule_presets")}
    assert {"standard", "industries", "pack_version", "auto_apply"} <= columns
    with engine.begin() as conn:
        assert conn.execute(text("SELECT name FROM financial_rule_presets WHERE code='old'")).scalar() == "历史目录"


def test_seed_presets_are_idempotent_and_never_approved():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(CompanyInfo(tenant_id=1, name="测试企业", tax_number="TEST12345678901234"))
            db.add_all(Account(tenant_id=1, code=code, name=name, category=category,
                               direction=direction) for code, name, category, direction in ACCOUNTS)
            db.flush()
            for account in db.scalars(select(Account).where(Account.tenant_id == 1)).all():
                for index, (sub_name, note) in enumerate(SUB_ACCOUNTS.get(account.name, []), start=1):
                    db.add(SubAccount(tenant_id=1, account_id=account.id,
                                      code=f"{account.code}{index:02d}", name=sub_name,
                                      note=note, sort_no=index))
            seed_financial_rule_presets(db)
            db.commit()
            seed_financial_rule_presets(db)
            db.commit()
            rows = db.scalars(select(FinancialRulePreset)).all()
            assert len(rows) == len(PRESETS) + len(AUTO_LEGACY) + 2 * len(PACK_PRESETS)
            assert all(len(row.code) <= 60 for row in rows)
            assert db.scalar(select(FinancialRule)) is None
            assert all({line["account_code"] for line in row.lines} <= {code for code, *_ in ACCOUNTS} for row in rows)
            assert all({line["side"] for line in row.lines} == {"debit", "credit"} for row in rows)
            assert all(line["amount_basis"] == "manual" for row in rows for line in row.lines)
            for preset in rows:
                _validate(db, RuleIn(name=preset.name, signal=preset.signal, role=preset.role,
                                     event=preset.event, lines=preset.lines,
                                     rationale=preset.rationale))
            assert match_approved(db, Evidence("buyer", "unpaid", ("服务器租赁",), ())) is None
            assert len(list_presets(db)) == len(rows)
            candidate = match_system_preset(db, Evidence("buyer", "payment_confirmed", ("办公用品",), ()))
            assert candidate and candidate.standard == "small" and candidate.auto_apply
            db.add(FinancialRulePresetOverride(tenant_id=1, preset_code=candidate.code, disabled=True))
            db.commit()
            assert match_system_preset(db, Evidence("buyer", "payment_confirmed", ("办公用品",), ())) is None
            company = db.scalar(select(CompanyInfo).where(CompanyInfo.tenant_id == 1))
            company.accounting_standard = "企业会计准则"
            company.industry = "批发和零售业"
            db.commit()
            enterprise = match_system_preset(db, Evidence("buyer", "payment_confirmed", ("广告推广",), ()))
            assert enterprise and enterprise.standard == "enterprise"
            assert enterprise.lines[0]["sub_account_name"] == "广告宣传费"
            assert match_system_preset(db, Evidence("buyer", "payment_confirmed", ("软件服务",), ())) is not None
            company.industry = "其他行业"
            db.commit()
            assert match_system_preset(db, Evidence("buyer", "payment_confirmed", ("软件服务",), ())) is None
            company.industry = "制造业"
            db.commit()
            material = IntakeDocument(tenant_id=1, sha256="d" * 64, original_name="material.xml",
                stored_path="/tmp/material.xml", mime_type="application/xml", size_bytes=1,
                document_type="invoice", extracted_fields={"description": "生产用原材料",
                    "buyer_tax_id": "TEST12345678901234", "seller_tax_id": "OTHER12345678901234"},
                warnings=[])
            evidence = classify(material, "测试企业", "TEST12345678901234", "材料已验收尚未付款")
            assert not evidence.blocked and evidence.role == "buyer"
            inventory = match_system_preset(db, evidence)
            assert inventory and inventory.lines[0]["account_code"] == "1403"
            assert classify(material, "测试企业", "TEST12345678901234", "商品已验收尚未付款").blocked
            payment = IntakeDocument(tenant_id=1, sha256="e" * 64, original_name="payment.pdf",
                stored_path="/tmp/payment.pdf", mime_type="application/pdf", size_bytes=1,
                document_type="payment", extracted_fields={"description": "应收账款收回"},
                warnings=[])
            bank_event = classify(payment, "测试企业", "TEST12345678901234", "银行回单业务已核实")
            assert bank_event.role == "neutral" and bank_event.signals == ("客户回款",)
            assert match_system_preset(db, bank_event).lines[1]["account_code"] == "1122"
            assert classify(material, "测试企业", "TEST12345678901234", "银行回单业务已核实").blocked
            payment.extracted_fields = {"description": "网银手续费"}
            fee = match_system_preset(db, classify(payment, business_context="银行回单业务已核实"))
            assert fee.lines[0]["sub_account_name"] == "银行手续费"
            for standard in ("小企业会计准则", "企业会计准则"):
                company.accounting_standard = standard
                for item, purpose, detail in (("住宿服务", "管理差旅报销", "差旅费"),
                                               ("通行费", "公务用车报销", "车辆费用"),
                                               ("餐饮服务", "业务招待报销", "业务招待费")):
                    material.extracted_fields = {"description": item}
                    assert not classify(material, business_context="费用报销").signals
                    claim = match_system_preset(db, classify(material, business_context=purpose), company)
                    assert claim.lines[0]["sub_account_name"] == detail
                    assert claim.lines[1]["account_code"] == "2241"
                assert classify(material, business_context="管理差旅报销").blocked
                material.extracted_fields["buyer_tax_id"] = "OTHER"
                assert classify(material, company_tax_id="TEST", business_context=purpose).blocked
            coverage = account_rule_coverage(db)
            assert coverage["account_count"] == len(ACCOUNTS)
            assert coverage["subaccount_count"] == sum(len(items) for items in SUB_ACCOUNTS.values())
            assert any(item["code"] == inventory.code for item in list_rule_packs(db)["rules"])
            receipt = IntakeDocument(tenant_id=1, sha256="b" * 64, original_name="receipt.pdf",
                                     stored_path="/tmp/receipt.pdf", mime_type="application/pdf",
                                     size_bytes=1, document_type="payment", extracted_fields={}, warnings=[])
            invoice = IntakeDocument(tenant_id=1, sha256="c" * 64, original_name="invoice.pdf",
                                     stored_path="/tmp/invoice.pdf", mime_type="application/pdf",
                                     size_bytes=1, document_type="invoice", extracted_fields={}, warnings=[])
            interest = classify(receipt, "测试企业", "TEST12345678901234", "银行利息已入账")
            assert interest.role == "neutral" and interest.event == "bank_interest_received"
            assert "银行利息" in interest.signals and not interest.blocked
            assert classify(invoice, "测试企业", "TEST12345678901234", "银行利息已入账").blocked
            set_current_tenant(2)
            assert db.scalar(select(FinancialRule)) is None
            assert match_approved(db, Evidence("buyer", "unpaid", ("服务器租赁",), ())) is None
    finally:
        set_current_tenant(None)


def test_industry_detail_plan_and_rule_availability_share_tenant_scope():
    from app.financial_rules import detail_preview, install_details, _industry

    assert _industry(CompanyInfo(industry="交通运输仓储和邮政业")) == "logistics"
    assert _industry(CompanyInfo(industry="建筑与商贸")) == "general"
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            company = CompanyInfo(tenant_id=1, industry="住宿和餐饮业", tax_number="TEST")
            db.add(company)
            db.add_all(Account(tenant_id=1, code=code, name=name, category=category, direction=direction)
                       for code, name, category, direction in ACCOUNTS)
            seed_financial_rule_presets(db)
            db.commit()

            def deposit():
                return next(r for r in list_rule_packs(db)["rules"] if r["signal"] == "收取可退押金")

            assert "2241 明细 押金及保证金 缺失" in deposit()["unavailable_reasons"]
            plan = detail_preview(db)
            assert any(r["name"] == "餐饮原料" for r in plan["rows"])
            assert any(r["code"] == "2241" and r["source"] == "规则必需" for r in plan["rows"])
            install_details(plan, db)
            evidence = Evidence("neutral", "bank_transaction_confirmed", ("收取可退押金",), ())
            assert deposit()["usable"] and match_system_preset(db, evidence)
            sub = db.scalar(select(SubAccount).where(SubAccount.code.like("2241%"),
                                                     SubAccount.name == "押金及保证金"))
            sub.is_active = False
            db.commit()
            install_details(detail_preview(db), db)
            assert not sub.is_active and not deposit()["usable"]
            assert not match_system_preset(db, evidence)
            db.add(FinancialRule(tenant_id=1, name="押金专用", version=1, status="approved",
                                 role=evidence.role, event=evidence.event, signal=evidence.signals[0],
                                 lines=deposit()["lines"], rationale="押金", company_tax_id="TEST"))
            db.commit()
            assert deposit()["overridden"] and deposit()["override_name"] == "押金专用"
            assert match_system_preset(db, Evidence("buyer", "inventory_received_unpaid", ("生产材料",), ()))
    finally:
        set_current_tenant(None)
