"""智能收集第一阶段：可信文件检测、判重和可解释字段提取。"""
import hashlib
import re
import zipfile
import threading
from io import BytesIO
from functools import lru_cache
from datetime import date
from decimal import Decimal, InvalidOperation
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
        return str(amount.quantize(Decimal("0.01")))
    except (InvalidOperation, ValueError):
        return None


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
    values = {}
    for element in root.iter():
        name = element.tag.rsplit("}", 1)[-1].lower()
        value = (element.text or "").strip()
        if value:
            values.setdefault(name, value)
    names = {
        "invoice_no": ("fphm", "invoiceno", "invoice_no"),
        "issued_on": ("kprq", "issuedate", "issue_date"),
        "total_amount": ("jshj", "totalamount", "total_amount"),
        "tax_amount": ("se", "taxamount", "tax_amount"),
        "seller_tax_id": ("xfsh", "sellertaxid", "seller_tax_id"),
        "buyer_tax_id": ("gfsh", "buyertaxid", "buyer_tax_id"),
        "seller_name": ("xfmc", "sellername", "seller_name"),
        "buyer_name": ("gfmc", "buyername", "buyer_name"),
    }
    fields = {}
    for field_name, aliases in names.items():
        for alias in aliases:
            if alias in values:
                original = values[alias]
                value = original
                if field_name in ("total_amount", "tax_amount"):
                    value = _money(original)
                elif field_name == "issued_on":
                    try:
                        value = date.fromisoformat(original[:10].replace("/", "-")).isoformat()
                    except ValueError:
                        value = None
                if value is not None:
                    fields[field_name] = _field(value, f"xml:{alias}", original)
                break
    return fields


def extract_text_fields(text: str, source: str) -> dict:
    """从可定位的文本中提取少量高确定性字段。"""
    patterns = {
        "invoice_no": r"(?:发票号码|发票号)\s*[:：]?\s*([0-9]{8,20})",
        "total_amount": r"(?:价税合计|小写)\s*[:：]?\s*[¥￥]?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
        "tax_amount": r"(?:税额|税款)\s*[:：]?\s*[¥￥]?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
    }
    fields = {}
    for name, pattern in patterns.items():
        match = re.search(pattern, text)
        if match:
            value = _money(match.group(1)) if name.endswith("amount") else match.group(1)
            if value is not None:
                fields[name] = _field(value, source, match.group(0))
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
        text = "\n".join((page.extract_text() or "") for page in reader.pages[:5])
    except Exception:
        return {}
    if text.strip():
        return extract_text_fields(text, "pdf:text")
    try:
        import pypdfium2 as pdfium
        document = pdfium.PdfDocument(str(path))
        if len(document) == 0:
            return {}
        page = document[0]
        width, height = page.get_size()
        if width * height * 4 > 40_000_000:
            return {}
        image = page.render(scale=2).to_pil()
        return extract_text_fields(_ocr_image(image), "pdf:ocr:page1")
    except Exception:
        return {}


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
                fields.update({key: value for key, value in extract_xml_fields(data).items()
                               if key not in fields})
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
        warnings = [] if fields else ["未提取出可确认字段，请人工核对原件"]
        document = IntakeDocument(
            tenant_id=tenant_id, sha256=digest, original_name=Path(filename).name[:255],
            stored_path=str(stored), mime_type=FILE_TYPES[file_type], size_bytes=len(content),
            document_type="invoice" if fields else "unknown", extracted_fields=fields,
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
