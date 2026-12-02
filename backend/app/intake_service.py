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
}
OCR_LOCK = threading.Lock()
MAX_OFD_MEMBERS = 200
MAX_OFD_UNCOMPRESSED = 20 * 1024 * 1024
MAX_OFD_XML = 2 * 1024 * 1024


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
                members = archive.infolist()
                if (len(members) <= MAX_OFD_MEMBERS
                        and sum(item.file_size for item in members) <= MAX_OFD_UNCOMPRESSED
                        and "OFD.xml" in archive.namelist()):
                    return "ofd"
        except zipfile.BadZipFile:
            pass
    if content.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<?xml"):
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
    if name in {"total_amount", "tax_amount", "net_amount"}:
        return _money(raw)
    if name == "tax_rate":
        return _rate(raw)
    if name == "issued_on":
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
    """只用两个明确票面金额反推第三项，不按单一税率编造金额。"""
    if "net_amount" in fields or not {"total_amount", "tax_amount"} <= fields.keys():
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
    warnings = [f"{name} 存在多个不同识别值，请核对原件"
                for name, item in fields.items() if item.get("conflicts")]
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
    values: dict[str, list[str]] = {}
    for element in root.iter():
        name = element.tag.rsplit("}", 1)[-1].lower()
        value = (element.text or "").strip()
        if value:
            values.setdefault(name, []).append(value)
    names = {
        "invoice_no": ("fphm", "invoiceno", "invoice_no", "invoicenumber"),
        "invoice_code": ("fpdm", "invoicecode", "invoice_code"),
        "issued_on": ("kprq", "issuedate", "issue_date", "invoicedate"),
        "total_amount": ("jshj", "totalamount", "total_amount", "amountwithtax"),
        "net_amount": ("hjje", "netamount", "amountwithouttax", "amountnotax"),
        "tax_amount": ("se", "taxamount", "tax_amount", "totaltax"),
        "tax_rate": ("sl", "taxrate", "tax_rate"),
        "seller_tax_id": ("xfsh", "xfnsrsbh", "sellertaxid", "seller_tax_id"),
        "buyer_tax_id": ("gfsh", "gfnsrsbh", "buyertaxid", "buyer_tax_id"),
        "seller_name": ("xfmc", "sellername", "seller_name"),
        "buyer_name": ("gfmc", "buyername", "buyer_name"),
        "description": ("spmc", "xmmc", "projectname", "itemname", "goodsname"),
        "service_period": ("fwsq", "serviceperiod", "service_period"),
    }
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


def extract_text_fields(text: str, source: str) -> dict:
    """从 PDF 文本层或 OCR 文本提取字段；位置是输入文本的字符区间。"""
    text = text[:100_000]
    money = r"(?:CNY|RMB|[¥￥])?\s*([0-9,]+(?:\.[0-9]{1,2})?)"
    patterns = {
        "invoice_no": r"(?:发票号码|发票号)\s*[:：]?\s*([0-9]{8,20})",
        "invoice_code": r"发票代码\s*[:：]?\s*([0-9]{10,12})",
        "issued_on": r"(?:开票日期|开具日期)\s*[:：]?\s*((?:20\d{2})\s*[-/年.]\s*\d{1,2}\s*[-/月.]\s*\d{1,2}\s*日?)",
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
        "transaction_amount": rf"交易金额\s*(?:[（(]小写[）)])?\s*[:：]?\s*{money}",
        "transaction_on": r"交易日期\s*[:：]?\s*((?:20\d{2})\s*[-/年.]\s*\d{1,2}\s*[-/月.]\s*\d{1,2}\s*日?)",
    }
    fields = {}
    for name, pattern in patterns.items():
        for match in list(re.finditer(pattern, text, flags=re.I))[:20]:
            if name == "total_amount" and "交易金额" in text[text.rfind("\n", 0, match.start()) + 1:match.end()]:
                # 回单“交易金额(小写)”不是发票价税合计。
                continue
            raw = match.group(1).strip()
            value = (_money(raw) if name.endswith("amount") else
                     _rate(raw) if name == "tax_rate" else
                     _date(raw) if name in {"issued_on", "transaction_on"} else
                     _period(raw) if name == "service_period" else raw)
            if value is not None:
                _append_candidate(fields, name, value, source, match.group(0),
                                  {"start": match.start(), "end": match.end()})
    # 数电票的 PDF/OCR 项目明细常直接以星号开头，不再重复“项目名称：”。
    # 只取带星号的项目行及紧随的一行中文续行，避免将整张票据抬头当成业务摘要。
    if "description" not in fields:
        item = re.search(r"(?m)^[ \t]*[*＊][^\r\n]{2,100}(?:\r?\n[ \t]*[\u4e00-\u9fff]{2,25})?", text)
        if item:
            description = " ".join(item.group(0).split())[:200]
            _append_candidate(fields, "description", description, source, item.group(0),
                              {"start": item.start(), "end": item.end()})
    if "service_period" not in fields and "description" in fields:
        description = fields["description"]["value"]
        match = re.search(r"(20\d{2}\s*年\s*\d{1,2}\s*月)(?:份)?.{0,12}?(?:通讯|租赁|服务|油|账户管理)费", description)
        if match and (period := _period(match.group(1))):
            _append_candidate(fields, "service_period", period, source,
                              match.group(0), fields["description"].get("position"))
    _complete_amounts(fields)
    return fields


