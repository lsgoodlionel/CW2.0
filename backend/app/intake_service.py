"""智能收集：可信文件检测、判重与保留原文的票据字段提取。"""
import hashlib
import re
import zipfile
import threading
from io import BytesIO
from functools import lru_cache
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from xml.etree import ElementTree

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import attach_svc
from .intake_models import IntakeDocument
from .tenant import get_current_tenant

FILE_TYPES = {
    "pdf": "application/pdf",
    "xml": "application/xml",
    "png": "image/png",
    "jpeg": "image/jpeg",
    "ofd": "application/ofd",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
OCR_LOCK = threading.Lock()
MAX_OFD_MEMBERS = 200
MAX_OFD_UNCOMPRESSED = 20 * 1024 * 1024
MAX_OFD_XML = 2 * 1024 * 1024


def _docx_text(archive: zipfile.ZipFile) -> str | None:
    """只读 OOXML 正文，不解压到磁盘、不执行宏或跟随关系、外链。"""
    import zlib

    members = archive.infolist()
    names = [item.filename.lower() for item in members]
    if (len(names) > MAX_OFD_MEMBERS or len(names) != len(set(names))
            or sum(item.file_size for item in members) > MAX_OFD_UNCOMPRESSED
            or "ofd.xml" in names
            or any(name.startswith(("/", "word/embeddings/", "word/activex/"))
                   or "vba" in name or "\\" in name or ".." in name.split("/") for name in names)):
        return None

    def xml(name):
        item = archive.getinfo(name)
        if item.file_size > MAX_OFD_XML or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError()
        raw = archive.read(item).decode("utf-8-sig")
        if "\x00" in raw or "<!DOCTYPE" in raw.upper() or "<!ENTITY" in raw.upper():
            raise ValueError()
        return ElementTree.fromstring(raw)

    try:
        types = xml("[Content_Types].xml")
        main = [item.get("ContentType") for item in types if item.get("PartName") == "/word/document.xml"]
        if main != [FILE_TYPES["docx"] + ".main+xml"] or any(
                "macro" in item.get("ContentType", "").lower() for item in types):
            return None
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        document = xml("word/document.xml")
        body = document.find(ns + "body")
        if document.tag != ns + "document" or body is None:
            return None
        parts = []
        for node in body.iter():
            if node.tag in {ns + "p", ns + "br", ns + "cr"}:
                parts.append("\n")
            elif node.tag == ns + "tab":
                parts.append("\t")
            elif node.tag == ns + "t":
                parts.append(node.text or "")
        return "".join(parts)
    except (KeyError, ValueError, RuntimeError, ElementTree.ParseError, zipfile.BadZipFile, zlib.error):
        return None


def detect_file_type(content: bytes) -> str | None:
    if content.startswith(b"%PDF-"):
        return "pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if content.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if content.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(BytesIO(content)) as archive:
                if "word/document.xml" in archive.namelist():
                    return "docx" if _docx_text(archive) is not None else None
                if "xl/workbook.xml" in archive.namelist():
                    from .intake_manifest import checked_archive
                    return "xlsx" if checked_archive(archive) else None
                members = archive.infolist()
                if (len(members) <= MAX_OFD_MEMBERS
                        and sum(item.file_size for item in members) <= MAX_OFD_UNCOMPRESSED
                        and "OFD.xml" in archive.namelist()):
                    return "ofd"
        except zipfile.BadZipFile:
            pass
    if content.lstrip(b"\xef\xbb\xbf \t\r\n").startswith((b"<?xml", b"<xbrli:xbrl ", b"<xbrl ")):
        return "xml"
    return None


def _field(value, source: str, original: str) -> dict:
    return {"value": value, "source": source, "original_text": original, "confidence": None}


def _money(value: str) -> str | None:
    try:
        amount = Decimal(value.replace(",", "").strip())
        if not amount.is_finite():
            return None
        return str(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return None


def _rate(value: str) -> str | None:
    """税率用小数保存；未标百分号的 XML 税率可为 1 或 0.01。"""
    try:
        clean = value.strip().replace("％", "%")
        rate = Decimal(clean.rstrip("%"))
        if clean.endswith("%") or rate >= 1:
            rate /= 100
        if not rate.is_finite() or not 0 <= rate <= 1:
            return None
        return format(rate.normalize(), "f")
    except (InvalidOperation, ValueError):
        return None


def _date(value: str) -> str | None:
    match = re.search(r"(20\d{2})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})", value)
    if not match:
        return None
    try:
        return date(*(int(part) for part in match.groups())).isoformat()
    except ValueError:
        return None


def _period(value: str) -> str | None:
    match = re.search(r"(20\d{2})\s*[-/年.]\s*(\d{1,2})\s*月?", value)
    if not match or not 1 <= int(match.group(2)) <= 12:
        return None
    return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}"


def _normalized_xml_value(name: str, raw: str) -> str | None:
    from .contract_accounting import FIELD_NAMES, VALUE_ALIASES
    if name in FIELD_NAMES:
        return VALUE_ALIASES.get(raw, raw[:300])
    if name in {"total_amount", "tax_amount", "net_amount", "transaction_amount"}:
        return _money(raw)
    if name == "currency":
        aliases = {"人民币": "CNY", "人民币元": "CNY", "RMB": "CNY", "美元": "USD",
                   "欧元": "EUR", "港币": "HKD", "日元": "JPY"}
        return aliases.get(raw, raw.upper())
    if name == "tax_rate":
        return _rate(raw)
    if name in {"acceptance_on", "issued_on", "transaction_on"}:
        return _date(raw)
    if name == "service_period":
        return _period(raw)
    return raw[:300]


def _append_candidate(fields: dict, name: str, value: str, source: str, original: str,
                      position: dict | None = None) -> None:
    item = _field(value, source, original[:300])
    if position is not None:
        item["position"] = position
    current = fields.get(name)
    if current is None:
        fields[name] = item
    elif current["value"] != value:
        current.setdefault("conflicts", []).append(item)


def _complete_amounts(fields: dict) -> None:
    """有明确合计才能推算；相等时须有明确免税依据才补零。"""
    total_field, net_field = (fields.get(key, {}) for key in ("total_amount", "net_amount"))
    exemption = fields.get("tax_display", {})
    rate = fields.get("tax_rate", {})
    if ("tax_amount" not in fields and total_field and net_field
            and not any(item.get("conflicts") for item in (total_field, net_field, exemption, rate))):
        try:
            total, net = (Decimal(item["value"]) for item in (total_field, net_field))
            tax = total - net
            exempt = exemption.get("value") == "免税" and "免税" in str(exemption.get("original_text", ""))
            if (total.is_finite() and net.is_finite() and total > 0 and net >= 0
                    and ((tax > 0 and exemption.get("value") not in {"免税", "星号"}
                          and (not rate or Decimal(rate["value"]) > 0))
                         or (tax == 0 and exempt and (not rate or Decimal(rate["value"]) == 0)))):
                source = "derived:explicit-exempt-equal-net-gross" if exempt else "derived:total-minus-net"
                fields["tax_amount"] = _field(_money(str(tax)), source, "；".join(
                    str(item.get("original_text", item["value"]))
                    for item in (exemption, total_field, net_field) if item))
        except (InvalidOperation, TypeError, KeyError):
            pass
    if ("net_amount" in fields or not {"total_amount", "tax_amount"} <= fields.keys()
            or any(fields[key].get("conflicts") for key in ("total_amount", "tax_amount"))):
        return
    try:
        total = Decimal(fields["total_amount"]["value"])
        tax = Decimal(fields["tax_amount"]["value"])
        net = total - tax
        if net < 0:
            return
        fields["net_amount"] = _field(
            _money(str(net)), "derived:total-minus-tax",
            f"{fields['total_amount']['original_text']}；{fields['tax_amount']['original_text']}")
    except (InvalidOperation, TypeError, KeyError):
        return


def validation_warnings(fields: dict) -> list[str]:
    labels = {"payer_bank": "付款开户行", "payee_bank": "收款开户行", "transaction_no": "交易流水",
              "payer_account": "付款账号", "payee_account": "收款账号", "receipt_no": "回单编号"}
    warnings = ["交易金额不一致，请对照回单大小写金额和交易明细" if name == "transaction_amount" else
                f"{labels.get(name, name)} 存在多个不同识别值，请核对原件"
                for name, item in fields.items() if item.get("conflicts")]
    if "tax_review" in fields or ("tax_paid" in fields and
            fields["tax_paid"]["value"] != fields.get("total_amount", {}).get("value")):
        warnings.append("完税证明涉及多行、滞纳金或合计不一致，请分项核对")
    try:
        total = Decimal(fields["total_amount"]["value"]) if "total_amount" in fields else None
        tax = Decimal(fields["tax_amount"]["value"]) if "tax_amount" in fields else None
        net = Decimal(fields["net_amount"]["value"]) if "net_amount" in fields else None
        rate = Decimal(fields["tax_rate"]["value"]) if "tax_rate" in fields else None
    except (InvalidOperation, TypeError, ValueError):
        return warnings + ["金额或税率无法校验，请人工核对"]
    if None not in (total, tax, net) and abs(total - net - tax) > Decimal("0.01"):
        warnings.append("价税合计与未税金额、税额不一致，请核对原件")
    if rate is not None and tax is not None and net is not None:
        # 税额以未税额为基数；40000 元含税价、1% 对应税额为 396.04 元。
        if abs((net * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) - tax) > Decimal("0.01"):
            warnings.append("税率与未税金额、税额不一致，可能含多税率或免税项目")
    return warnings


def extract_xml_fields(content: bytes) -> dict:
    """读取发票 XML 的常见字段，保留来源；未知结构留待人工核对。"""
    if len(content) > MAX_OFD_XML:
        return {}
    if b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
        return {}
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError:
        return {}
    from .intake_xbrl import INSTANCE, extract_instance
    if root.tag == INSTANCE + "xbrl":
        return extract_instance(root)
    values: dict[str, list[str]] = {}
    for element in root.iter():
        name = element.tag.rsplit("}", 1)[-1].lower()
        value = (element.text or "").strip()
        if value:
            values.setdefault(name, []).append(value)
    names = {
        "attachment_type": ("attachment_type", "attachmenttype"),
        "tax_display": ("tax_display", "taxdisplay"),
        "original_invoice_no": ("originalinvoiceno", "originalinvoicenumber", "blueinvoicenumber", "original_invoice_no", "yfphm", "lzfphm"),
        "original_invoice_code": ("originalinvoicecode", "original_invoice_code", "yfpdm"),
        "invoice_type": ("invoicetype", "invoice_type"),
        "is_red": ("isred", "is_red"),
        "invoice_no": ("fphm", "invoiceno", "invoice_no", "invoicenumber"),
        "invoice_code": ("fpdm", "invoicecode", "invoice_code"),
        "acceptance_no": ("acceptance_no", "acceptanceno"),
        "acceptance_status": ("acceptance_status", "acceptancestatus"),
        "acceptance_on": ("acceptance_on", "acceptancedate"),
        "settlement_status": ("settlement_status", "settlementstatus"),
        "claim_no": ("claim_no", "claimno"),
        "order_no": ("order_no", "orderno", "ordernumber"),
        "contract_no": ("contract_no", "contractno"),
        "receipt_no": ("receipt_no", "receiptno"),
        "transaction_status": ("transaction_status", "transactionstatus"),
        "payer_bank": ("payer_bank", "payerbank"),
        "payee_bank": ("payee_bank", "payeebank"),
        "payer_account": ("payer_account", "payeraccount"),
        "payee_account": ("payee_account", "payeeaccount"),
        "transaction_no": ("transaction_no", "transactionno"),
        "transaction_on": ("transactiondate", "transaction_on"),
        "transaction_amount": ("transactionamount", "transaction_amount"),
        "payer_name": ("payername", "payer_name"),
        "payee_name": ("payeename", "payee_name"),
        "payer_tax_id": ("payertaxid", "payer_tax_id"),
        "payee_tax_id": ("payeetaxid", "payee_tax_id"),
        "principal_name": ("principalname", "principal_name"),
        "principal_tax_id": ("principaltaxid", "principal_tax_id"),
        "agent_name": ("agentname", "agent_name"),
        "agent_tax_id": ("agenttaxid", "agent_tax_id"),
        "issued_on": ("kprq", "issuedate", "issue_date", "invoicedate"),
        "total_amount": ("jshj", "totalamount", "total_amount", "amountwithtax"),
        "net_amount": ("hjje", "netamount", "amountwithouttax", "amountnotax"),
        "tax_amount": ("se", "taxamount", "tax_amount", "totaltax"),
        "tax_rate": ("sl", "taxrate", "tax_rate"),
        "seller_tax_id": ("xfsh", "xfnsrsbh", "sellertaxid", "seller_tax_id", "suppliertaxid", "lessortaxid"),
        "buyer_tax_id": ("gfsh", "gfnsrsbh", "buyertaxid", "buyer_tax_id", "purchasertaxid", "lesseetaxid"),
        "seller_name": ("xfmc", "sellername", "seller_name", "suppliername", "lessorname"),
        "buyer_name": ("gfmc", "buyername", "buyer_name", "purchasername", "lesseename"),
        "currency": ("currency", "currencycode", "bz"),
        "description": ("spmc", "xmmc", "projectname", "itemname", "goodsname"),
        "service_period": ("fwsq", "serviceperiod", "service_period"),
    }
    from .contract_accounting import FIELD_NAMES
    names.update({name: (name, name.replace("_", "")) for name in FIELD_NAMES})
    fields = {}
    for field_name, aliases in names.items():
        if field_name == "description":
            descriptions = list(dict.fromkeys(
                raw for alias in aliases for raw in values.get(alias, []) if raw))[:5]
            if descriptions:
                joined = "；".join(descriptions)[:300]
                _append_candidate(fields, field_name, joined, "xml:line-items", joined)
            continue
        for alias in aliases:
            for original in values.get(alias, [])[:20]:
                value = _normalized_xml_value(field_name, original)
                if value is not None:
                    _append_candidate(fields, field_name, value, f"xml:{alias}", original)
    if "service_period" not in fields and "description" in fields:
        description = fields["description"]["value"]
        match = re.search(r"(20\d{2}\s*年\s*\d{1,2}\s*月)(?:份)?.{0,12}?(?:通讯|租赁|服务|油|账户管理)费", description)
        if match and (period := _period(match.group(1))):
            _append_candidate(fields, "service_period", period, "xml:description-period", match.group(0))
    _complete_amounts(fields)
    return fields


def _bank_upper_amount(raw: str) -> str | None:
    """仅复核明确的中文人民币大写金额，不使用大写补造缺失的小写。"""
    text = "".join(raw.split()).removeprefix("人民币").replace("圆", "元")
    digits = "零壹贰叁肆伍陆柒捌玖"
    parsed = re.fullmatch(r"(?:([零壹贰叁肆伍陆柒捌玖拾佰仟万亿]+)元)?"
                          r"(?:零?([壹贰叁肆伍陆柒捌玖])角)?(?:零?([壹贰叁肆伍陆柒捌玖])分)?[整正]?", text)
    if not parsed or not any(parsed.groups()):
        return None
    yuan, jiao, fen = parsed.groups()
    total = section = number = 0
    last_unit, last_section = 10000, 10**12
    for char in yuan or "":
        if char in digits:
            if number:
                return None
            number = digits.index(char)
        elif char in "拾佰仟":
            unit = {"拾": 10, "佰": 100, "仟": 1000}[char]
            if not number or unit >= last_unit:
                return None
            section += number * unit
            number, last_unit = 0, unit
        else:
            multiple = 10000 if char == "万" else 10**8
            if multiple >= last_section or not section + number:
                return None
            total += (section + number) * multiple
            section = number = 0
            last_unit, last_section = 10000, multiple
    return f"{total + section + number}.{digits.index(jiao or '零')}{digits.index(fen or '零')}"


def extract_text_fields(text: str, source: str) -> dict:
    """从 PDF 文本层或 OCR 文本提取字段；位置是输入文本的字符区间。"""
    text = text[:100_000]
    from .contract_accounting import extract_labeled_facts
    from .intake_split import split_fields
    split = split_fields(text, source)
    if split is not None:
        return split
    money = r"(?:CNY|RMB|[¥￥])?\s*(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)(?![\d,.])"
    day = r"(20\d{2}\s*[-/年.]\s*\d{1,2}\s*[-/月.]\s*\d{1,2}\s*日?)"
    number = r"\s*[:：]?\s*([a-z0-9][a-z0-9_-]{3,79})(?![a-z0-9_-])"
    line = r"[ \t]*[:：][ \t]*([^\r\n]{1,100}?)(?=\s+\S{2,12}[:：]|\r|\n|$)"
    patterns = {
        "currency": r"(?:币种|币别)\s*[:：]\s*([A-Za-z]{3}|人民币元?|美元|欧元|港币|日元)",
        "invoice_type": r"(电子发票\s*[（(]\s*(?:普通发票|(?:增值税)?专用发票)\s*[）)]|增值税(?:电子)?(?:普通|专用)发票)",
        "tax_display": r"(?:税率|税额|税款|征税方式)\s*[:：]?\s*(免税)",
        "invoice_no": r"(?<!对应)(?<!关联)(?<!引用)(?:发票号码|发票号)\s*[:：]?\s*([0-9]{8,20})(?![0-9])",
        "invoice_code": r"发票代码\s*[:：]?\s*([0-9]{10,12})",
        "issued_on": r"(?:开票日期|开具日期|填开日期)\s*[:：]?\s*((?:20\d{2})\s*[-/年.]\s*\d{1,2}\s*[-/月.]\s*\d{1,2}\s*日?)",
        "total_amount": rf"(?:价税合计\s*(?:[（(]小写[）)])?|[（(]小写[）)]|小写)\s*[:：]?\s*{money}",
        "net_amount": rf"(?:不含税金额|金额合计|合计金额)\s*[:：]?\s*{money}",
        "tax_amount": rf"(?:税额合计|合计税额|税额|税款)\s*[:：]?\s*{money}",
        "tax_rate": r"(?:税率|征收率)\s*[:：]?\s*([0-9]{1,2}(?:\.[0-9]+)?\s*[%％])",
        "seller_tax_id": r"(?:销售方|销方)\s*(?:纳税人识别号|税号)\s*[:：]?\s*([A-Z0-9]{15,20})",
        "buyer_tax_id": r"(?:购买方|购方)\s*(?:纳税人识别号|税号)\s*[:：]?\s*([A-Z0-9]{15,20})",
        "seller_name": r"(?:销售方|销方)\s*(?:名称)?\s*[:：][ \t]*([^\n\r]{2,100})",
        "buyer_name": r"(?:购买方|购方)\s*(?:名称)?\s*[:：][ \t]*([^\n\r]{2,100})",
        "description": r"(?:项目名称|货物或应税劳务、服务名称|服务名称|商品名称)\s*[:：]\s*([^\n\r]{2,200})",
        "service_period": r"(?:服务期间|费用所属期|所属期间)\s*[:：]?\s*((?:20\d{2})\s*[-/年.]\s*\d{1,2}\s*月?)",
        "acceptance_no": r"(?:验收单|入库单)(?:编号|号)" + number,
        "acceptance_status": r"(?:验收结论|验收结果)" + line,
        "acceptance_on": r"(?:验收日期|入库日期)\s*[:：]?\s*" + day,
        "settlement_status": r"(?:结算状态|付款状态)" + line,
        "claim_no": r"报销单(?:编号|号)" + number,
        "order_no": r"订单(?:编号|号码|号)" + number,
        "contract_no": r"合同(?:编号|号码|号)" + number,
        "transaction_no": r"(?:交易流水号|交易单号|交易编号|银行流水号)" + number,
        "ticket_no": r"电子客票号(?:码)?" + number,
        "payer_name": r"付款(?:人|方|单位)(?:名称|户名)?" + line,
        "payee_name": r"收款(?:人|方|单位)(?:名称|户名)?" + line,
        "payer_tax_id": r"付款(?:人|方|单位)(?:纳税人识别号|统一社会信用代码|税号)\s*[:：]?\s*([A-Z0-9]{15,20})(?![A-Z0-9])",
        "payee_tax_id": r"收款(?:人|方|单位)(?:纳税人识别号|统一社会信用代码|税号)\s*[:：]?\s*([A-Z0-9]{15,20})(?![A-Z0-9])",
        "principal_name": r"委托(?:方|人)(?:名称)?" + line,
        "principal_tax_id": r"委托(?:方|人)(?:纳税人识别号|统一社会信用代码|税号)\s*[:：]?\s*([A-Z0-9]{15,20})(?![A-Z0-9])",
        "agent_name": r"受托(?:方|人)(?:名称)?" + line,
        "agent_tax_id": r"受托(?:方|人)(?:纳税人识别号|统一社会信用代码|税号)\s*[:：]?\s*([A-Z0-9]{15,20})(?![A-Z0-9])",
        "merchant": r"(?:商户名称|商家名称|酒店名称)" + line,
        "occurred_on": r"(?:乘车日期|乘机日期|出发日期|入住日期|业务发生日期|业务日期)\s*[:：]?\s*" + day,
        "transaction_amount": rf"(?<!原始)交易金额\s*(?:[（(]小写[）)])?\s*[:：]?\s*{money}",
        "transaction_on": r"交易日期\s*[:：]?\s*((?:20\d{2})\s*[-/年.]\s*\d{1,2}\s*[-/月.]\s*\d{1,2}\s*日?)",
    }
    fields = {}
    # 只用标题识别凭据，不用文件名或正文中提及的回单代替银行凭证。
    heading = text[:300]
    # 电子税务局 PDF 将竖排/分字标题放在表格数据之后。
    tax_table = ("纳税人识别号" in text and "金额合计" in text and
                 "中华人民共和国税收完税证明" in "".join(text[:8000].split()))
    if tax_table:
        heading = text[:8000]
    for label, title in (
        ("税收缴款凭证", r"税收完税证明|税收缴款书|税收电子缴款书"),
        ("支付记录", r"微信支付|支付宝|支付详情|账单详情|转账失败|交易失败|处理中"),
        ("银行回单", r"(?:银行|电子|业务|转账|客户|收款|付款|出账|入账|网银)回单"),
        ("铁路电子客票", r"铁路电子客票"),
        ("航空行程单", r"航空运输电子客票行程单"),
        ("验收入库", r"采购验收单|采购入库单|入库验收单"),
        ("订单", r"订单详情|订单确认单|预订确认单"),
        ("合同", r"(?:采购|销售|服务|租赁|劳动|买卖|委托代理|委托|代理)合同"),
    ):
        positions = [i for i, ch in enumerate(heading) if not ch.isspace()]
        match = re.search(title, "".join(heading[i] for i in positions))
        if match:
            start, end = positions[match.start()], positions[match.end()-1]+1
            fragment = heading[start:end]
            _append_candidate(fields, "attachment_type", label, source, fragment,
                              {"start": start, "end": end})
            if label in {"铁路电子客票", "航空行程单"}:
                patterns["total_amount"] = (r"票价" if label == "铁路电子客票" else
                                            r"(?m)^\s*合计") + r"\s*[:：]?\s*" + money
                if label == "铁路电子客票":
                    patterns["occurred_on"] = day + r"\s*\d{1,2}:\d{2}\s*开"
                if "购买方名称" in text and text.count("统一社会信用代码") == 1:
                    patterns["buyer_tax_id"] = r"统一社会信用代码\s*[:：]?\s*([A-Z0-9]{15,20})(?![A-Z0-9])"
                _append_candidate(fields, "description", label, source, fragment)
            elif label == "验收入库":
                patterns["total_amount"] = r"(?:验收含税金额|入库含税金额|价税合计)\s*[:：]?\s*" + money
            elif label == "银行回单":
                patterns["split_no"] = r"分割单(?:编号|号)" + number
                patterns.update({
                    "transaction_no": r"(?:交易流水号?|交易单号|交易编号|银行流水号)" + number,
                    "receipt_no": r"回单(?:编号|号)" + number,
                    "bank_kind": r"业务(?:类型|种类)\s*[:：]?\s*(企业银行收费|活期结息)",
                    "bank_service": r"(企业银行服务费|转账手续费|活期结息)",
                    "bank_account_type": r"(?:账户类型|账户性质|户别)\s*[:：]?\s*(基本户|一般户|专用户)",
                    "payer_bank": r"付款(?:人|方|单位)?开户(?:银)?行(?:名称)?" + line,
                    "payee_bank": r"收款(?:人|方|单位)?开户(?:银)?行(?:名称)?" + line,
                    "payer_account": r"付款(?:人)?(?:账号|帐号)\s*[:：]?\s*([0-9]{8,32})(?![0-9*])",
                    "payee_account": r"收款(?:人)?(?:账号|帐号)\s*[:：]?\s*([0-9]{8,32})(?![0-9*])",
                    "transaction_status": r"(?:交易状态|交易结果)" + line,
                    "currency": r"(?:币种|币别)\s*[:：]?\s*([A-Za-z]{3}|人民币元?|美元|欧元|港币|日元)",
                })
                patterns["description"] = r"(?:交易摘要|摘要|用途)" + line
                patterns["transaction_on"] = r"(?:交易日期|交易时间|记账日期)\s*[:：]?\s*" + day
                patterns["transaction_amount"] = patterns["transaction_amount"].replace(
                    "交易金额", "(?:交易金额|汇款金额|转账金额|发生金额)")
                patterns.pop("total_amount")
            elif label == "合同":
                patterns["total_amount"] = r"(?:合同总金额|合同金额|合同总价|合同总额)\s*[:：]?\s*" + money
            elif label == "税收缴款凭证":
                patterns["tax_type"] = r"(?:税种|征收项目)" + line
                patterns["taxpayer_id"] = r"纳税人识别号\s*[:：]?\s*([A-Z0-9]{15,20})(?![A-Z0-9])"
                patterns["payee_name"] = r"(?:收款单位|收款国库)" + line
                patterns["total_amount"] = r"(?:实缴金额合计|实缴税额合计|金额合计|合计金额|小写[）)]?)\s*[:：]?\s*" + money
                patterns["occurred_on"] = r"(?:缴款日期|入库日期)\s*[:：]?\s*" + day
                if tax_table:
                    patterns["total_amount"] = r"金额合计[^\r\n¥￥]{0,80}[¥￥]\s*([\d,]+\.\d{2})(?!\d)"
                    row_pattern = (r"(?m)^[ \t]*\S+[ \t]+(\S+)[ \t]+[^\n]*?"
                                   r"(\d{4}-\d\d-\d\d至\d{4}-\d\d-\d\d)[ \t]+"
                                   r"(\d{4}-\d\d-\d\d)[ \t]+([\d,]+\.\d{2})[ \t]*$")
                    rows = list(re.finditer(row_pattern, text))
                    if len(rows) == 1 and "滞纳金" not in text:
                        row = rows[0]
                        for key, val in zip(("tax_type", "tax_period", "occurred_on", "tax_paid"),
                                            (row[1], row[2], _date(row[3]), _money(row[4]))):
                            if val:
                                _append_candidate(fields, key, val, source, row[0],
                                                  {"start": row.start(), "end": row.end()})
                    else:
                        _append_candidate(fields, "tax_review", "税款明细需拆分或核对", source, fragment)
                patterns.pop("tax_amount")
                patterns.pop("net_amount")
            elif label in {"支付记录", "订单"}:
                patterns["total_amount"] = r"(?:订单总额|实付金额|支付金额)\s*[:：]?\s*" + money
            if label in {"合同", "订单"}:
                # 只采用明确经济角色；甲方/乙方本身不能说明谁采购、供货或代理。
                # 出租/承租仅表示合同角色，不证明租金费用化或履约完成。
                roles = {"buyer": r"(?:采购方|购买方|买方|购方|承租方|承租人)",
                         "seller": r"(?:销售方|卖方|销方|供应商|供货方|供方|出租方|出租人)",
                         "principal": r"委托(?:方|人)", "agent": r"受托(?:方|人)"}
                for role, expression in roles.items():
                    qualifier = r"(?:[（(][甲乙丙丁]方[）)])?"
                    patterns[role + "_name"] = expression + qualifier + r"(?:名称)?" + line
                    patterns[role + "_tax_id"] = (expression + qualifier +
                        r"(?:纳税人识别号|统一社会信用代码|税号)\s*[:：]?\s*([A-Z0-9]{15,20})(?![A-Z0-9])")
                patterns["occurred_on"] = r"(?:领用日期|业务日期|付款日期)\s*[:：]?\s*" + day
            break
    blue = r"(?:原(?:蓝字|蓝色)?|对应(?:蓝字|蓝色)?|蓝字|蓝色|被冲红)\s*(?:数电|电子)?发票"
    blue_spans = []
    for key, suffix in (("original_invoice_no", r"号(?:码)?"), ("original_invoice_code", "代码")):
        for match in re.finditer(blue + suffix + r"\s*[:：]?\s*([0-9]{8,20})(?!\d)", text):
            blue_spans.append(match.span())
            _append_candidate(fields, key, match[1], source, match[0],
                              {"start": match.start(), "end": match.end()})
    red = re.search(r"红字|红票|负数发票|销项负数|红冲", text)
    if red:
        _append_candidate(fields, "is_red", "true", source, red[0],
                          {"start": red.start(), "end": red.end()})
    for name, pattern in patterns.items():
        for match in list(re.finditer(pattern, text, flags=re.I))[:20]:
            if name in {"invoice_no", "invoice_code"} and any(a <= match.start() < b for a, b in blue_spans):
                continue
            if name == "transaction_amount" and re.search(r"原\s*始\s*$", text[max(0, match.start()-24):match.start()]):
                # OCR can place spaces or a line break before the label for original currency.
                continue
            if name == "total_amount" and "交易金额" in text[text.rfind("\n", 0, match.start()) + 1:match.end()]:
                # 回单“交易金额(小写)”不是发票价税合计。
                continue
            raw = match.group(1).strip()
            value = (_money(raw) if name.endswith("amount") else
                     _rate(raw) if name == "tax_rate" else
                     ("专用发票" if "专用" in raw else "普通发票") if name == "invoice_type" else
                     _date(raw) if name in {"acceptance_on", "issued_on", "transaction_on", "occurred_on"} else
                     _period(raw) if name == "service_period" else
                     _normalized_xml_value("currency", raw) if name == "currency" else raw)
            if value is not None:
                _append_candidate(fields, name, value, source, match.group(0),
                                  {"start": match.start(), "end": match.end()})
    if fields.get("attachment_type", {}).get("value") == "银行回单" and re.search(
            r"交易失败|转账失败|处理中|待处理|未成功|已撤销|仅供查询|未入账|未扣款|冲正|退汇|已作废|未到账|已退回", "".join(text.split())):
        _append_candidate(fields, "attachment_type", "交易状态待核实", source, "交易状态待核实")
    if fields.get("attachment_type", {}).get("value") == "银行回单" and "transaction_amount" in fields:
        for match in re.finditer(r"(?:交易|汇款|转账|发生)金额[（(]大写[）)][ \t]*[:：]?[ \t]*([^\n\r]{1,100})", text):
            upper = _bank_upper_amount(match[1])
            if upper:
                _append_candidate(fields, "transaction_amount", upper, source, match[0],
                                  {"start": match.start(), "end": match.end()})
    from .intake_authorization import extract_authorization
    extract_authorization(fields, text, source)
    from .intake_settlement_fields import settlement_fields
    settlement_fields(fields, text, source)
    from .intake_accrual import accrual_fields
    accrual_fields(fields, text, source)
    from .intake_journal_reference import journal_fields
    journal_fields(fields,text,source)
    from .intake_installment import installment_fields
    installment_fields(fields, text, source)
    from .intake_tax_settlement import tax_fields
    tax_fields(fields, text, source)
    compact_bill = "".join(text.split())
    if all(word in compact_bill for word in ("普通发票", "电信服务", "通信服务费")):
        for bill in re.finditer(r"账\s*期\s*[:：]\s*(20\d{2})[-年./]?(0[1-9]|1[0-2])月?[ \t]*(?=\n|$|收款人\s*[:：]|复核人\s*[:：])", text):
            _append_candidate(fields, "service_period", f"{bill[1]}-{bill[2]}", source, bill[0])
            if not re.search(r"充值|预存|预付|扣款|已付|已收|负数|红字|退款|报销|代付|结清|滞纳金|违约金|冲销", compact_bill):
                _append_candidate(fields, "billing_type", "通信月结账单", source, bill[0])
        stars = re.search(r"合计[¥￥][\d,.]+\*+", compact_bill)
        if stars:
            _append_candidate(fields, "tax_display", "星号", source, stars[0])
    # 数电票的 PDF/OCR 项目明细常直接以星号开头，不再重复“项目名称：”。
    # 只取带星号的项目行及紧随的一行中文续行，避免将整张票据抬头当成业务摘要。
    if "description" not in fields:
        item = re.search(r"(?m)^[ \t]*[*＊][^\r\n]{2,100}(?:\r?\n[ \t]*[\u4e00-\u9fff]{2,25})?", text)
        if item:
            description = " ".join(item.group(0).split())[:200]
            _append_candidate(fields, "description", description, source, item.group(0),
                              {"start": item.start(), "end": item.end()})
    if "invoice_type" in fields or "invoice_no" in fields:
        item_rows = list(re.finditer(r"(?m)^[ \t]*\*[\u4e00-\u9fff]{2,20}\*[^\r\n]{1,140}", text))
        if len(item_rows) > 1:
            item_summary = "\n".join(row[0].strip() for row in item_rows)
            _append_candidate(fields, "invoice_items", item_summary, source, item_summary)
    if "service_period" not in fields and "description" in fields:
        description = fields["description"]["value"]
        match = re.search(r"(20\d{2}\s*年\s*\d{1,2}\s*月)(?:份)?.{0,12}?(?:通讯|租赁|服务|油|账户管理)费", description)
        if match and (period := _period(match.group(1))):
            _append_candidate(fields, "service_period", period, source,
                              match.group(0), fields["description"].get("position"))
    from .intake_retail import retail_candidates
    for name, value, match in retail_candidates(text):
        _append_candidate(fields, name, value, source, match[0],
                          {"start": match.start(), "end": match.end()})
    from .intake_commerce_fields import supplement as commerce_fields
    commerce_fields(fields, text, source)
    # OCR 层也必须有明确发票号码、价税合计和可勾稽明细，才可补税额。
    total = fields.get("total_amount", {})
    if "ocr" in source and "invoice_no" in fields and total.get("value") and not total.get("conflicts"):
        from .intake_invoice_totals import text_totals
        if matched := text_totals(text, Decimal(total["value"])):
            net, tax, basis, raw = matched
            _append_candidate(fields, "net_amount", _money(str(net)), source, raw)
            _append_candidate(fields, "tax_amount", _money(str(tax)), source, raw)
            if basis == "explicit-exempt-lines":
                _append_candidate(fields, "tax_display", "免税", source, raw)
    _complete_amounts(fields)
    for name, value, original, position in extract_labeled_facts(text):
        _append_candidate(fields, name, value, source, original, position)
    return fields


@lru_cache(maxsize=1)
def _ocr_engine():
    from rapidocr import RapidOCR
    return RapidOCR()


def _ocr_image(image, blocks=None) -> str:
    """RapidOCR is optional; an unavailable engine leaves the original for review."""
    try:
        import numpy as np
        import rapidocr  # noqa: F401
    except ImportError:
        return ""
    try:
        with OCR_LOCK:
            result = _ocr_engine()(np.asarray(image.convert("RGB")))
        texts = getattr(result, "txts", None) or []
        boxes = getattr(result, "boxes", None)
        if blocks is not None and boxes is not None and np.shape(boxes) == (len(texts), 4, 2):
            blocks.extend(zip(texts, np.asarray(boxes).astype(int).tolist()))
        return "\n".join(str(line) for line in texts)
    except Exception:
        return ""


def _ocr_fields(image, source):
    from .intake_ocr_layout import supplement
    blocks = []
    fields = extract_text_fields(_ocr_image(image, blocks), source)
    supplement(fields, blocks, source)
    return fields


def extract_image_fields(path: Path) -> dict:
    try:
        from PIL import Image
        with Image.open(path) as image:
            if image.width * image.height > 40_000_000:
                return {}
            return _ocr_fields(image, "image:ocr")
    except Exception:
        return {}


def _invoice_columns(fields, blocks, page):
    """数电票竖排购销栏。用两侧标签定位，拒绝缺列、多候选或颠倒版式。"""
    def unique(label):
        hits = [b for b in blocks if "".join(b[2].split()).rstrip("：:") in
                (label, label * 2, label * 3)]
        if hits and all(abs(x - hits[0][0]) < 0.5 and abs(y - hits[0][1]) < 0.5 for x, y, _ in hits):
            return hits[0]

    buyer, seller = unique("购"), unique("销")
    if not buyer or not seller or abs(buyer[1] - seller[1]) > 3:
        return
    width = seller[0] - buyer[0]
    if width < 100:
        return

    from .intake_settlement_fields import lease_columns
    lease_columns(fields, blocks, page)

    def add(key, block, value=None):
        x, y, raw = block
        _append_candidate(fields, key, value or raw, f"pdf:columns:page{page}",
                          raw, {"page": page, "x": x, "y": y})

    for role, (left, top, _) in (("buyer", buyer), ("seller", seller)):
        column = [b for b in blocks if left <= b[0] < left + width and top-48 <= b[1] <= top+3]
        if not any("纳税人识别号" in b[2] for b in column):
            continue
        ids = [b for b in column if b[1] < top-15 and re.fullmatch(r"[A-Z0-9]{15,20}", "".join(b[2].split()))]
        names = [b for b in column if b[0] > left+10 and b[1] > top-16
                 and len(b[2]) >= 2 and not re.search(r"名称|[:：\n]", b[2])]
        if len(ids) == 1:
            add(role+"_tax_id", ids[0], "".join(ids[0][2].split()))
            if len(names) == 1:
                add(role+"_name", names[0], "".join(names[0][2].split()) if "tax_display" in fields else names[0][2])

    for key, label, pattern in (
        ("invoice_no", "发票号码", r"[0-9]{20}"),
        ("issued_on", "开票日期", r"20\d{2}年\d{1,2}月\d{1,2}日"),
    ):
        anchors = [b for b in blocks if label in b[2] and b[1] > buyer[1]]
        if not anchors:
            continue
        anchor = anchors[0]
        if any(abs(x - anchor[0]) >= 0.5 or abs(y - anchor[1]) >= 0.5 for x, y, _ in anchors):
            continue
        hits = [b for b in blocks if b[0] > max(anchor[0], seller[0])
                and abs(b[1]-anchor[1]) < 3 and re.fullmatch(pattern, "".join(b[2].split()))]
        if len(hits) == 1:
            raw = "".join(hits[0][2].split())
            value = _date(raw) if key == "issued_on" else raw
            if value:
                add(key, hits[0], value)

    gross = [b for b in blocks if "".join(b[2].split()).startswith("价税合计")]
    if len(gross) == 1:
        # 某些数电票将“（小写）”和金额绘制在同一个文本对象。
        gross_pattern = r"(?:[（(]\s*小\s*写\s*[）)]\s*)?[¥￥]\s*(-?\d+(?:,\d{3})*\.\d{2})"
        values = [(b, match[1].replace(",", "")) for b in blocks
                  if b[0] > seller[0] and abs(b[1]-gross[0][1]) < 3
                  and (match := re.fullmatch(gross_pattern, b[2]))]
        if len(values) == 1:
            block, value = values[0]
            add("total_amount", block, value)
            if any("电子发票" in raw or "增值税" in raw for _, y, raw in blocks if y > buyer[1]):
                add("currency", block, "CNY")

    gross_field = fields.get("total_amount", {})
    if len(gross) == 1 and gross_field and not gross_field.get("conflicts"):
        from .intake_invoice_totals import layout_totals
        matched = layout_totals(blocks, buyer[1], gross[0][1], Decimal(gross_field["value"]))
        if matched:
            net, tax, raw, row_y = matched
            for key, value in (("net_amount", net), ("tax_amount", tax)):
                add(key, (seller[0], row_y, raw), _money(str(value)))
            if tax == 0:
                exempt = [b for b in blocks if b[0] > seller[0] and row_y < b[1] < buyer[1]-45
                          and re.fullmatch(r"\*{0,3}免税\*{0,3}", "".join(b[2].split()))]
                if exempt:
                    add("tax_display", exempt[0], "免税")


def extract_pdf_fields(path: Path, *, scan: bool = True) -> dict:
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        pages = []
        for index, page in enumerate(reader.pages[:5], 1):
            blocks = []
            def collect(raw, cm, tm, *_):
                if raw.strip():
                    blocks.append((tm[4]*cm[0]+tm[5]*cm[2]+cm[4],
                                   tm[4]*cm[1]+tm[5]*cm[3]+cm[5], raw.strip()))
            content = page.extract_text(visitor_text=collect) or ""
            pages.append((index, content, blocks))
    except Exception:
        return {}
    fields = {}

    def merge_page(items):
        from .intake_description import merge
        for name, item in items.items():
            if name not in fields:
                fields[name] = item
            elif fields[name]["value"] != item["value"]:
                combined = merge(fields[name], item) if name == "description" else None
                if combined is not None:
                    fields[name] = combined
                else:
                    fields[name].setdefault("conflicts", []).append(item)
            elif item.get("conflicts"):
                fields[name].setdefault("conflicts", []).extend(item["conflicts"])

    from .intake_invoice_totals import printed_currency_totals
    for index, text, blocks in pages:
        printed = printed_currency_totals(blocks)
        for key, (x, y, raw, value) in printed:
            _append_candidate(fields, key, _money(str(value)), f"pdf:printed-total:page{index}", raw,
                              {"page": index, "x": x, "y": y})
        _invoice_columns(fields, blocks, index)
        merge_page(extract_text_fields(text, f"pdf:text:page{index}"))

    # 续页仅在明确重复同一订单号时提供金额。页序或相同商户不能证明订单归属。
    order = fields.get("order_no", {})
    if fields.get("merchant_receipt") and not order.get("conflicts") and order.get("value"):
        for index, text, _ in pages:
            repeated = re.findall(r"(?im)^Order ID\s*:\s*([A-Z0-9]{6,30})[ \t]*$", text)
            if repeated != [order["value"]]:
                continue
            paid = re.search(r"(?im)^Billing and Payment[ \t]*\r?\n(?:[^\n]*\n){0,4}?"
                             r"PayPal[ \t]*\r?\n[ \t]*(USD|US\$|\$)[ \t]*([0-9,]+\.[0-9]{2})[ \t]*$", text)
            if paid:
                for key, value in (("receipt_total", _money(paid[2])), ("payment_provider", "PayPal"),
                                   ("receipt_currency", "$" if paid[1] == "$" else "USD")):
                    _append_candidate(fields, key, value, f"pdf:text:page{index}", paid[0],
                                      {"page": index, "start": paid.start(), "end": paid.end()})

    def complete():
        label = fields.get("attachment_type", {}).get("value")
        if label in {"税收缴款凭证", "费用报销单", "委托代领授权书", "费用分割单", "分割结算确认单"}:
            return "total_amount" in fields
        if "invoice_no" in fields:
            return {"issued_on", "total_amount", "buyer_tax_id", "seller_tax_id"} <= fields.keys()
        if label == "出行行程单":
            return {"total_amount", "service_from", "service_until"} <= fields.keys()
        return label == "银行回单" and {"transaction_amount", "transaction_on", "payer_name", "payee_name"} <= fields.keys()

    total = fields.get("total_amount", {})
    if "invoice_no" in fields and total.get("value") and not total.get("conflicts"):
        from .intake_invoice_totals import text_totals
        for index, page_text, _ in pages:
            matched = text_totals(page_text, Decimal(total["value"]))
            if matched:
                net, tax, basis, raw = matched
                source = f"pdf:{basis}:page{index}"
                _append_candidate(fields, "net_amount", _money(str(net)), source, raw)
                _append_candidate(fields, "tax_amount", _money(str(tax)), source, raw)
                if basis == "explicit-exempt-lines":
                    _append_candidate(fields, "tax_display", "免税", source, raw)

    _complete_amounts(fields)

    def needs_tax():
        return ("invoice_no" in fields and "tax_amount" not in fields
                and fields.get("tax_display", {}).get("value") != "星号")

    if scan and (not complete() or needs_tax()):
        # 封面、缺文本层或税额未读出时，只补扫前三页。
        try:
            import pypdfium2 as pdfium
            document = pdfium.PdfDocument(str(path))
            for index in range(min(len(document), 3)):
                page = document[index]
                width, height = page.get_size()
                if width * height * 4 > 10_000_000:
                    continue
                image = page.render(scale=2).to_pil()
                scanned = _ocr_fields(image, f"pdf:ocr:page{index+1}")
                if not complete():
                    merge_page(scanned)
                elif all(key in fields and key in scanned and not fields[key].get("conflicts")
                         and not scanned[key].get("conflicts") and fields[key]["value"] == scanned[key]["value"]
                         for key in ("invoice_no", "total_amount")):
                    # 文本层票号和总额已经可读，只合并同票同额的税务字段。
                    merge_page({key: scanned[key] for key in
                                ("net_amount", "tax_amount", "tax_rate", "tax_display") if key in scanned})
                _complete_amounts(fields)
                if complete() and not needs_tax():
                    break
        except Exception:
            pass
    _complete_amounts(fields)
    return fields


def extract_ofd_fields(content: bytes) -> dict:
    """Read bounded XML members only. Other OFD layers remain for manual review."""
    fields = {}
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            all_members = archive.infolist()
            if (len(all_members) > MAX_OFD_MEMBERS
                    or sum(item.file_size for item in all_members) > MAX_OFD_UNCOMPRESSED):
                return {}
            members = [item for item in archive.infolist()
                       if item.filename.lower().endswith(".xml") and item.file_size <= MAX_OFD_XML]
            for item in members[:20]:
                if item.compress_size == 0 or item.file_size > 100 * item.compress_size:
                    continue
                data = archive.read(item, pwd=None)
                for key, value in extract_xml_fields(data).items():
                    if key not in fields:
                        fields[key] = value
                    elif fields[key]["value"] != value["value"]:
                        fields[key].setdefault("conflicts", []).append(value)
    except (zipfile.BadZipFile, RuntimeError, ValueError):
        return {}
    return fields


def attachment_kind(document_type: str) -> str:
    return {"invoice": "invoice", "payment": "receipt", "contract": "contract",
            "tax_payment": "tax_payment"}.get(document_type, "other")


def _document_type(fields: dict, warnings: list) -> str:
    title = fields.get("attachment_type", {})
    label = title.get("value")
    invoice = bool({"invoice_no", "invoice_code"} & fields.keys())
    if title.get("conflicts") or (invoice and label in {"银行回单", "税收缴款凭证", "订单", "合同", "支付记录", "验收入库", "出行行程单"}):
        warnings.append("附件类型冲突，请核对或拆分原件")
        return "unknown"
    if label == "出行行程单":
        return "travel_itinerary"
    if label == "记账凭证副本":
        return "journal_reference"
    if label in {"费用分割单", "分割结算确认单"}:
        if invoice or "transaction_no" in fields or "transaction_amount" in fields:
            warnings.append("分割资料与其他原件混排，请分开上传")
            return "unknown"
        return "expense_split" if label == "费用分割单" else "split_settlement"
    if label == "委托代领授权书":
        if invoice or "transaction_no" in fields or "transaction_amount" in fields:
            warnings.append("委托书与其他原件混排，请拆分后上传")
            return "unknown"
        return "claim_authorization"
    if label == "费用报销单":
        if invoice:
            warnings.append("报销单和发票混排，请分开上传")
            return "unknown"
        return "expense_claim"
    if label == "验收入库" or (not label and "acceptance_no" in fields and not invoice):
        return "acceptance"
    if label == "零售小票":
        warnings.append("零售小票仅作辅助材料，请核对原币金额、千位符及币种，不自动折算记账")
        return "retail_receipt"
    if label == "银行回单":
        if {"transaction_amount", "transaction_on"} <= fields.keys():
            return "payment"
        warnings.append("回单缺少交易日期或金额")
        return "payment_proof"
    if invoice:
        return "invoice"
    if label:
        return {"税收缴款凭证": "tax_payment", "订单": "order", "合同": "contract",
                "支付记录": "payment_proof", "铁路电子客票": "ticket", "航空行程单": "ticket"}[label]
    if "transaction_amount" in fields:
        return "payment_proof"
    if "order_no" in fields:
        return "order"
    if {"seller_tax_id", "buyer_tax_id"} & fields.keys() or {
            "seller_name", "buyer_name", "total_amount"} <= fields.keys():
        return "invoice"
    return "unknown"


def recognize(path: Path, kind: str) -> tuple[dict, str, list]:
    if kind == "xlsx":
        from .intake_manifest import recognize_manifest
        return recognize_manifest(path)
    if kind == "docx":
        with zipfile.ZipFile(path) as archive:
            body = _docx_text(archive)
        fields = extract_text_fields(body or "", "docx:word/document.xml")
        warnings = validation_warnings(fields)
        if _document_type(fields, warnings) != "contract":
            return fields, "unknown", warnings + ["Word 正文未识别为合同，请核对原件"]
        warnings.append("Word 正文仅供预填，请核对签署版、修订与表格内容")
        return fields, "contract", warnings
    if kind == "xml":
        fields = extract_xml_fields(path.read_bytes())
    elif kind == "ofd":
        fields = extract_ofd_fields(path.read_bytes())
    elif kind == "pdf":
        fields = extract_pdf_fields(path)
    else:
        fields = extract_image_fields(path)
    warnings = validation_warnings(fields) if fields else ["未提取出可确认字段，请人工核对原件"]
    return fields, _document_type(fields, warnings), warnings


def ingest(db: Session, content: bytes, filename: str, *, batch_id: int | None = None) -> tuple[IntakeDocument, bool]:
    file_type = detect_file_type(content)
    if file_type is None:
        raise ValueError("暂不支持该文件格式或文件头不符")
    digest = hashlib.sha256(content).hexdigest()
    tenant_id = get_current_tenant() or 1
    prior = db.scalar(select(IntakeDocument).where(
        IntakeDocument.tenant_id == tenant_id, IntakeDocument.sha256 == digest))
    if prior:
        return prior, True
    stored = attach_svc.store_bytes(f"intake/{tenant_id}", filename, content)
    try:
        fields, document_type, warnings = recognize(stored, file_type)
        if batch_id is not None:
            # OCR 之后才锁定批次；结束批次与写入新原件互斥，避免产生无批次孤件。
            from .intake_models import IntakeBatch
            from fastapi import HTTPException
            status = db.scalar(select(IntakeBatch.status).where(
                IntakeBatch.tenant_id == tenant_id, IntakeBatch.id == batch_id).with_for_update())
            if status != "open":
                raise HTTPException(409, "收集批次已结束或已不存在")
        document = IntakeDocument(
            tenant_id=tenant_id, batch_id=batch_id, sha256=digest, original_name=Path(filename).name[:255],
            stored_path=str(stored), mime_type=FILE_TYPES[file_type], size_bytes=len(content),
            document_type=document_type, extracted_fields=fields,
            warnings=warnings,
        )
        db.add(document)
        db.commit()
    except IntegrityError:
        db.rollback()
        stored.unlink(missing_ok=True)
        prior = db.scalar(select(IntakeDocument).where(
            IntakeDocument.tenant_id == tenant_id, IntakeDocument.sha256 == digest))
        if prior is not None:
            return prior, True
        raise
    except Exception:
        db.rollback()
        stored.unlink(missing_ok=True)
        raise
    # 提交已成功，后续读取失败也不能删除已归档的原件。
    db.refresh(document)
    return document, False
