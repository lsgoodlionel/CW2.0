"""Receipt recognition keeps origin evidence across OFD and image paths."""
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from app.intake_service import (
    detect_file_type, extract_image_fields, extract_ofd_fields,
    extract_pdf_fields, extract_text_fields, extract_xml_fields, validation_warnings,
)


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


def test_structured_invoice_gross_tax_and_explicit_service_period():
    fields = extract_xml_fields('''<?xml version="1.0" encoding="utf-8"?>
    <Invoice><Fphm>12345678</Fphm><Kprq>2026-07-10</Kprq>
    <Jshj>40000.00</Jshj><Se>396.04</Se><Sl>1%</Sl>
    <Xfsh>913100000000000001</Xfsh><Gfsh>913100000000000002</Gfsh>
    <Xfmc>Example Seller</Xfmc><Gfmc>Example Buyer</Gfmc>
    <Spmc>2026年7月服务费</Spmc><Spmc>Additional Service</Spmc>
    </Invoice>'''.encode())
    assert fields["total_amount"]["value"] == "40000.00"
    assert fields["net_amount"]["value"] == "39603.96"
    assert fields["net_amount"]["source"] == "derived:total-minus-tax"
    assert fields["tax_amount"]["value"] == "396.04"
    assert fields["tax_rate"]["value"] == "0.01"
    assert fields["issued_on"]["value"] == "2026-07-10"
    assert fields["service_period"]["value"] == "2026-07"
    assert "Additional Service" in fields["description"]["value"]
    assert validation_warnings(fields) == []


def test_text_fields_keep_positions_and_do_not_infer_business_date():
    text = ("发票号码：12345678\n开票日期：2026年7月10日\n"
            "销售方名称：甲方科技有限公司\n销售方税号：913100000000000001\n"
            "购买方名称：乙方公司\n购买方税号：913100000000000002\n"
            "项目名称：2026年6月服务器租赁费\n价税合计：￥800.00\n税额：0.00\n税率：0%")
    fields = extract_text_fields(text, "image:ocr")
    assert fields["issued_on"]["value"] == "2026-07-10"
    assert "business_date" not in fields and "occurred_on" not in fields
    assert fields["service_period"]["value"] == "2026-06"
    assert fields["seller_name"]["value"] == "甲方科技有限公司"
    assert fields["buyer_tax_id"]["value"] == "913100000000000002"
    assert text[fields["total_amount"]["position"]["start"]:
                fields["total_amount"]["position"]["end"]] == fields["total_amount"]["original_text"]


def test_bank_receipt_uses_transaction_fields_without_invoice_assumptions():
    fields = extract_text_fields("交易日期：2026年11月23日\n交易金额(小写)：CNY800.00", "pdf:text:page1")
    assert fields["transaction_on"]["value"] == "2026-11-23"
    assert fields["transaction_amount"]["value"] == "800.00"
    assert "issued_on" not in fields and "total_amount" not in fields


def test_conflicting_structured_amounts_are_exposed_for_review():
    fields = extract_xml_fields(b'''<?xml version="1.0"?><Invoice>
    <Jshj>800.00</Jshj><TotalAmount>900.00</TotalAmount><Se>0.00</Se>
    </Invoice>''')
    assert fields["total_amount"]["value"] == "800.00"
    assert fields["total_amount"]["conflicts"][0]["value"] == "900.00"
    assert any("total_amount" in warning for warning in validation_warnings(fields))


def test_pdf_text_layer_with_missing_amount_is_complemented_by_ocr():
    page = SimpleNamespace(extract_text=lambda **kwargs: "发票号码：12345678\n开票日期：2026年10月1日")
    render_page = SimpleNamespace(get_size=lambda: (600, 800),
                                  render=lambda scale: SimpleNamespace(to_pil=lambda: object()))
    pdf = SimpleNamespace(pages=[page])
    # Pdfium 文档支持下标；使用小型假对象避免测试下载真实票样。
    class RasterDocument:
        def __len__(self):
            return 1

        def __getitem__(self, index):
            return render_page

    with patch("pypdf.PdfReader", return_value=pdf), \
         patch("pypdfium2.PdfDocument", return_value=RasterDocument()), \
         patch("app.intake_service._ocr_image", return_value="(小写)¥800.00"):
        fields = extract_pdf_fields(Path("synthetic.pdf"))
    assert fields["invoice_no"]["source"] == "pdf:text:page1"
    assert fields["total_amount"]["value"] == "800.00"
    assert fields["total_amount"]["source"] == "pdf:ocr:page1"


