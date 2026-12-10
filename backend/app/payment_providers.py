"""固定官方网关；请求签名、原始响应验签及回调解密集中维护。"""
import base64
import json
import time
import uuid
from datetime import datetime,timezone,timedelta
from decimal import Decimal
from urllib.parse import urlencode,quote
from urllib.request import Request,build_opener,HTTPRedirectHandler
from urllib.error import HTTPError,URLError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from . import payment_crypto as crypto

ALIPAY={'production':'https://openapi.alipay.com/gateway.do','sandbox':'https://openapi-sandbox.dl.alipaydev.com/gateway.do'}
WECHAT='https://api.mch.weixin.qq.com'

class PaymentError(ValueError):pass
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def transport(method,url,body,headers):
    try:
        with build_opener(NoRedirect()).open(Request(url,data=body,headers=headers,method=method),timeout=8) as r:
            raw=r.read(262145)
            if len(raw)>262144:raise PaymentError('支付网关响应过大')
            return raw.decode('utf-8'),dict(r.headers)
    except HTTPError as e:
        # 微信错误响应仍必须验签，不能直接信任HTTP状态或错误JSON。
        raw=e.read(262145)
        if len(raw)>262144:raise PaymentError('支付网关响应过大')
        return raw.decode('utf-8'),dict(e.headers)
    except (URLError,OSError,TimeoutError,UnicodeError):raise PaymentError('支付网关连接未完成，订单已保留，请稍后主动核对；未据此认定付款失败') from None

