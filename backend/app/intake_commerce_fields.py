"""订单、信用卡消费及行程单的明确标签；截图状态不等于本企业银行付款。"""
from datetime import date
import calendar
import re


def supplement(fields, text, source):
    from .intake_service import _append_candidate, _money, _date
    def add(key, value, match):
        if value is not None:
            _append_candidate(fields, key, value, source, match[0], {"start":match.start(),"end":match.end()})
    day=r'(20\d{2}\s*[-年/.]\s*\d{1,2}\s*[-月/.]\s*\d{1,2}\s*日?)'
    money=r'(?:[￥¥]|CNY|RMB)?\s*(-?\d+(?:,\d{3})*(?:\.\d{1,2})?)(?![\d.])'
    # 酒店订单按入住/离店标签，住宿发票按备注中紧邻酒店名的完整日期区间。
    hotel = r'([^\s：:]{2,60}(?:酒店|宾馆|旅馆))'
    if ('invoice_type' in fields or 'invoice_no' in fields) and '住宿' in text:
        for stay in re.finditer(r'(?m)^\s*' + hotel + r'[ \t]+' + day + r'\s*[-–—至]\s*' + day, text):
            add('lodging_name', stay[1], stay)
            add('check_in', _date(stay[2]), stay)
            add('check_out', _date(stay[3]), stay)
    elif '订单号' in text and '入住日期' in text and '离店日期' in text:
        for stay in re.finditer(r'(?m)^[^\s]{1,30}[ \t]+-[ \t]+' + hotel + r'[ \t]*$', text):
            add('lodging_name', stay[1], stay)
        for key, label in (('check_in', '入住日期'), ('check_out', '离店日期')):
            for match in re.finditer(label + r'\s*[:：]?\s*' + day, text):
                add(key, _date(match[1]), match)
    # An order's checkout date is a settlement clue, never the delivery/expense date.
    if 'order_no' in fields and not 'invoice_no' in fields:
        paid_patterns = (
            r'(?:实付款|实付金额|实付总额)\s*[:：]?\s*(?:合计\s*)?' + money,
            r'实付款\s*(?:共减\s*[￥¥]\s*[\d,.]+\s*)?合计\s*' + money,
        )
        for pattern in paid_patterns:
            for m in re.finditer(pattern, text):
                add('order_paid_amount', _money(m[1]), m)
                add('total_amount', _money(m[1]), m)
        for m in re.finditer(r'订单金额\s*[:：]\s*'+money,text):
            add('order_total', _money(m[1]), m)
            if 'order_paid_amount' not in fields:
                add('total_amount', _money(m[1]), m)
        for key, label in (
            ('order_date', r'订单日期|下单日期|下单时间'),
            ('order_paid_on', r'支付时间|支付日期'),
            ('delivery_on', r'签收日期|签收时间|送达日期|送达时间'),
        ):
            for m in re.finditer(r'(?<!预计)(?:' + label + r')\s*[:：]?\s*'+day,text):
                add(key, _date(m[1]), m)
        for m in re.finditer(r'支付方式\s*[:：]?\s*([^\n\r]{1,40})',text):add('payment_method',m[1].strip(' >›'),m)
        for m in re.finditer(r'(?m)^(?:交易已完成|交易完成|已完成|完成)\s*$',text):add('order_status','已完成',m)
        if 'order_paid_on' in fields and ('实付款' in text or '实付金额' in text):
            m=re.search(r'实付款|实付金额',text);add('settlement_status','已付款',m)
        # Successful/finished status does not identify the owner of a masked card.
    if 'order_no' in fields and not 'invoice_no' in fields:
        foreign = r'(US\s*\$|USD|HKD|EUR|€)\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)(?![\d.])'
        labelled = list(re.finditer(r'(?:实付总额|订单总额|订单合计|总计|合计)\s*[:：]?\s*'+foreign,text))
        # Fallback candidates retain ambiguity when item, tax and total all appear.
        for m in labelled or re.finditer(foreign,text):
            add('total_amount',_money(m[2]),m)
            add('currency',{'US$':'USD','€':'EUR'}.get(''.join(m[1].split()),m[1]),m)
    card = re.search(r'交易卡号\s*[（(]末(?:四|4)位[）)]\s*[:：]?\s*(\d{4})(?!\d)',text)
    if card:
        add('attachment_type','支付记录',card);add('card_last4',card[1],card)
        for m in re.finditer(r'交易时间\s*[:：]?\s*'+day,text):add('transaction_on',_date(m[1]),m)
        for m in re.finditer(r'原\s*始\s*交易金额\s*[:：]?\s*'+money,text):add('original_amount',_money(m[1]),m)
        for m in re.finditer(r'原\s*始\s*交易币种\s*[:：]?\s*([A-Z]{3})(?![A-Z])',text):add('original_currency',m[1],m)
        for m in re.finditer(r'消费\s*\n?\s*[￥¥]\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)',text):add('transaction_amount',_money(m[1]),m)
        if 'transaction_amount' in fields:
            for m in re.finditer(r'(?m)^([^\n\r]{3,100})\n(?:CNY\n)?交易卡号',text):add('statement_descriptor',m[1],m)
    # 英文商户收据中，打印邮件时间、服务续期和收据日期分别处理。
    receipts = list(re.finditer(r"(?im)^Receipt[ \t]*$", text))
    apple = re.search(r"(?i)Purchases from Apple|Apple Account\s*:", text)
    orders = list(re.finditer(r"(?im)^Order ID\s*:\s*([A-Z0-9]{6,30})[ \t]*$", text))
    billing = re.search(r"(?im)^Billing and Payment[ \t]*$", text)
    issued = re.search(r"(?im)^Receipt[ \t]*\r?\n([a-z]+) (\d{1,2}), (20\d{2})[ \t]*$", text)
    receipt_day = None
    if issued:
        months = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
        try:
            receipt_day = date(int(issued[3]), months[issued[1].lower()], int(issued[2]))
        except (ValueError, KeyError):
            pass
    if (len(receipts) == len(orders) == 1 and apple and (billing or receipt_day)
            and receipts[0].end() <= orders[0].start() and "invoice_no" not in fields
            and (not billing or orders[0].end() <= billing.start())):
        add("attachment_type", "订单", receipts[0])
        add("merchant_receipt", "Apple 商户收据", receipts[0])
        add("merchant", "Apple", apple)
        add("order_no", orders[0][1], orders[0])
        if receipt_day:
            add("order_date", receipt_day.isoformat(), issued)
        paid_line = re.compile(r"(?im)^PayPal[ \t]*\r?\n[ \t]*(USD|US\$|\$)[ \t]*"
                               r"([0-9]+(?:,[0-9]{3})*\.[0-9]{2})[ \t]*$")
        # 分页收据的首页可以独立识别。支付栏必须与订单标识同页。
        for paid in paid_line.finditer(text, billing.end() if billing else len(text)):
            add("payment_provider", "PayPal", paid)
            add("receipt_total", _money(paid[2]), paid)
            # 单独的 $ 不足以确定 ISO 币种。
            add("receipt_currency", "$" if paid[1] == "$" else "USD", paid)

    if "order_no" in fields and (provider := re.search(r"PayPal", text, re.I)):
        add("payment_provider", "PayPal", provider)
        if "merchant_receipt" not in fields:
            dates = list(re.finditer(day, text))
            values = sorted({value for match in dates if (value := _date(match[1]))})
            if 0 < len(values) <= 4:
                _append_candidate(fields, "platform_dates", "|".join(values), source,
                                  " / ".join(m[0] for m in dates[:8]))
    # 仅有账单摘要“PP*APPLE”不足以把银行截图当成 PayPal 详情。
    paypal = re.search(r"PayPal", text, re.I)
    if paypal:
        reference = re.search(r"(?:交易编号|交易 ID|Transaction ID)\s*[:：]?\s*([A-Z0-9]{12,30})(?![A-Z0-9])",
                              text, re.I)
        if reference and not card:
            add("attachment_type", "支付记录", paypal)
            add("paypal_transaction_id", reference[1].upper(), reference)
            add("payment_provider", "PayPal", paypal)
            for m in re.finditer(r"(?:交易日期|支付日期|交易时间)\s*[:：]?\s*" + day, text):
                add("transaction_on", _date(m[1]), m)
            for m in re.finditer(r"(?:原始交易金额|付款金额|已付金额|Amount paid)\s*[:：]?\s*(USD|US\s*\$)\s*"
                                  + money, text, re.I):
                add("original_currency", "USD", m)
                add("original_amount", _money(m[2]), m)
            for m in re.finditer(r"(?:商家|商户名称|收款人|Paid to)\s*[:：]\s*([^\r\n]{2,80})", text, re.I):
                add("merchant", m[1].strip(), m)

    # An itinerary proves trip dates/amount, not company identity, payment or approval.
    itinerary=re.search(r'行\s*程\s*单|行程总计|行程起止日期|行程时间|行程明细表',text)
    if not itinerary and re.search(r'上车时间|下车时间|起点.{0,16}终点',text):
        itinerary=re.search(r'共\s*\d+\s*[笔个]行程',text)
    if itinerary and not 'invoice_no' in fields:
        add('attachment_type','出行行程单',itinerary)
        for match in re.finditer(r"(?:实际承运方|运营主体|服务提供方)[:：][ \t]*([^\r\n]{3,80}公司)", text):
            add("travel_operator", match[1].strip(), match)
        platforms = list(re.finditer(r'滴滴|享道|高德|曹操|T3出行|首汽|美团打车|如祺|花小猪',text))
        if len({m[0] for m in platforms}) == 1:
            platform = platforms[0]
            add('travel_platform',platform[0],platform)
        for m in re.finditer(r'(?:合计|总计可开票金额|行程总金额)\s*[:：]?\s*'+money+r'\s*元',text):add('total_amount',_money(m[1]),m)
        for m in re.finditer(r'(?:对应|关联|引用)发票号(?:码)?\s*[:：]?\s*([0-9]{8,20})(?![0-9])',text):
            add('reference_invoice_no',m[1],m)
        for m in re.finditer(r'(?:行程起止日期|行程时间|行程日期)\s*[:：]?\s*'+day+r'(?:\s*(?:至|—|～|~)\s*'+day+r')?',text):
            start,end=_date(m[1]),_date(m[2] or m[1]);add('service_from',start,m);add('service_until',end,m)
            if start and end and start==end:add('occurred_on',start,m)
            if start and end and start[:7]==end[:7]:add('service_period',start[:7],m)
