"""保留资金流水方向及原文，不将订单总额/汇总行当第二笔资金。"""
import csv
import hashlib
import io
import json
import re
import zipfile
from datetime import datetime
from decimal import Decimal, InvalidOperation

MAX_FILE = 8 * 1024 * 1024
MAX_ROWS = 20000
ALIPAY_ACCOUNTLOG = 'alipay_accountlog'
ALIPAY_BILL = 'alipay_official_bill'
ALIASES = {
    'account_log_id': ['账务流水号', '支付宝业务流水号', '资金流水号', '流水号', 'account_log_id'],
    'alipay_order_no': ['支付宝交易号', '支付宝订单号', '支付宝交易订单号', '交易号', 'alipay_order_no'],
    'alipay_business_no': ['业务流水号'],
    'merchant_order_no': ['商户订单号', '商户交易号', '商户订单编号', 'merchant_order_no'],
    'trans_dt': ['入账时间', '记账时间', '交易时间', '发生时间', 'trans_dt'],
    'direction': ['收支类型', '收支方向', '收支', 'direction'],
    'trans_amount': ['发生金额', '收支金额', '金额', 'trans_amount'],
    'income': ['收入金额', '收入'], 'expense': ['支出金额', '支出'],
    'type': ['账务类型', '业务类型', '交易类型', 'type'],
    'trans_memo': ['备注', '商品名称', '商品说明', '摘要', 'trans_memo'],
    'other_account': ['对方账号', '对方账户', '交易对方', 'other_account'],
    'other_name': ['对方名称', '对方户名', '对方姓名', 'other_name'],
    'refund_request_no': ['商户退款单号', '退款请求号', 'out_request_no', 'refund_request_no'],
    'orig_trade_no': ['原交易号', '原支付宝交易号', 'orig_trade_no'],
    'currency': ['币种', 'currency'],
}

def fen(value):
    try:
        n=Decimal(str(value).strip().replace(',', '').replace('￥', '').replace('¥', '')) * 100
        if not n.is_finite() or n != n.to_integral_value() or abs(n)>2000000000: raise ValueError()
        return int(n)
    except (InvalidOperation, TypeError, ValueError): raise ValueError('账单金额无效、超限或非分精度') from None

def normalized(row, *, source='accountlog', row_index=0, digest=''):
    row = dict(row)
    # 业务流水与资金流水分别保存。退款行的商户列可能是原订单，也可能是退款标识，
    # 只有显式字段或已核验平台映射才能确定退款请求号，不按列名一律改写。
    def value(k): return str(row.get(k) or '').strip().strip('\t')
    direction=value('direction').lower()
    direction={'收入':'in','入':'in','in':'in','income':'in','支出':'out','出':'out','out':'out','expense':'out'}.get(direction, '')
    issues=[]
    if value('alipay_order_no') and value('alipay_business_no') and value('alipay_order_no')!=value('alipay_business_no'):
        issues.append('支付宝交易号与业务流水号冲突，须核原账单，不自动选择其一')
    if row.get('income') not in (None,'') or row.get('expense') not in (None,''):
        incoming=fen(row.get('income') or 0);outgoing=abs(fen(row.get('expense') or 0))
        if incoming<0 or bool(incoming)==bool(outgoing): raise ValueError('收支列必须只有一列有金额，不能重复净额或忽略反向记录')
        amount=incoming or outgoing; inferred='in' if incoming else 'out'
        if direction and direction!=inferred: raise ValueError('收支方向与金额列冲突')
        direction=inferred
    else:
        amount=fen(row.get('trans_amount'))
        if source==ALIPAY_ACCOUNTLOG:
            # 官方 accountlog 协议：正数收入、负数支出。只用于验签接口；
            # 不把人工文件中的负数/红字或缺失方向猜成支出，原文仍保留于 raw。
            if not direction: raise ValueError('支付宝账务流水缺少明确收支方向，未导入该批记录')
            if not amount or (amount>0)!=(direction=='in'):
                raise ValueError('支付宝账务流水金额符号与收支方向不一致或金额为零，请核对原始接口记录')
            amount=abs(amount)
        elif source==ALIPAY_BILL:
            if not direction or not amount or amount<0 and direction!='out':raise ValueError('官方账单金额与收支方向不一致')
            amount=abs(amount)
        elif amount<=0: raise ValueError('账务流水须使用正数金额及明确收支方向；红字请按原账单拆分核对')
    if not direction: raise ValueError('账务流水缺少可确认的收支方向')
    stamp=value('trans_dt').replace('/','-')
    try:
        dt=datetime.fromisoformat(stamp)
        if dt.tzinfo: raise ValueError()
        stamp=dt.isoformat(sep=' ')
    except ValueError: raise ValueError('账单交易时间无效，需使用北京时间原始日期') from None
    currency=value('currency') or 'CNY'
    if currency not in ('CNY','人民币','RMB'): issues.append('外币流水须补汇率及原币/本币核验，不直接自动制证')
    serial=value('account_log_id')
    # 缺资金流水号时保留原文件行身份，绝不拿交易号掩盖手续费/退款等多条资金变动。
    key='ledger:'+serial if serial else 'source:'+digest+':'+str(row_index)
    if not serial: issues.append('缺资金流水唯一编号，不能跨来源自动去重或制证')
    if len(key)>150 or len(serial)>100: raise ValueError('账务流水标识过长')
    return dict(external_key=key,transaction_no=(value('alipay_order_no') or value('alipay_business_no'))[:100],order_no=value('merchant_order_no')[:100],occurred_at=stamp,direction=direction,amount_fen=amount,currency=currency,
        kind=value('type')[:80],description=(value('trans_memo') or value('biz_desc'))[:300],counterparty=(value('other_name') or value('other_account'))[:200],raw=row,issues=issues)

