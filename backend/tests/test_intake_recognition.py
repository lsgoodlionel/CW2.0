"""Receipt recognition keeps origin evidence across OFD and image paths."""
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from app.intake_service import detect_file_type, extract_image_fields, extract_ofd_fields


def test_ofd_xml_invoice_fields_and_archive_detection():
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("OFD.xml", "<ofd/>")
        archive.writestr("Doc_0/Invoice.xml", "<Invoice><Fphm>12345678</Fphm><Jshj>800.00</Jshj></Invoice>")
    content = buffer.getvalue()
    assert detect_file_type(content) == "ofd"
    fields = extract_ofd_fields(content)
    assert fields["invoice_no"]["value"] == "12345678"
    assert fields["total_amount"]["source"].startswith("xml:")


def test_image_ocr_field_preserves_text_and_source(tmp_path: Path):
    path = tmp_path / "invoice.png"
    Image.new("RGB", (10, 10), "white").save(path)
    with patch("app.intake_service._ocr_image", return_value="发票号码：12345678\n价税合计 ¥800.00"):
        fields = extract_image_fields(path)
    assert fields["invoice_no"]["source"] == "image:ocr"
    assert fields["total_amount"]["value"] == "800.00"
    assert "价税合计" in fields["total_amount"]["original_text"]


def test_ofd_rejects_excessive_uncompressed_members():
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("OFD.xml", "<ofd/>")
        archive.writestr("Doc_0/Invoice.xml", "<Invoice><Jshj>800.00</Jshj></Invoice>")
        archive.writestr("large.bin", b"x" * (20 * 1024 * 1024 + 1))
    content = buffer.getvalue()
    assert detect_file_type(content) is None
    assert extract_ofd_fields(content) == {}
