from app.intake_ocr_layout import supplement


def test_columns_require_both_roles_and_balanced_total_row():
    blocks = [(s, [[x, y]]) for s, x, y in (
        ("购买方信息", 0, 10), ("销售方信息", 300, 10),
        ("名称：销售企业", 350, 12), ("名称：采购企业", 25, 12),
        ("纳税人识别号："+"A"*18, 350, 40),
        ("合", 20, 190), ("计", 120, 190), ("¥200.00", 410, 190),
        ("¥2.00", 540, 190), ("价税合计", 20, 210),
    )]
    fields = {"total_amount": {"value": "202.00"}}
    supplement(fields, blocks, "image:ocr")
    assert fields["seller_name"]["value"] == "销售企业"
    assert "buyer_tax_id" not in fields
    assert fields["tax_amount"]["value"] == "2.00"
    assert fields["tax_amount"]["position"]["box"] == [[540, 190]]
    fields = {"total_amount": {"value": "200.00"}}
    supplement(fields, blocks, "image:ocr")
    assert "tax_amount" not in fields
    fields = {}
    supplement(fields, blocks[1:], "image:ocr")
    assert not fields