@lru_cache(maxsize=1)
def _ocr_engine():
    from rapidocr import RapidOCR
    return RapidOCR()


def _ocr_image(image) -> str:
    """RapidOCR is optional; an unavailable engine leaves the original for review."""
    try:
        import numpy as np
        import rapidocr  # noqa: F401
    except ImportError:
        return ""
    try:
        with OCR_LOCK:
            result = _ocr_engine()(np.asarray(image.convert("RGB")))
        return "\n".join(str(line) for line in (getattr(result, "txts", None) or []))
    except Exception:
        return ""


def extract_image_fields(path: Path) -> dict:
    try:
        from PIL import Image
        with Image.open(path) as image:
            if image.width * image.height > 40_000_000:
                return {}
            text = _ocr_image(image)
    except Exception:
        return {}
    return extract_text_fields(text, "image:ocr")


def extract_pdf_fields(path: Path) -> dict:
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        pages = [(index, page.extract_text() or "") for index, page in enumerate(reader.pages[:5], 1)]
    except Exception:
        return {}
    fields = {}
    for index, text in pages:
        for name, item in extract_text_fields(text, f"pdf:text:page{index}").items():
            if name not in fields:
                fields[name] = item
            elif fields[name]["value"] != item["value"]:
                fields[name].setdefault("conflicts", []).append(item)
    # 有文本层的发票也可能只包含抬头或抽取顺序混乱；关键字段缺失时补一次 OCR。
    if ({"invoice_no", "issued_on", "total_amount"} <= fields.keys()
            or ({"transaction_amount", "transaction_on"} <= fields.keys()
                and "invoice_no" not in fields)):
        _complete_amounts(fields)
        return fields
    try:
        import pypdfium2 as pdfium
        document = pdfium.PdfDocument(str(path))
        if len(document) == 0:
            return fields
        page = document[0]
        width, height = page.get_size()
        if width * height * 4 > 40_000_000:
            return fields
        image = page.render(scale=2).to_pil()
        for name, item in extract_text_fields(_ocr_image(image), "pdf:ocr:page1").items():
            if name not in fields:
                fields[name] = item
            elif fields[name]["value"] != item["value"]:
                fields[name].setdefault("conflicts", []).append(item)
        _complete_amounts(fields)
        return fields
    except Exception:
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


def ingest(db: Session, content: bytes, filename: str) -> tuple[IntakeDocument, bool]:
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
        if file_type == "xml":
            fields = extract_xml_fields(content)
        elif file_type == "pdf":
            fields = extract_pdf_fields(stored)
        elif file_type == "ofd":
            fields = extract_ofd_fields(content)
        else:
            fields = extract_image_fields(stored)
        warnings = validation_warnings(fields) if fields else ["未提取出可确认字段，请人工核对原件"]
        invoice_markers = {"invoice_no", "invoice_code", "seller_tax_id", "buyer_tax_id"}
        is_invoice = bool(invoice_markers & fields.keys()) or (
            "seller_name" in fields and "buyer_name" in fields and "total_amount" in fields)
        document = IntakeDocument(
            tenant_id=tenant_id, sha256=digest, original_name=Path(filename).name[:255],
            stored_path=str(stored), mime_type=FILE_TYPES[file_type], size_bytes=len(content),
            document_type=("invoice" if is_invoice else "payment"
                           if {"transaction_amount", "transaction_on"} <= fields.keys()
                           else "unknown"), extracted_fields=fields,
            warnings=warnings,
        )
        db.add(document)
        db.commit()
        db.refresh(document)
        return document, False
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
