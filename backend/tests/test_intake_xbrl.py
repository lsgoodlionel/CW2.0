from app.intake_service import _document_type, detect_file_type, extract_xml_fields


def test_mof_bank_xml_without_declaration_excludes_booked_or_foreign_evidence():
    data = b'''<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
         xmlns:b="http://xbrl.mof.gov.cn/taxonomy/2023-12-31/bker">
      <xbrli:context id="c1"/>
      <xbrli:unit id="u1"><xbrli:measure>iso4217:CNY</xbrli:measure></xbrli:unit>
      <b:Currency contextRef="c1">CNY</b:Currency>
      <b:DateOfBookkeeping contextRef="c1">2026-01-02</b:DateOfBookkeeping>
      <b:TransactionAmountInFigures contextRef="c1" unitRef="u1">150</b:TransactionAmountInFigures>
    </xbrli:xbrl>'''
    assert detect_file_type(data) == "xml"
    fields = extract_xml_fields(data)
    assert _document_type(fields, []) == "payment"
    assert fields["transaction_amount"]["value"] == "150.00"
    for before, after in (
        (b"iso4217:CNY", b"iso4217:USD"),
        (b"</xbrli:xbrl>", b"<b:InformationOfAccountingDocumentsTuple/></xbrli:xbrl>"),
        (b'contextRef="c1"', b'contextRef="c2"'),
    ):
        assert extract_xml_fields(data.replace(before, after, 1)) == {}