def test_invoice_columns_ignore_stream_order_and_ambiguous_id():
    from app.intake_service import _invoice_columns
    fields = {}
    blocks = [(300,300,"销"), (10,300,"购"), (300,260,"纳税人识别号"),
              (10,260,"纳税人识别号"), (420,267,"A"*18), (120,267,"B"*18),
              (45,296,"买方公司"), (420,267,"C"*18)]
    _invoice_columns(fields, blocks, 1)
    assert fields["buyer_tax_id"]["value"] == "B"*18
    assert fields["buyer_name"]["value"] == "买方公司"
    assert "seller_tax_id" not in fields


def test_bank_receipt_requires_title_and_keeps_transaction_evidence():
    from app.intake_service import _document_type, attachment_kind
    raw = ("交易日期：2026年09月03日\n交易金额(小写)：CNY1,200.00\n"
           "收款人：供应商\n付款人：本公司\n交易摘要：采购款\n订单号：AB123456")
    fields = extract_text_fields("出 账 回 单\n" + raw, "pdf:text")
    assert _document_type(fields, []) == "payment"
    assert fields["transaction_amount"]["value"] == "1200.00"
    assert fields["payee_name"]["value"] == "供应商"
    assert fields["description"]["value"] == "采购款"
    assert fields["order_no"]["value"] == "AB123456"
    for title in ("微信支付", "转账失败", ""):
        assert attachment_kind(_document_type(extract_text_fields(title+raw, "ocr"), [])) == "other"
    assert "transaction_amount" not in extract_text_fields("交易金额：1,20.00", "ocr")


def test_ticket_order_and_tax_payment_keep_distinct_amount_semantics():
    from app.intake_service import _document_type
    for raw, expected, amount in (
        ("航空运输电子客票行程单\n发票号码：12345678\n票价：CNY 900\n合计：CNY 950", "invoice", "950.00"),
        ("铁路电子客票\n票价：￥139.50", "ticket", "139.50"),
        ("订单详情\n订单号：O123456\n实付金额：400", "order", "400.00"),
        ("税收完税证明\n实缴税额合计：120.00", "tax_payment", "120.00"),
    ):
        fields = extract_text_fields(raw, "pdf:text")
        assert _document_type(fields, []) == expected
        assert fields["total_amount"]["value"] == amount
        assert "tax_amount" not in fields


def test_docx_contract_split_runs_and_rejection_of_unsafe_packages(tmp_path):
    from app.intake_service import FILE_TYPES, recognize

    path = tmp_path / "upload.bin"

    def write(title, prefix="", extra=None):
        with ZipFile(path, "w") as package:
            package.writestr("[Content_Types].xml", '<Types><Override PartName="/word/document.xml" '
                             f'ContentType="{FILE_TYPES["docx"]}.main+xml"/></Types>')
            package.writestr("word/document.xml", prefix +
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'<w:body><w:p><w:r><w:t>{title}</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>合同编</w:t></w:r><w:r><w:t>号：AB123456</w:t></w:r></w:p>'
                '</w:body></w:document>')
            if extra:
                package.writestr(extra, b"")
        return detect_file_type(path.read_bytes())

    assert write("租赁合同") == "docx"
    fields, kind, warnings = recognize(path, "docx")
    assert kind == "contract" and fields["contract_no"]["value"] == "AB123456" and warnings
    assert write("银行回单") == "docx"
    assert recognize(path, "docx")[1] == "unknown"
    assert write("租赁合同", prefix="<!DOCTYPE document>") is None
    assert write("租赁合同", extra="word/vbaProject.bin") is None



