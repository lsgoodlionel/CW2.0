"""仅调用账务查询/账单下载；不包含付款、退款或平台套餐操作。"""
import json
import re
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, build_opener
from urllib.error import HTTPError, URLError
from . import payment_providers as gateway
from .transaction_parsing import MAX_FILE

class NoBill(ValueError):pass
class BillNotReady(NoBill):pass

def call(config,material,method,biz):
    allowed={'alipay.data.bill.accountlog.query','alipay.data.dataservice.bill.downloadurl.query','alipay.commerce.ec.industryinvoice.invoiceapply.query'}
    if method not in allowed:raise ValueError('交易连接只允许只读账务接口')
    params=gateway.alipay_params(config,material,method,biz)
    if hasattr(config,'app_auth_token'):
        from .alipay_merchant import BILL
        if method != BILL or not config.app_auth_token:
            raise ValueError('企业商家授权仅支持已开通的资金账单下载接口')
        params['app_auth_token']=config.app_auth_token
    params=gateway.alipay_sign(material,params)
    raw,_=gateway.transport('POST',gateway.ALIPAY['production'],urlencode(params).encode(),{'Content-Type':'application/x-www-form-urlencoded;charset=utf-8'})
    result=gateway.alipay_response(config,material,method,raw)
    if result.get('code')!='10000':
        if hasattr(config,'app_auth_token'):
            from .alipay_merchant import GrantRejected, NOT_AUTHORIZED
            if result.get('sub_code') in NOT_AUTHORIZED:
                raise GrantRejected('revoked','支付宝商家授权已失效，请重新扫码')
        if str(result.get('sub_code','')).lower() in {'isp.bill_not_exist','bill_not_exist'}:
            raise BillNotReady('支付宝尚未提供该日资金账单；T+1账单通常次日9点前生成，特殊情况延迟，不据此认定授权失效')
        if result.get('sub_code') in {'NO_BILL_DATA','ACQ.TRADE_NOT_EXIST'}:raise NoBill('所选期间无账单；日资金账单通常次日生成，不等于接口失败')
        code=str(result.get('sub_code') or result.get('code') or 'UNKNOWN')
        code=code if re.fullmatch(r'[A-Za-z0-9_.-]{1,80}',code) else 'UNKNOWN'
        raise gateway.PaymentError('账务接口未成功（'+code+'），请核对当前应用的账单产品权限及收款主体')
    return result,raw

def account_logs(config,material,day):
    rows=[];envelopes=[]
    for page in range(1,21):
        result,raw=call(config,material,'alipay.data.bill.accountlog.query',dict(start_time=day+' 00:00:00',end_time=day+' 23:59:59',page_no=str(page),page_size='100',bill_user_id=config.merchant_id))
        items=result.get('detail_list') or []
        if not isinstance(items,list) or any(not isinstance(v,dict) for v in items):raise ValueError('账务接口明细格式异常，未导入部分记录')
        rows.extend(items);envelopes.append(json.loads(raw))
        total=int(result.get('total_size') or 0)
        if len(items)<100 or total and len(rows)>=total:break
    else:raise ValueError('单日账务超过2000行，请改用资金账单文件接入，未导入部分记录')
    return rows,json.dumps(envelopes,ensure_ascii=False).encode()

def safe_download(url):
    p=urlsplit(url)
    # 官方旧版文档有HTTP下载URL；仅同一官方主机升级HTTPS，绝不降级证书验证。
    if p.hostname!='dwbillcenter.alipay.com' or p.username or p.password or p.port not in (None,443) or p.fragment or p.scheme not in ('http','https'):
        raise ValueError('账单下载地址不是允许的支付宝官方HTTPS主机，未下载')
    safe=urlunsplit(('https',p.netloc,p.path,p.query,''))
    try:
        with build_opener(gateway.NoRedirect()).open(Request(safe,headers={'User-Agent':'CW2-Transaction/1.0'}),timeout=15) as r:
            raw=r.read(MAX_FILE+1)
            if len(raw)>MAX_FILE:raise ValueError('原始账单超过8MB，请按日下载')
            return raw
    except (HTTPError,URLError,TimeoutError,OSError):raise gateway.PaymentError('账单文件下载未完成，请稍后重试；未保存部分明细') from None

def bill(config,material,period):
    result,_=call(config,material,'alipay.data.dataservice.bill.downloadurl.query',{'bill_type':'signcustomer','bill_date':period})
    url=result.get('bill_download_url')
    if not isinstance(url,str):raise ValueError('接口未返回有效的资金账单下载地址')
    return safe_download(url)


def invoice_pdf(url):
    p=urlsplit(url)
    if p.scheme!='https' or p.username or p.password or p.port not in (None,443) or p.fragment or not p.hostname or not any(p.hostname==d or p.hostname.endswith('.'+d) for d in ('alipay.com','alipay.net','alipayobjects.com')):
        raise ValueError('发票文件不是允许的官方HTTPS来源')
    try:
        with build_opener(gateway.NoRedirect()).open(Request(url,headers={'User-Agent':'CW2-Transaction/1.0'}),timeout=15) as r:
            raw=r.read(MAX_FILE+1)
            if not raw.startswith(b'%PDF-') or len(raw)>MAX_FILE:raise ValueError('正式发票PDF格式或大小无效')
            return raw
    except (HTTPError,URLError,TimeoutError,OSError):raise gateway.PaymentError('发票原件下载未完成，请按原申请续办') from None
