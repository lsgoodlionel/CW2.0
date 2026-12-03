"""以当前账套为视角核对交易身份与资金方向，不以收付或开票替代会计确认。"""
import unicodedata
from sqlalchemy import select
from . import models
from .tenant import get_current_tenant

VERSION = "2026.12.6"
SOURCES = [
    {"title": "企业会计准则基本准则第九条", "url": "https://tfs.mof.gov.cn/caizhengbuling/201407/t20140729_1119494.htm"},
    {"title": "小企业会计准则第五十八至六十四条", "url": "https://kjs.mof.gov.cn/zhengcefabu/201111/P020111118325852319878.pdf"},
    {"title": "企业会计准则第14号收入第三、四、三十四条", "url": "https://m.mof.gov.cn/zcfb/201707/P020170719328747835611.pdf"},
]


def norm(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).split()).upper()


def value(doc, key):
    raw = (doc.extracted_fields or {}).get(key)
    return str(raw.get("value") or "" if isinstance(raw, dict) else raw or "").strip()


def _own(doc, side, name, tax):
    """税号优先；同名异税号属于冲突。名称只做精确规范化，不猜简称或甲乙方。"""
    party_name = value(doc, side+"_name")
    party_tax = value(doc, "taxpayer_id" if side=="taxpayer" else side+"_tax_id")
    same_name = bool(norm(name) and norm(party_name) == norm(name))
    if norm(tax) and norm(party_tax):
        same_tax = norm(party_tax) == norm(tax)
        if same_name and not same_tax:
            return False, "名称与本企业相同但税号不同", ""
        return same_tax, "", "税号与当前企业一致" if same_tax else ""
    return same_name, "", "名称与当前企业精确匹配，尚缺税号交叉核对" if same_name else ""


def identity(doc, name, tax):
    basis, issues, own = [], [], {}
    for side, label in (("buyer", "购买方"), ("seller", "销售方"), ("payer", "付款方"),
                        ("payee", "收款方"), ("principal", "委托方"), ("agent", "受托方"), ("taxpayer", "纳税人")):
        own[side], issue, why = _own(doc, side, name, tax)
        if issue: issues.append(label+issue)
        if why: basis.append(label+why)
        keys=(side+"_name", "taxpayer_id" if side=="taxpayer" else side+"_tax_id")
        if any(isinstance((doc.extracted_fields or {}).get(key), dict)
               and doc.extracted_fields[key].get("conflicts") for key in keys):
            issues.append(label+"身份字段存在冲突值")
    role = "buyer" if own["buyer"] and not own["seller"] else "seller" if own["seller"] and not own["buyer"] else "unknown"
    if own["buyer"] and own["seller"]:
        issues.append("购销双方同时匹配本企业，请核查抬头、内部交易或混排附件")
    cash = "internal" if own["payer"] and own["payee"] else "out" if own["payer"] else "in" if own["payee"] else "unknown"
    return own, role, cash, basis, issues


def trade_role(doc, name, tax):
    _, role, _, _, issues = identity(doc, name, tax)
    return "unknown" if issues else role


def same_party(left, left_side, right, right_side):
    lt, rt = value(left,left_side+"_tax_id"), value(right,right_side+"_tax_id")
    if lt and rt:
        return norm(lt) == norm(rt)
    ln, rn = value(left,left_side+"_name"), value(right,right_side+"_name")
    return bool(norm(ln) and norm(ln) == norm(rn))