def decode(raw):
    for encoding in ('utf-8-sig','gb18030'):
        try:return raw.decode(encoding)
        except UnicodeError:pass
    raise ValueError('账单须为UTF-8或GB18030文本')

class MissingFundsHeader(ValueError):
    """This member is not a cash ledger detail."""


def csv_rows(raw):
    return _csv_rows(decode(raw))


def _csv_rows(text):
    lines=csv.reader(io.StringIO(text))
    header=None;result=[]
    def clean(s):return re.sub(r'[\s\t（）()元+\-]+','',s).lstrip('#')
    for values in lines:
        if not values:continue
        keys=[clean(v) for v in values]
        if header is None:
            header={}
            for canonical,aliases in ALIASES.items():
                candidates=[(rank,i) for rank,alias in enumerate(aliases) for i,key in enumerate(keys) if key==clean(alias)]
                if candidates:header[min(candidates)[1]]=canonical
            columns=set(header.values())
            if not {'account_log_id','trans_dt'} <= columns or not {'trans_amount','income','expense'} & columns:header=None
            continue
        if all(not v.strip() for v in values):continue
        first=values[0].strip()
        if first.startswith('#') or first.startswith(('合计','总计','汇总','账单结束','期初余额','期末余额')):continue
        if len(values)<max(header)+1:raise ValueError('账单列数不完整，未导入部分数据')
        result.append({key:values[i].strip() for i,key in header.items()})
    if header is None:raise MissingFundsHeader('未找到资金账单表头；交易汇总/费用汇总不得冒充资金明细')
    return result

def statement_rows(raw, merchant_id, *, allow_empty=False):
    if len(raw)>MAX_FILE:raise ValueError('账单文件不能超过8MB')
    files=[]
    if zipfile.is_zipfile(io.BytesIO(raw)):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            members=z.infolist()
            if len(members)>64 or sum(m.file_size for m in members)>32*1024*1024:raise ValueError('账单压缩包展开后过大')
            for member in members:
                if member.is_dir():continue
                if member.flag_bits & 1:raise ValueError('不支持加密压缩包')
                if member.filename.lower().endswith(('.csv','.txt')):files.append(z.read(member))
    else:files=[raw]
    if not files:raise ValueError('压缩包中没有CSV/TXT资金明细')
    rows=[]
    found_details=False
    for content in files:
        text=decode(content)
        owners=set(re.findall(r'(?:支付宝账户编号|账户编号|商户PID)\s*[:：,，]\s*(2088\d{12})',text[:4000]))
        if owners and owners!={merchant_id}:raise ValueError('账单商户与当前连接不一致，禁止跨企业导入')
        # 同一个 ZIP 可能附有汇总或说明。只根据真实的资金明细表头认定文件类型。
        try:
            detail_rows=_csv_rows(text)
        except MissingFundsHeader:
            continue
        rows.extend(detail_rows)
        found_details=True
    # 仅官方取账路径允许已识别的零流水账单；人工导入仍须有实际明细。
    if not rows and not (allow_empty and found_details):
        raise ValueError('文件不含可识别的资金账务明细；请下载资金账单而非交易汇总')
    if len(rows)>MAX_ROWS:raise ValueError('账单明细超过20000行，请按日拆分')
    return rows
