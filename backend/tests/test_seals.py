"""电子印章的图片隔离、备份恢复及 A4 PDF 可见性。"""
import io
import json
import zipfile

from PIL import Image, ImageDraw
from reportlab.lib.units import mm
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import ledger_pdf, models, report_pdf, reports_cn, seals
from app.database import Base
from app.routers import data_io
from app.tenant import install_tenant_isolation, set_current_tenant


def _session():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    return Session(engine)


def test_seals_are_cropped_printed_and_backed_up():
    install_tenant_isolation()
    source = Image.new("RGB", (400, 200), "white")
    pen = ImageDraw.Draw(source)
    pen.rectangle((30, 30, 160, 160), outline="red", width=10)
    pen.ellipse((230, 30, 360, 160), outline="red", width=10)
    image = io.BytesIO()
    source.save(image, "JPEG")
    finance = seals.prepare_seal(image.getvalue(), "top_left")
    company = seals.prepare_seal(image.getvalue(), "top_right")
    assert Image.open(io.BytesIO(finance)).mode == "RGBA"
    assert Image.open(io.BytesIO(company)).getbbox()
    assert Image.open(io.BytesIO(finance)).getpixel((50, 50))[3] == 0

    db = _session()
    set_current_tenant(1)
    try:
        db.add(models.Tenant(id=1, name="测试企业"))
        db.add(models.CompanyInfo(name="测试企业"))
        db.add_all([models.CompanySeal(kind=kind, image_data=data, sha256=seals.digest(data))
                    for kind, data in (("finance", finance), ("company", company))])
        db.commit()
        assert seals.pdf_seal(db, "finance").drawWidth == 22 * mm
        assert seals.pdf_seal(db, "finance").drawHeight == 22 * mm
        assert seals.pdf_seal(db, "company").drawWidth == 42 * mm
        assert seals.pdf_seal(db, "company").drawHeight == 42 * mm
        period = reports_cn.build_period("month", 2026, 12, None)
        report = report_pdf.build_report_pdf(db, period)
        ledger = ledger_pdf.build_ledger_pdf(db, "general", period)
        assert report.startswith(b"%PDF") and b"/Subtype /Image" in report
        assert ledger.startswith(b"%PDF") and b"/Subtype /Image" in ledger
        backup = data_io.build_backup_zip(db)
        with zipfile.ZipFile(io.BytesIO(backup)) as zf:
            payload = json.loads(zf.read("data.json"))
            assert payload["version"] == 28
            assert zf.read("seals/1/finance.png") == finance
            assert zf.read("seals/1/company.png") == company
        db.close()

        restored = _session()
        with zipfile.ZipFile(io.BytesIO(backup)) as zf:
            data_io._restore(restored, zf, payload)
        assert seals.get_seal(restored, "finance").image_data == finance
        assert seals.get_seal(restored, "company").image_data == company
        restored.close()
    finally:
        set_current_tenant(None)
