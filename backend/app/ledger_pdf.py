"""会计账簿 A4 PDF 预览与导出，与 Excel 共用账簿数据。"""
import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer, PageBreak, KeepTogether
from sqlalchemy import select

from . import ledgers, models, seals

FONT = "STSong-Light"
pdfmetrics.registerFont(UnicodeCIDFont(FONT))


def _text(value, style):
    return Paragraph(escape(str(value if value is not None else "")), style)


def build_ledger_pdf(db, ledger_type, period, account_code=None):
    page_size = landscape(A4)
    width = page_size[0] - 24*mm
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=page_size, leftMargin=12*mm, rightMargin=12*mm,
                            topMargin=10*mm, bottomMargin=10*mm, title=f"会计账簿-{period.label}")
    normal = ParagraphStyle("ledger", fontName=FONT, fontSize=7, leading=9)
    title_style = ParagraphStyle("ledgerTitle", parent=normal, fontSize=15, leading=20, alignment=1)
    company = db.scalar(select(models.CompanyInfo))
    name = company.name if company else ""
    elements = []
    types = list(ledgers.LEDGER_TYPES) if ledger_type == "all" else [ledger_type]
    for lt in types:
        data = ledgers.build_ledger(db, lt, period, account_code)
        if elements:
            elements.append(PageBreak())
        elements.extend([_text(f"{data['title']}　{period.label}", title_style), Spacer(1, 2*mm)])
        name_cell = _text(f"企业名称：{name}", normal)
        seal = seals.pdf_seal(db, "finance")
        if seal:
            # 22×22 mm 财务专用章覆盖企业名称正文。
            name_width = min(150*mm, width * .65)
            header = Table([[seals.StampedCompanyName(name, normal, seal),
                             _text(f"期间：{period.cur_start} 至 {period.cur_end}", normal)]],
                           colWidths=[name_width, width - name_width])
            header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                        ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
            elements.append(header)
        else:
            elements.extend([name_cell, _text(f"期间：{period.cur_start} 至 {period.cur_end}", normal)])
        elements.append(Spacer(1, 2*mm))
        if data.get("note"):
            elements.extend([_text(data["note"], normal), Spacer(1, 2*mm)])
        if not data["groups"]:
            elements.append(_text("本期无账簿数据", normal))
        for group in data["groups"]:
            columns = group.get("columns", data["columns"])
            sub_columns = group.get("sub_columns", data.get("sub_columns", []))
            n = len(columns)
            col_width = width / n
            heading = _text(f"科目：{group['title']}", normal)
            rows = [[_text(h, normal) for h in columns]]
            for row in group["rows"]:
                values = ledgers.row_cells(lt, row, sub_columns)
                rows.append([_text(v, normal) for v in values])
            table = Table(rows, colWidths=[col_width] * n, repeatRows=1, hAlign="LEFT")
            table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), .3, colors.HexColor("#aab3bd")),
                                       ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eff7")),
                                       ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                       ("TOPPADDING", (0, 0), (-1, -1), 2),
                                       ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
            elements.extend([heading, Spacer(1, 1*mm), table, Spacer(1, 3*mm)])

    def footer(canvas, document):
        canvas.saveState()
        canvas.setFont(FONT, 8)
        canvas.drawRightString(page_size[0] - 12*mm, 8*mm, f"第 {document.page} 页")
        canvas.restoreState()

    doc.build(elements, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
