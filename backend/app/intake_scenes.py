"""按原件和账套当前可用规则提供条件选项，选项本身不证明业务事实。"""
from sqlalchemy import select

from . import models
from .financial_rules import match_approved, match_system_preset
from .intake_account_rules import classify
from .intake_grouping import is_red
from .tenant import get_current_tenant


def scene_options(db, documents):
    invoices = [d for d in documents if d.document_type == "invoice"]
    if len(invoices) == 1 or (invoices and all(d.document_type in {"invoice", "payment"} for d in documents)):
        doc = invoices[0]
    elif len(documents) == 1:
        doc = documents[0]
    else:
        return []
    kind = doc.document_type
    if any(is_red(d) for d in documents) or kind not in {"invoice", "order", "contract", "payment", "tax_payment"}:
        return []
    company = db.scalar(select(models.CompanyInfo).where(
        models.CompanyInfo.tenant_id == (get_current_tenant() or 1)).order_by(models.CompanyInfo.id).limit(1))
    if not company:
        return []
    def read(scene):
        return classify(doc, company.name, company.tax_number, scene)
    base = read("未说明")
    if kind == "invoice":
        if base.role not in {"buyer", "seller"}:
            return []
        scenes = (["已经付款", "尚未付款", "费用报销", "管理差旅报销", "公务用车报销", "业务招待报销",
                   "材料已验收且已付款", "材料已验收尚未付款", "商品已验收且已付款", "商品已验收尚未付款"]
                  if base.role == "buyer" else ["服务已经完成", "预收服务已经完成"])
    elif kind == "payment":
        scenes = ["银行回单业务已核实"]
        if base.signals == ("银行利息",):
            scenes.append("银行利息已入账")
    elif kind == "tax_payment":
        scenes = ["单税种已计提并缴清"]
    else:
        scenes = ["采购全额预付未交付", "办公用品本期已领用未付款不抵扣"]
    out = []
    for scene in scenes:
        evidence = read(scene)
        if evidence.blocked or not evidence.signals or any(
                classify(d, company.name, company.tax_number, scene) != evidence for d in invoices[1:]):
            continue
        rule = match_approved(db, evidence)
        chosen = rule or match_system_preset(db, evidence, company)
        if chosen:
            out.append(dict(context=scene, rule_name=chosen.name, source="tenant" if rule else "system"))
    return out
