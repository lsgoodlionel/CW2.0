from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import CompanyInfo, Account, Customer, SubAccount
from app.intake_models import IntakeDocument
from app.intake_service import extract_text_fields
from app.intake_draft_proposal import draft_proposal
from app.seed_accounts import ACCOUNTS
from app.seed_financial_rules import seed_financial_rule_presets
from app.tenant import set_current_tenant


def test_support_drafts_require_business_context_and_bank_evidence():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add_all([CompanyInfo(tenant_id=1, name="本公司", tax_number="A"*18),
                        Customer(tenant_id=1, name="供方公司")])
            for code, name, category, direction in ACCOUNTS:
                account = Account(tenant_id=1, code=code, name=name, category=category, direction=direction)
                db.add(account)
                if code in ("6602", "2221"):
                    db.flush()
                    db.add(SubAccount(tenant_id=1, account_id=account.id, code=code+"01",
                                      name="办公费" if code == "6602" else "应交印花税"))
            seed_financial_rule_presets(db)

            def add(kind, text):
                doc = IntakeDocument(tenant_id=1, sha256=kind, original_name="test.pdf",
                    stored_path="/tmp/test.pdf", mime_type="application/pdf", size_bytes=1,
                    document_type=kind, extracted_fields=extract_text_fields(text, "pdf"), warnings=[])
                db.add(doc)
                db.flush()
                return doc.id

            for kind, header in [("order", "订单详情\n订单号：ABCD1234\n订单总额"),
                                 ("contract", "采购合同\n合同号：EFGH1234\n合同总额")]:
                ident = add(kind, header+"：10.00\n买方：本公司\n供应商：供方公司\n商品名称：办公用品\n业务日期：2026-12-01")
                assert not draft_proposal(db, [ident])["entries"]
                result = draft_proposal(db, [ident], "办公用品本期已领用未付款不抵扣")
                assert result["ready_to_save"], result
                assert result["entries"][0]["sub_account"] == "办公费"
                assert not draft_proposal(db, [ident], "采购全额预付未交付")["ready_to_save"]
            tax = add("tax_payment", "税收完税证明\n税种：印花税\n纳税人识别号："+"A"*18+
                      "\n实缴金额合计：10.00\n收款国库：本地国库\n缴款日期：2026-12-01")
            receipt = add("payment", "银行回单\n付款人：本公司\n收款人：本地国库\n交易金额：10.00\n交易日期：2026-12-01")
            assert not draft_proposal(db, [tax], "单税种已计提并缴清")["ready_to_save"]
            result = draft_proposal(db, [tax, receipt], "单税种已计提并缴清")
            assert result["ready_to_save"], result
            assert result["entries"][0]["sub_account"] == "应交印花税"
            assert not draft_proposal(db, [ident, receipt], "采购全额预付未交付")["entries"]
    finally:
        set_current_tenant(None)
