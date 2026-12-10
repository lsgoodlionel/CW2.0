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
            assert all({line["account_code"] for line in row.lines} <= ({code for code, *_ in ACCOUNTS}|{'2205'}) for row in rows)
            assert all({line["side"] for line in row.lines} == {"debit", "credit"} for row in rows)
            assert all(line["amount_basis"] in {"manual","gross","net","tax"} for row in rows for line in row.lines)
            assert db.scalar(select(Account).where(Account.name=="合同负债")) is None
            db.add(Account(tenant_id=1,code="2205",name="合同负债",category="liability",direction="credit"));db.flush()
            # A saved tenant rule still requires the enterprise to enable its actual details.
            accounts = {account.code: account for account in db.scalars(select(Account))}
            extra_details = (("1012", "支付宝"), ("6603", "手续费"))
            for code, name in extra_details:
                account = accounts[code]
                db.add(SubAccount(tenant_id=1, account_id=account.id,
                                  code=f"{code}99", name=name, sort_no=99))
            db.flush()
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
            assert coverage["account_count"] == len(accounts)
            assert coverage["subaccount_count"] == sum(map(len, SUB_ACCOUNTS.values())) + len(extra_details)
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
            company = CompanyInfo(tenant_id=1, name="测试企业", industry="住宿和餐饮业", tax_number="TEST")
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
            def detail_coverage():
                parent = next(a for a in account_rule_coverage(db)["accounts"] if a["code"] == "2241")
                return next(s for s in parent["subaccounts"] if s["name"] == "押金及保证金")
            assert detail_coverage()["usable_count"] > 0
            sub.is_active = False
            db.commit()
            install_details(detail_preview(db), db)
            assert not sub.is_active and not deposit()["usable"]
            assert detail_coverage()["rule_count"] > 0 and detail_coverage()["usable_count"] == 0
            assert not match_system_preset(db, evidence)
            db.add(FinancialRule(tenant_id=1, name="押金专用", version=1, status="approved",
                                 role=evidence.role, event=evidence.event, signal=evidence.signals[0],
                                 lines=deposit()["lines"], rationale="押金", company_tax_id="TEST"))
            db.commit()
            assert deposit()["overridden"] and deposit()["override_name"] == "押金专用"
            assert deposit()["override_version"] == 1 and deposit()["override_id"] > 0
            assert match_system_preset(db, Evidence("buyer", "inventory_received_unpaid", ("生产材料",), ()))
    finally:
        set_current_tenant(None)


def test_small_enterprise_codes_match_catalog_draft_and_approved_rule_without_mutating_seed():
    from app.intake_draft_proposal import draft_proposal
    from app.intake_llm import suggest_account

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            income = Account(tenant_id=1, code="5001", name="主营业务收入", category="profit", direction="credit")
            receivable = Account(tenant_id=1, code="1122", name="应收账款", category="asset", direction="debit")
            company = CompanyInfo(tenant_id=1, name="本公司", tax_number="SELLER123")
            doc = IntakeDocument(tenant_id=1, sha256="e" * 64, original_name="sample.xml",
                                 stored_path="sample.xml", mime_type="application/xml", size_bytes=1,
                                 document_type="invoice", warnings=[], extracted_fields={
                                     "seller_tax_id":"SELLER123", "buyer_tax_id":"BUYER123", "buyer_name":"购方",
                                     "description":"技术服务", "total_amount":"100.00", "tax_amount":"0"})
            db.add_all([income, receivable, company, doc])
            seed_financial_rule_presets(db)
            db.commit()
            code = "technical_service_receivable"
            source = db.get(FinancialRulePreset, code)
            assert next(r for r in list_presets(db) if r["code"] == code)["lines"][1]["account_code"] == "5001"
            # 历史技术服务样例默认仅供手选。此处在隔离库模拟该条件已进入可匹配的系统包。
            source.auto_apply = True
            db.commit()
            evidence = Evidence("seller", "service_fulfilled", ("技术服务",), ())
            def pack_rule():
                return next(r for r in list_rule_packs(db)["rules"] if r["code"] == code)
            assert pack_rule()["usable"] and pack_rule()["lines"][1]["account_code"] == "5001"
            assert next(r for r in account_rule_coverage(db)["accounts"] if r["code"] == "5001")["auto_candidate"]
            assert match_system_preset(db, evidence).lines[1]["account_code"] == "5001"
            suggestion = suggest_account(db, doc.id, "服务已经完成")
            assert suggestion.source == "system_pack" and suggestion.account_code == "5001"
            proposal = draft_proposal(db, [doc.id], "服务已经完成")
            assert proposal["entries"][1]["account_id"] == income.id
            assert proposal["entries"][1]["credit"] == "100.00"
            assert source.lines[1]["account_code"] == "6001"

            # 交付时已启用的办公用品预设直接使用小企业管理费用编号及其明细。
            expense = Account(tenant_id=1, code="5602", name="管理费用", category="profit", direction="debit")
            payable = Account(tenant_id=1, code="2202", name="应付账款", category="liability", direction="credit")
            db.add_all([expense, payable])
            db.flush()
            db.add(SubAccount(tenant_id=1, account_id=expense.id, code="560201", name="办公费"))
            purchase = IntakeDocument(tenant_id=1, sha256="f"*64, original_name="office.xml",stored_path="office.xml",
                mime_type="application/xml",size_bytes=1,document_type="invoice",warnings=[],
                extracted_fields={"buyer_tax_id":"SELLER123","seller_tax_id":"SUP123","seller_name":"供应商",
                                  "description":"办公用品","total_amount":"12.00","tax_amount":"0"})
            db.add(purchase)
            db.commit()
            expense_draft = draft_proposal(db, [purchase.id], "尚未付款")
            assert expense_draft["matched_rule"]["source"] == "system"
            assert expense_draft["entries"][0]["account_id"] == expense.id
            assert expense_draft["entries"][0]["sub_account"] == "办公费"
            assert expense_draft["entries"][0]["debit"] == "12.00"

            db.add(Account(tenant_id=1, code="9001", name="主营业务收入", category="profit", direction="credit"))
            db.commit()
            assert not pack_rule()["usable"] and match_system_preset(db, evidence) is None
            assert not draft_proposal(db, [doc.id], "服务已经完成")["entries"]
            db.add(FinancialRule(tenant_id=1,name="已确认口径",version=1,status="approved",role="seller",
                signal="技术服务",event="service_fulfilled",company_tax_id="SELLER123",rationale="本账套指定编号",
                lines=[dict(source.lines[0]),dict(source.lines[1],account_code="9001")]))
            db.commit()
            assert match_approved(db,evidence).lines[1]["account_code"] == "9001"
            assert source.lines[1]["account_code"] == "6001"
    finally:
        set_current_tenant(None)