def alipay_params(config,material,method,biz):
    content=json.dumps(biz,ensure_ascii=False,separators=(',',':'))
    params=dict(app_id=config.app_id,method=method,format='JSON',charset='utf-8',sign_type='RSA2',version='1.0',
        timestamp=(datetime.now(timezone.utc)+timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S'))
    if config.encryption_mode=='AES':
        content=crypto.encrypt_aes(content,material['aes_key']);params['encrypt_type']='AES'
    params['biz_content']=content
    if config.signing_mode=='certificate':
        params['app_cert_sn']=config.validation['serials']['app_cert']
        params['alipay_root_cert_sn']=config.validation['serials']['root_cert']
    return params

def alipay_sign(material,params):
    params={k:v for k,v in params.items() if v is not None and v!=''}
    params['sign']=crypto.sign(material['private_key'],'&'.join(f'{k}={params[k]}' for k in sorted(params)))
    return params

def alipay_keys(config,material):
    if config.signing_mode=='certificate':
        certs=crypto.certificates(material.get('alipay_cert',''))
        roots=crypto.certificates(material.get('root_cert',''))
        leaf=certs[0]
        return [(crypto.cert_sn(leaf),leaf.public_key())] if crypto.chained(leaf,roots+certs[1:]) else []
    return [('',crypto.public_key(material['alipay_public_key']))]

def alipay_response(config,material,method,raw):
    try:
        parsed=crypto.json_unique(raw)
        name=method.replace('.','_')+'_response'
        if name not in parsed:name='error_response'
        content=crypto.response_value(raw,name)
        serial=parsed.get('alipay_cert_sn','')
        if not any((not serial or not sn or serial==sn) and crypto.verify(key,parsed.get('sign',''),content)
                   for sn,key in alipay_keys(config,material)):
            raise PaymentError('支付宝响应验签未通过，未更新订单或套餐')
        value=parsed[name]
        if isinstance(value,str):value=crypto.json_unique(crypto.decrypt_aes(value,material['aes_key']))
        if not isinstance(value,dict):raise ValueError()
        return value
    except PaymentError:raise
    except Exception:raise PaymentError('支付宝响应格式或解密校验未通过，未更新订单或套餐') from None

def alipay_call(config,material,method,biz,*,app_auth_token=None):
    params=alipay_params(config,material,method,biz)
    if app_auth_token is not None:
        if not app_auth_token:raise PaymentError('缺少商户应用授权，已停止代查')
        params['app_auth_token']=app_auth_token
    params=alipay_sign(material,params)
    raw,_=transport('POST',ALIPAY[config.environment],urlencode(params).encode(),{'Content-Type':'application/x-www-form-urlencoded;charset=utf-8'})
    return alipay_response(config,material,method,raw)

def alipay_notify(config,material,params):
    if params.get('sign_type')!='RSA2':raise PaymentError('支付宝通知签名类型无效')
    content='&'.join(f'{k}={v}' for k,v in sorted(params.items()) if k not in {'sign','sign_type'})
    serial=params.get('alipay_cert_sn','')
    if not any((not serial or not sn or sn==serial) and crypto.verify(key,params.get('sign',''),content)
               for sn,key in alipay_keys(config,material)):raise PaymentError('支付宝通知验签未通过')
    return params

def wechat_key(config,material,serial):
    expected=config.validation['serials'].get('wechat_key')
    if not expected or serial!=expected:raise PaymentError('微信验签公钥ID/证书序号未匹配，请核对证书轮换配置')
    return crypto.public_key(material['wechat_public_key']) if config.signing_mode=='public_key' else crypto.certificates(material['wechat_public_key'])[0].public_key()

def wechat_verify(config,material,raw,headers):
    h={k.lower():v for k,v in headers.items()}
    try:
        stamp=h['wechatpay-timestamp'];nonce=h['wechatpay-nonce'];serial=h['wechatpay-serial']
        if abs(time.time()-int(stamp))>300:raise PaymentError('微信通知或响应时间偏差超过5分钟，请检查系统时钟')
        if not crypto.verify(wechat_key(config,material,serial),h['wechatpay-signature'],stamp+'\n'+nonce+'\n'+raw+'\n'):
            raise PaymentError('微信响应/通知验签未通过')
    except KeyError:raise PaymentError('缺少微信支付验签请求头') from None

def wechat_call(config,material,method,path,biz=None):
    body=json.dumps(biz,ensure_ascii=False,separators=(',',':')) if biz is not None else ''
    stamp=str(int(time.time()));nonce=uuid.uuid4().hex
    signature=crypto.sign(material['private_key'],method+'\n'+path+'\n'+stamp+'\n'+nonce+'\n'+body+'\n')
    auth=f'WECHATPAY2-SHA256-RSA2048 mchid="{config.merchant_id}",nonce_str="{nonce}",timestamp="{stamp}",serial_no="{config.validation["serials"]["merchant_cert"]}",signature="{signature}"'
    request_headers={'Authorization':auth,'Accept':'application/json','Content-Type':'application/json','User-Agent':'CW2-Payment/1.0'}
    if config.signing_mode=='public_key':request_headers['Wechatpay-Serial']=config.validation['serials']['wechat_key']
    raw,headers=transport(method,WECHAT+path,body.encode() if biz is not None else None,request_headers)
    wechat_verify(config,material,raw,headers)
    return crypto.json_unique(raw) if raw else {}

def wechat_notify(config,material,raw,headers):
    wechat_verify(config,material,raw,headers)
    try:
        event=crypto.json_unique(raw);r=event['resource']
        if event.get('event_type')!='TRANSACTION.SUCCESS' or r.get('algorithm')!='AEAD_AES_256_GCM':raise ValueError()
        decoded=AESGCM(material['api_v3_key'].encode()).decrypt(r['nonce'].encode(),base64.b64decode(r['ciphertext'],validate=True),r.get('associated_data','').encode())
        return crypto.json_unique(decoded)
    except Exception:raise PaymentError('微信回调解密或事件类型校验未通过') from None

def checkout(config,material,order):
    if config.provider=='stripe':
        from .stripe_gateway import checkout as stripe_checkout
        return stripe_checkout(config,material,order)
    subject='CW2.0 '+order.plan_snapshot['name']
    notify=config.public_origin+'/api/payments/'+config.provider+'/notify'
    if config.provider=='alipay':
        params=alipay_params(config,material,'alipay.trade.page.pay',dict(out_trade_no=order.order_no,
            total_amount=format(Decimal(order.amount_fen)/100,'.2f'),subject=subject,product_code='FAST_INSTANT_TRADE_PAY',
            time_expire=(order.expires_at+timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')))
        params.update(notify_url=notify,return_url=config.public_origin+'/subscription?order='+order.order_no)
        return dict(kind='redirect',url=ALIPAY[config.environment]+'?'+urlencode(alipay_sign(material,params)))
    result=wechat_call(config,material,'POST','/v3/pay/transactions/native',dict(appid=config.app_id,mchid=config.merchant_id,
        description=subject,out_trade_no=order.order_no,notify_url=notify,
        time_expire=order.expires_at.replace(tzinfo=timezone.utc).isoformat(),amount=dict(total=order.amount_fen,currency='CNY')))
    if not isinstance(result.get('code_url'),str) or not result['code_url'].startswith('weixin://wxpay/'):
        raise PaymentError('微信未返回有效Native收款码，请检查产品开通和商户配置')
    return dict(kind='qrcode',url=result['code_url'])

def query(config,material,order_no,session_id=None):
    if config.provider=='stripe':
        from .stripe_gateway import query as stripe_query
        return stripe_query(config,material,session_id)
    if config.provider=='alipay':return alipay_call(config,material,'alipay.trade.query',dict(out_trade_no=order_no))
    return wechat_call(config,material,'GET','/v3/pay/transactions/out-trade-no/'+quote(order_no,safe='')+'?'+urlencode({'mchid':config.merchant_id}))
