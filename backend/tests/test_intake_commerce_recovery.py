"""从实际布局归纳的合成文本，不含真实票据、企业、个人或编号。"""
from app.intake_service import extract_text_fields, _document_type
from app.intake_description import merge


def test_order_discount_is_not_paid_total_and_checkout_is_not_fulfilment():
    f=extract_text_fields('''完成
订单编号：SYNORDER12345
实付款
共减¥5.10 合计¥94.90 >
支付方式
银行卡支付>
支付时间
2026-09-15 16:20:23
下单时间
2026-09-15 16:20:19''','image:ocr')
    assert f['total_amount']['value']=='94.90'
    assert f['order_paid_on']['value']=='2026-09-15'
    assert f['settlement_status']['value']=='已付款'
    assert f['order_status']['value']=='已完成'
    assert f['payment_method']['value']=='银行卡支付'
    assert _document_type(f,[])=='order'
    assert not {'payer_name','payer_account','acceptance_on','occurred_on'} & f.keys()


def test_card_original_currency_is_not_company_bank_account_or_success():
    f=extract_text_fields('''明细详情
消费
¥120.00
SYNTHETIC MERCHANT USA +120 CNY
交易卡号（末四位）
1234
交易时间
2026-09-15
原始交易金额
17.00
原始交易币种
USD
入账详情''','image:ocr')
    assert f['transaction_amount']['value']=='120.00'
    assert f['original_amount']['value']=='17.00'
    assert f['original_currency']['value']=='USD'
    assert f['transaction_on']['value']=='2026-09-15'
    assert f['card_last4']['value']=='1234'
    assert _document_type(f,[])=='payment_proof'
    assert not {'payer_name','payer_account','transaction_no','transaction_status'} & f.keys()


def test_trip_amount_and_actual_dates_not_application_date_or_payment():
    f=extract_text_fields('''合成出行-行程单
申请日期：2026-09-23
行程起止日期：2026-03-13 至 2026-03-13
共2笔行程，合计31.80元
1 行程明细 15.90
2 行程明细 15.90''','pdf:text:page1')
    assert _document_type(f,[])=='travel_itinerary'
    assert f['total_amount']['value']=='31.80'
    assert f['occurred_on']['value']=='2026-03-13'
    assert f['service_period']['value']=='2026-03'
    assert not {'buyer_name','payer_name','transaction_status','transaction_amount'} & f.keys()


def test_multiday_trip_never_picks_an_arbitrary_day():
    f=extract_text_fields('行程总计\n行程时间：2026-09-01 至 2026-10-02\n总计可开票金额40.00元','pdf:text:page1')
    assert f['total_amount']['value']=='40.00'
    assert 'occurred_on' not in f and 'service_period' not in f


def test_pdf_nested_description_retains_original_candidates_and_real_conflicts():
    a=dict(value='*交通运输服务*客运服务费 98.73 2.96 3%',source='pdf:text:page1',original_text='full table row')
    b=dict(value='*交通运输服务*客运服务费',source='pdf:ocr:page1',original_text='OCR row')
    result=merge(a,b)
    assert result['value']=='*交通运输服务*客运服务费' and 'conflicts' not in result
    assert len(result['equivalent_candidates'])==2
    assert merge(a,{**b,'value':'*交通运输服务*货运费'}) is None
    assert merge(a,{**b,'source':'pdf:ocr:page2'}) is None
    assert merge(b,b)==b


def test_foreign_order_currency_is_explicit_and_never_converted_or_assumed_paid():
    f=extract_text_fields('订单详细信息\nUS$19.99\nPayPal US$19.99\n订单号：SYNFOREIGN123\n订单日期\n2026年9月8日','image:ocr')
    assert f['total_amount']['value']=='19.99' and f['currency']['value']=='USD'
    assert f['order_date']['value']=='2026-09-08'
    assert 'transaction_on' not in f and 'settlement_status' not in f


def test_hotel_personal_payment_is_not_company_payment():
    f=extract_text_fields('订单号 SYNHOTEL123 订单金额: ¥720.00 (个人支付)\n支付方式 个人支付','pdf:text:page1')
    assert f['total_amount']['value']=='720.00'
    assert f['payment_method']['value']=='个人支付'
    assert not {'payer_name','payer_account','transaction_status','occurred_on'} & f.keys()


def test_short_description_cannot_hide_two_distinct_long_items_and_retries_are_bounded():
    a=dict(value='*办公用品*工具套装',source='pdf:ocr:page1',original_text='short')
    b=dict(value='*办公用品*工具套装甲',source='pdf:text:page1',original_text='long A',conflicts=[dict(value='*办公用品*工具套装乙',source='pdf:text:page1',original_text='long B')])
    assert merge(a,b) is None
    full=dict(value='*交通运输服务*客运服务费 98.73 2.96 3%',source='pdf:text:page1',original_text='full row')
    ocr=dict(value='*交通运输服务*客运服务费',source='pdf:ocr:page1',original_text='ocr row')
    result=merge(full,ocr)
    for _ in range(10):result=merge(result,ocr)
    assert len(result['equivalent_candidates'])<=3
    assert all('equivalent_candidates' not in c for c in result['equivalent_candidates'])


