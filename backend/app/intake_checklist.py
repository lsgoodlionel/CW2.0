"""按原件分类生成报销资料清单。参考 Invoice Sorting v0.11.0 的分类与附件规则。"""
from decimal import Decimal
import re

from .intake_grouping import amount, field

SOURCE = "Invoice Sorting v0.11.0"
# 具体品名优先于宽泛税收分类。例如数据线优先于“移动通信设备”。
KEYWORDS = {
    "办公用品": ("办公用品", "日用杂品", "日用品", "文具", "记号笔", "纸制品", "打印纸", "收纳盒", "抽屉收纳", "清洁用品"),
    "图书": ("图书", "书籍", "教材", "出版社", "文集", "精装", "印刷品"),
    "易耗品": ("电线电缆", "数据线", "充电线", "转接头", "墨盒", "网线", "打印机色带", "实验耗材"),
    "低值品": ("低值品", "移动硬盘", "文件柜", "书架", "量具"),
    "设备": ("移动通信设备", "打印机", "电子计算机", "投影仪", "扫描仪", "服务器", "显示器"),
    "材料": ("原材料", "实验材料", "试剂", "药品", "化学材料"),
    "软件服务": ("软件服务", "软件订阅", "云服务", "信息技术服务", "APP STORE"),
    "印刷快递": ("印刷服务", "快递", "复印费", "打印费", "装订"),
    "差旅交通": ("旅客运输", "客票", "住宿", "滴滴", "出租车", "曹操出行", "享道出行"),
    "餐饮会议": ("餐饮", "工作餐", "会议费", "会议服务", "会务"),
}
BROAD = {"印刷品", "塑料制品", "移动通信设备", "纸制品", "日用杂品"}
PRACTICAL = {
    "易耗品": (("order", "订单或明细"), ("acceptance", "用途判定与验收记录")),
    "低值品": (("order", "订单或明细"), ("acceptance", "低值品验收记录")),
    "材料": (("order", "材料清单"), ("acceptance", "材料验收或入库记录")),
    "设备": (("acceptance", "设备验收记录"), ("payment", "单位付款回单"),
           ("application", "申购或资产登记依据")),
    "软件服务": (("order", "软件订阅订单"), ("acceptance", "履约验收或服务期间"),
               ("software_form", "软件服务报账依据")),
    "印刷快递": (("order", "业务或服务明细"),),
    "差旅交通": (("itinerary", "行程单"), ("travel_application", "出差审批或公务用途依据")),
    "餐饮会议": (("meeting", "活动、公务用途或费用说明"),),
}


def _from_summary(summary):
    if not summary:
        return None, ""
    tag = re.match(r"\*([^*]+)\*", summary)
    actual = summary[tag.end():] if tag else summary
    # 单据证明某类消费，截至核对前用途保持候选。混入明显相异用途的票不按优先级硬归类。
    abstract = tag[1] if tag else ""
    matches = {}
    for category, words in KEYWORDS.items():
        hits = [(len(w), w) for w in words if w in actual]
        if abstract in words and (abstract not in BROAD or abstract in {"印刷品", "纸制品"}):
            hits.append((0 if abstract in BROAD else len(abstract), abstract))
        if hits:
            matches[category] = max(hits)
    if not matches:
        return None, ""
    preferred = max(score[0] for score in matches.values())
    finalists = [(name, hit) for name, (score, hit) in matches.items() if score == preferred]
    if len(finalists) == 1:
        return finalists[0]
    return None, "存在用途冲突"


def _category(doc, invoice_items=""):
    if doc.document_type in ("ticket", "travel_itinerary"):
        return "差旅交通", "原件类型"
    summary = invoice_items or field(doc, "invoice_items") or " ".join(
        field(doc, key) for key in ("description", "item_summary", "item_name", "product_name"))
    boundaries = [match.start() for match in re.finditer(r"\*([\u4e00-\u9fff]{2,20})\*", summary)]
    cuts = sorted({0, *boundaries, len(summary)})
    recognized = [_from_summary(summary[start:end].strip()) for start, end in zip(cuts, cuts[1:])
                  if summary[start:end].strip()]
    categories = {name for name, _ in recognized if name}
    if len(categories) > 1:
        return None, "存在用途冲突"
    if any(not name for name, _ in recognized):
        return None, next((evidence for name, evidence in recognized if not name and evidence), "")
    return recognized[0] if recognized else (None, "")


def classify(invoice, invoice_items=""):
    return _category(invoice, invoice_items)


def build(documents):
    invoices = [doc for doc in documents if doc.document_type == "invoice"]
    source = invoices or documents
    classified = [_category(doc) for doc in source]
    names = {name for name, _ in classified if name}
    category = next(iter(names)) if len(names) == 1 and all(name for name, _ in classified) else "待分类"
    generic = [("invoice", "同一业务的原始发票")]
    present = {doc.document_type for doc in documents}
    if present & {"travel_itinerary", "ticket"}:
        present.add("itinerary")
    local = {"", "CNY", "RMB", "人民币", "人民币元", "元"}
    foreign = any(field(doc, key).upper() not in local for doc in documents
                  for key in ("currency", "original_currency"))
    if (foreign or any(field(doc, "merchant_receipt") for doc in documents)) and not invoices:
        generic = [("order", "境外订单或收据"), ("payment", "同笔本币结算凭证"),
                   ("statement", "币种、汇率、业务归属说明")]
    elif "order" in present or "payment_proof" in present:
        generic.append(("order", "同订单商品与实付明细"))
    if "order" in present or "payment_proof" in present:
        generic.append(("reimbursement", "垫付需核对报销申请人、实际付款人及后续报销回单"))
    if category == "图书":
        generic.append(("book_detail", "书名或采购明细"))
        if any(field(doc, "description").startswith("*印刷品*") for doc in invoices):
            present.add("book_detail")
    generic.extend(PRACTICAL.get(category, ()))
    if "expense_claim" in present:
        present.add("reimbursement")
    if any(field(doc, "service_from") and field(doc, "service_until") for doc in documents):
        present.add("service_period")
    if category == "软件服务":
        generic.append(("service_period", "服务起止日"))
    total = sum((amount(d) or Decimal("0") for d in invoices), Decimal("0"))
    optional = []
    if category == "办公用品" and total >= 500:
        optional.append(("detail", "核对单位是否要求附 ≥500 元的采购明细"))
    if total >= 1000:
        optional.append(("payment", "核对本单位大额支付证明要求"))
    if total >= 30000:
        optional.append(("contract", "核对本单位合同与经办授权要求"))
    unique = {kind: {"kind": kind, "label": label, "present": kind in present, "suggested": False}
              for kind, label in generic}
    for kind, label in optional:
        unique.setdefault(kind, {"kind": kind, "label": label, "present": kind in present, "suggested": True})
    return {"category": category, "reason": "、".join(dict.fromkeys(reason for _, reason in classified if reason)),
            "source": SOURCE, "items": list(unique.values())}