def test_tax_table_title_after_body_and_late_fee():
    from app.intake_service import validation_warnings
    text = ("纳税人识别号 ABCDE1234567890123\n"
            "001 印花税 买卖合同 2026-01-01至2026-03-31 2026-04-12 15.20\n"
            "金额合计 （大写）示例 ¥15.20\n" + " " * 330 +
            "中 华 人 民 共 和 国\n税 收 完 税 证 明")
    fields = extract_text_fields(text, "pdf:text:page1")
    assert fields["tax_type"]["value"] == "印花税"
    assert fields["occurred_on"]["value"] == "2026-04-12"
    assert not validation_warnings(fields)
    assert validation_warnings(extract_text_fields(text.replace("买卖合同", "滞纳金"), "pdf:text:page1"))


def test_cover_page_with_no_fields_uses_bounded_ocr_on_details():
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    page = SimpleNamespace(extract_text=lambda **kwargs: "")
    pdf = SimpleNamespace(pages=[page, page, page, page])
    render_page = SimpleNamespace(get_size=lambda: (300, 300),
                                  render=lambda **kwargs: SimpleNamespace(to_pil=lambda: object()))
    class RasterDocument:
        def __len__(self):
            return 4

        def __getitem__(self, index):
            return render_page

    ocr = Mock(side_effect=[
        '仅有封面',
        '网约车行程单\n行程时间：2026-09-01 至 2026-09-02\n行程总金额：101.69元',
    ])
    with patch('pypdf.PdfReader', return_value=pdf), \
         patch('pypdfium2.PdfDocument', return_value=RasterDocument()), \
         patch('app.intake_service._ocr_image', ocr):
        fields = extract_pdf_fields(Path('synthetic.pdf'))
    assert ocr.call_count == 2
    assert fields['total_amount']['value'] == '101.69'
    assert fields['total_amount']['source'] == 'pdf:ocr:page2'
    assert fields['service_period']['value'] == '2026-09'


def test_invoice_tax_totals_preserve_source_and_distinguish_missing_from_exempt():
    from app.intake_service import _invoice_columns

    blocks = [(10, 300, "购"), (300, 300, "销"), (30, 380, "电子发票（普通发票）"),
              (12, 210, "合计"), (287, 210, "¥"), (302, 210, "85.77"),
              (411, 210, "¥11.15"), (12, 170, "价税合计"), (450, 170, "¥96.92")]
    fields = {}
    _invoice_columns(fields, blocks, 1)
    assert fields["net_amount"]["value"] == "85.77"
    assert fields["tax_amount"]["value"] == "11.15"
    assert fields["tax_amount"]["source"] == "pdf:columns:page1"
    assert fields["currency"]["value"] == "CNY"
    fields = {}
    _invoice_columns(fields, [*blocks[:-1], (450, 170, "¥96.93")], 1)
    assert "tax_amount" not in fields

    base = "发票号码：10000001\n不含税金额：CNY 100.00\n价税合计：CNY "
    tax = extract_text_fields(base + "113.00", "pdf:text")["tax_amount"]
    assert (tax["value"], tax["source"]) == ("13.00", "derived:total-minus-net")
    assert "tax_amount" not in extract_text_fields(base + "100.00", "pdf:text")
    exempt = extract_text_fields(base + "100.00\n税率：免税", "pdf:text")["tax_amount"]
    assert (exempt["value"], exempt["source"]) == ("0.00", "derived:explicit-exempt-equal-net-gross")