def test_itinerary_keeps_explicit_invoice_reference_and_actual_period():
    fields=extract_text_fields(
        '网约车行 程 单\n关联发票号码：12345678901234567890\n'
        '行程起止日期：2026 年 9 月 1 日 ～ 2026 年 9 月 2 日\n'
        '行程总金额：101.69元', 'pdf:ocr:page2')
    assert _document_type(fields,[]) == 'travel_itinerary'
    assert fields['reference_invoice_no']['value'] == '12345678901234567890'
    assert fields['total_amount']['value'] == '101.69'
    assert fields['service_period']['value'] == '2026-09'
    assert 'invoice_no' not in fields and 'occurred_on' not in fields and 'payer_name' not in fields


def test_ocr_order_uses_paid_row_never_discount_or_unrelated_amount():
    from app.intake_ocr_layout import supplement

    def block(text,x,y,width):
        return text, [[x,y],[x+width,y],[x+width,y+18],[x,y+18]]

    fields=extract_text_fields('订单编号 SYNORDER12345', 'image:ocr')
    blocks=[
        block('合计 ¥812.10',410,140,120),
        block('¥71.63',520,201,55),
        block('实付款',20,200,55),
        block('共减 ¥17.97',290,200,105),
        block('合计',455,200,45),
    ]
    supplement(fields,blocks,'image:ocr')
    assert fields['total_amount']['value']=='71.63'
    assert fields['total_amount']['source']=='image:ocr:paid-row'
    assert 'transaction_amount' not in fields and 'payer_name' not in fields

    missing=extract_text_fields('订单编号 SYNORDER12345', 'image:ocr')
    supplement(missing, [b for b in blocks if b[0]!='合计'], 'image:ocr')
    assert 'total_amount' not in missing


def test_ride_recognizer_salvages_missing_heading_without_treating_application_date_as_trip():
    fields=extract_text_fields(
        '享道出行\n申请日期：2026-09-23\n共 3 笔行程\n合计：¥79.30元\n上车时间 下车时间',
        'pdf:ocr:page2')
    assert _document_type(fields,[])=='travel_itinerary'
    assert fields['travel_platform']['value']=='享道'
    assert fields['total_amount']['value']=='79.30'
    assert 'occurred_on' not in fields and 'payer_name' not in fields


def _ocr_block(text, x, y, width):
    return text, [[x,y],[x+width,y],[x+width,y+18],[x,y+18]]


def test_card_original_currency_label_can_wrap_without_overwriting_bill_amount():
    from app.intake_ocr_layout import supplement
    fields=extract_text_fields("消费\n交易卡号（末四位） 1111\n原始 \n交易金额 89.00\n原始交易币种 USD",
                               "image:ocr")
    assert fields["original_amount"]["value"]=="89.00"
    assert "transaction_amount" not in fields
    supplement(fields,[_ocr_block("消费",20,40,55),_ocr_block("¥598.57",21,72,160)],"image:ocr")
    assert fields["transaction_amount"]["value"]=="598.57"
    assert fields["transaction_amount"]["source"]=="image:ocr:consumption-row"
    assert fields["currency"]["value"]=="CNY"
    assert fields["original_currency"]["value"]=="USD"
    assert not fields["transaction_amount"].get("conflicts")
    assert _document_type(fields,[])=="payment_proof"
    assert "payer_name" not in fields


def test_order_tender_row_separates_total_from_item_and_tax_without_confirming_payment():
    from app.intake_ocr_layout import supplement
    text="电子收据\n税额 US$0.99\n项目 US$9.99\nPayPal\nUS$10.98\n订单号 SYNTHETIC1234"
    fields=extract_text_fields(text,"image:ocr")
    assert fields["total_amount"].get("conflicts")
    blocks=[_ocr_block("US$0.99",480,190,82),_ocr_block("US$9.99",480,230,85),
            _ocr_block("PayPal",42,326,70),_ocr_block("US$10.98",480,328,92),
            _ocr_block("订单号",42,375,80)]
    supplement(fields,blocks,"image:ocr")
    assert fields["total_amount"]["value"]=="10.98"
    assert not fields["total_amount"].get("conflicts")
    assert {i["value"] for i in fields["total_amount"]["non_total_candidates"]}=={"0.99","9.99","10.98"}
    assert fields["currency"]["value"]=="USD"
    assert "transaction_amount" not in fields and "settlement_status" not in fields
    incomplete=extract_text_fields(text,"image:ocr")
    supplement(incomplete,[b for b in blocks if b[0]!="订单号"],"image:ocr")
    assert incomplete["total_amount"].get("conflicts")


def test_rerecognition_promotes_located_amount_and_keeps_legacy_evidence():
    from app.intake_ocr_layout import merge_located_amount
    from app.intake_service import validation_warnings

    legacy = {"value": "0.99", "source": "image:ocr", "original_text": "US$0.99"}
    total = {"value": "10.98", "source": "image:ocr:tender-row", "original_text": "US$10.98",
             "position": {"box": _ocr_block("US$10.98", 480, 328, 92)[1]},
             "non_total_candidates": [legacy]}
    updated = merge_located_amount("total_amount", legacy, total)
    assert updated == {**total, "conflicts": [legacy]}
    assert validation_warnings({"total_amount": updated})
    assert merge_located_amount("total_amount", updated, total) == updated
    other_located = {**total, "value": "11.98", "original_text": "US$11.98"}
    conflict = merge_located_amount("total_amount", updated, other_located)
    assert conflict["value"] == "10.98"
    assert [item["value"] for item in conflict["conflicts"]] == ["0.99", "11.98"]
    assert merge_located_amount("total_amount", legacy, {**total, "position": None}) is None