def document_perspective(doc, name="", tax=""):
    own, role, cash, basis, issues = identity(doc, name, tax)
    blocking = bool(issues)
    text = " ".join(value(doc, key) for key in ("description", "item_summary", "transaction_purpose"))
    category = "unresolved"
    labels = {"unresolved":"业务性质待补证", "purchase":"采购、费用或资产候选", "sale":"销售或服务收入候选",
              "cash_in":"本企业收款，性质待核", "cash_out":"本企业付款，性质待核", "internal":"本企业账户间划转",
              "deposit":"押金往来", "loan":"借款本金往来", "capital":"投入资本候选", "advance":"预收或预付候选",
              "settlement":"已有往来结算候选", "refund":"退款或红冲候选", "agency":"受托或代收代付候选",
              "tax":"缴税及已计提税款核销候选", "payroll":"薪酬或报销结算候选", "third_party":"第三方原件或身份未确定"}
    if role in ("buyer", "seller"): category = "purchase" if role == "buyer" else "sale"
    elif cash in ("in", "out"): category = "cash_"+cash
    elif doc.document_type in ("invoice", "contract", "order"): category = "third_party"
    # 资金用途仅提供业务候选；不能覆盖交易方向或作为会计确认事实。
    for terms, chosen in ((("押金", "保证金"),"deposit"), (("借款本金", "贷款本金", "贷款发放", "借款到账", "借款归还"),"loan"),
                          (("股东出资", "实缴出资", "股东投资款", "增资款", "资本金"),"capital"), (("预付款", "预收款", "预付账款", "预收账款", "定金"),"advance"),
                          (("应收账款收回", "客户回款", "应付账款支付", "原往来核销"),"settlement"),
                          (("工资代发", "工资发放", "报销款", "备用金"),"payroll"),
                          (("缴纳税款", "税费缴纳"),"tax"), (("退款", "退货", "红字", "红冲", "退还押金", "退还预付款", "退还保证金", "退回货款"),"refund")):
        if any(term in text for term in terms): category = chosen
    if doc.document_type == "tax_payment": category = "tax"
    if own["agent"] or any(term in text for term in ("代收代付", "受托代收", "受托代付")):
        category = "agency"
        issues.append("代收代付与自营交易须分开，核对委托授权、实际受益方和手续费；不得按收付总额直接确认收入费用")
        # 明确受托原件不自动套用购销模板；摘要线索只提示，专项授权仍独立核对。
        blocking = True
    if cash == "internal":
        category = "internal"
        issues.append("双方均为本企业，请核对转出与转入账户，不重复确认收入费用")
    if category in {"capital", "loan", "deposit", "advance", "settlement"}:
        issues.append("先核对权益或往来本金及原凭证余额，收付金额不直接等于当期收入费用")
    if role == "buyer":
        basis.append("本企业为购方，需进一步区分费用、存货、资产、预付及可抵扣税额")
    elif role == "seller":
        basis.append("本企业为销方，需核对适用准则的收入确认条件、履约及税务，不以开票或收款替代收入确认")
    if cash in ("in", "out"):
        basis.append("资金方向来自回单明确主体，不从票面金额正负或摘要词语反推")
    if not basis: issues.append("未唯一识别本企业身份，请补充明确购销或收付款主体；甲乙方和简称不自动等同购销方")
    opposite = "seller" if role == "buyer" else "buyer" if role == "seller" else "payee" if cash == "out" else "payer" if cash == "in" else None
    counterparty = value(doc, opposite+"_name") if opposite else ""
    trade_label={"buyer":"本企业购买方", "seller":"本企业销售方", "unknown":"交易身份待核"}[role]
    if role=="unknown":
        trade_label = "本企业受托方" if own["agent"] else "本企业委托方" if own["principal"] else "本企业纳税人" if own["taxpayer"] else trade_label
    return dict(document_id=doc.id, trade_role=role, trade_label=trade_label,
                cash_direction=cash, cash_label={"in":"本企业收款", "out":"本企业付款", "internal":"本企业账户间划转", "unknown":"收付方向待核"}[cash],
                counterparty_name=counterparty, counterparty_tax_id=value(doc,opposite+"_tax_id") if opposite else "",
                category=category, category_label=labels[category], basis=basis,
                issues=list(dict.fromkeys(issues)), blocking=blocking,
                next_step="核对身份冲突后重新匹配" if blocking else "按业务关联发票、合同/订单、履约/验收和结算材料；系统继续匹配已启用规则，缺件集中处理")


def group_perspective(db, docs):
    tenant = get_current_tenant() or 1
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant).order_by(models.CompanyInfo.id).limit(1))
    rows = [document_perspective(d, company.name if company else "", company.tax_number if company else "") for d in docs]
    issues = [f'原件#{r["document_id"]}：'+issue for r in rows if r["blocking"] for issue in r["issues"]]
    trades = {r["trade_role"] for r,d in zip(rows,docs) if d.document_type in ("invoice", "order", "contract", "acceptance") and r["trade_role"] != "unknown"}
    if len(trades)>1:
        issues.append("同组购销角色相反，可能包含不同交易链或转售业务，请拆分购入与销售凭证")
    blocking = bool(issues)
    if not company: issues.append("请先填写企业名称、税号和执行准则，以便核对交易身份")
    roles = {r["trade_role"] for r,d in zip(rows,docs) if d.document_type == "invoice" and r["trade_role"] != "unknown"}
    payments = [r for r,d in zip(rows,docs) if d.document_type == "payment"]
    if roles == {"buyer"} and any(r["cash_direction"] == "in" for r in payments):
        issues.append("购方发票却对应本企业收款，请核查采购退款、报销垫付、代收或错误关联，不按采购付款直接制证")
    if roles == {"seller"} and any(r["cash_direction"] == "out" for r in payments):
        issues.append("销方发票却对应本企业付款，请核查销售退款、佣金代付或错误关联，不按销售收款直接制证")
    return dict(version=VERSION, documents=rows, issues=list(dict.fromkeys(issues)), blocking=blocking, sources=SOURCES)


def assert_identity(db, docs):
    from fastapi import HTTPException
    result=group_perspective(db,docs)
    if result["blocking"]:
        raise HTTPException(409,"；".join(result["issues"]))
    return result