def test_invoice_columns_uses_totals_not_taxable_lines_or_discount():
    from app.intake_service import _invoice_columns

    fields = {}
    blocks = [
        (300, 300, "销"), (10, 300, "购"), (30, 210, "合 计"),
        (455, 210, "85.77"), (545, 210, "11.15"),
        (30, 200, "价税合计（大写）"), (480, 200, "¥96.92"),
        (455, 232, "104.25"), (545, 232, "13.55"),
        (455, 220, "-18.48"), (545, 220, "-2.40"),
    ]
    _invoice_columns(fields, blocks, 1)
    assert fields["net_amount"]["value"] == "85.77"
    assert fields["tax_amount"]["value"] == "11.15"
    assert fields["total_amount"]["value"] == "96.92"
    fields.clear()
    blocks[4] = (545, 210, "11.14")
    _invoice_columns(fields, blocks, 1)
    assert "tax_amount" not in fields


def test_invoice_columns_reads_exemption_from_tax_column_and_zero_total():
    from app.intake_service import _invoice_columns
    fields = {}
    blocks = [(300, 300, "销"), (10, 300, "购"), (30, 210, "合计"),
              (430, 210, "45.90"), (546, 210, "0.00"),
              (30, 200, "价税合计"), (460, 200, "¥45.90"), (510, 240, "免税")]
    _invoice_columns(fields, blocks, 1)
    assert fields["tax_amount"]["value"] == "0.00"
    assert fields["tax_display"]["value"] == "免税"


def test_invoice_split_subtotal_and_signed_text_rows():
    from app.intake_service import _invoice_columns
    from app.intake_invoice_totals import text_totals

    blocks = [(300, 300, "销"), (10, 300, "购"), (30, 210, "合"), (76, 210, "计"),
              (455, 210, "85.77"), (545, 210, "11.15"),
              (30, 200, "价税合计"), (480, 200, "¥96.92")]
    fields = {}
    _invoice_columns(fields, blocks, 1)
    assert (fields["tax_amount"]["value"], fields["net_amount"]["value"]) == ("11.15", "85.77")

    table = "项 目 金额 税率/征收率 税额\n商品 104.25 13% 13.55\n折扣 -18.48 13% -2.40\n价税合计 ¥96.92"
    assert text_totals(table, Decimal("96.92"))[:3] == (
        Decimal("85.77"), Decimal("11.15"), "signed-lines")
    assert text_totals(table.replace("-2.40", "2.40"), Decimal("96.92")) is None
    assert text_totals(table, Decimal("96.91")) is None
    assert text_totals(table.replace("折扣 ", "折扣 99.00 10% 9.90\n折扣 "), Decimal("96.92")) is None


def test_invoice_text_exempt_rows_require_explicit_markers_and_exact_total():
    from app.intake_invoice_totals import text_totals
    text = "金额 税率 税额\n文具 10.00 免税 ***\n纸品 15.63 ***免税\n价税合计 25.63"
    result = text_totals(text, Decimal("25.63"))
    assert result[:3] == (Decimal("25.63"), Decimal(0), "explicit-exempt-lines")
    assert text_totals(text.replace("纸品 15.63 ***免税", "纸品 15.63 ***"), Decimal("25.63")) is None
    assert text_totals(text, Decimal("25.64")) is None


def test_invoice_gross_small_print_prefix_and_discount_subtotal():
    from app.intake_service import _invoice_columns
    fields = {}
    blocks = [(300, 300, "销"), (10, 300, "购"), (30, 230, "小 计"),
              (440, 230, "22.69"), (540, 230, "2.94"),
              (30, 220, "合"), (75, 220, "计"), (440, 220, "22.69"), (540, 220, "2.94"),
              (30, 200, "价 税 合 计（大写）"), (470, 200, "（小写）¥25.63")]
    _invoice_columns(fields, blocks, 1)
    assert [fields[k]["value"] for k in ("total_amount", "net_amount", "tax_amount")] == [
        "25.63", "22.69", "2.94"
    ]


def test_ocr_invoice_uses_subtotal_only_when_it_matches_gross():
    text = "电子发票（普通发票）\n发票号码: 12345678\n合计 ¥22.69 ¥2.94\n价税合计: ¥25.63"
    assert extract_text_fields(text, "pdf:ocr:page1")["tax_amount"]["value"] == "2.94"
    assert "tax_amount" not in extract_text_fields(text.replace("2.94", "2.93"), "pdf:ocr:page1")
