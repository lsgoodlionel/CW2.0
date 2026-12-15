"""平台支付凭据版本及离线校验；所有返回均不包含密钥正文。"""
import re
from urllib.parse import urlsplit
from sqlalchemy import select
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import hashes
from cryptography.x509.oid import NameOID
from .payment_models import PaymentConfig,PaymentChannel
from . import payment_crypto as crypto

PROVIDERS={'alipay':'支付宝','wechat':'微信支付','apple':'Apple支付（预留）','stripe':'Stripe银行卡 / 信用卡','bank':'银行直接付款（历史预留）'}
MATERIALS={'private_key','aes_key','app_cert','alipay_cert','root_cert','alipay_public_key',
           'merchant_cert','wechat_public_key','api_v3_key','wechat_public_key_id','stripe_secret_key','stripe_webhook_secret'}

def get_current(db,provider):
    channel=db.get(PaymentChannel,provider)
    return db.get(PaymentConfig,channel.config_id) if channel else None

def require_revision(db,provider,expected):
    from fastapi import HTTPException
    channel=db.scalar(select(PaymentChannel).where(PaymentChannel.provider==provider).with_for_update())
    current=channel.config_id if channel else None
    if current!=expected:raise HTTPException(409,'支付配置已在其他页面变化，请刷新后再修改；未覆盖新版本')

def origin(value):
    p=urlsplit(value)
    try:port=p.port
    except ValueError:raise ValueError('公网HTTPS端口无效') from None
    if p.scheme!='https' or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ('','/'):
        raise ValueError('公网访问地址须为HTTPS源站地址，不带账号、路径、查询参数')
    return value.strip().rstrip('/')

def validate(config,material):
    if config.provider=='stripe':
        env='live' if config.environment=='production' else 'test'
        checks=[dict(label='Stripe环境',ok=config.environment in {'production','sandbox'},message='',required=True),
            dict(label='收款账户ID',ok=bool(re.fullmatch(r'acct_[A-Za-z0-9]+',config.merchant_id)),message='Stripe账户ID，不是银行卡号',required=True),
            dict(label='公开密钥与环境',ok=bool(re.fullmatch('pk_'+env+r'_[A-Za-z0-9]+',config.app_id)),message='只在托管页面使用，不收集卡号',required=True),
            dict(label='服务端密钥与环境',ok=bool(re.fullmatch(r'(sk|rk)_'+env+r'_[A-Za-z0-9]+',material.get('stripe_secret_key',''))),message='加密保存，不向租户回显',required=True),
            dict(label='Webhook签名密钥',ok=bool(re.fullmatch(r'whsec_[A-Za-z0-9]+',material.get('stripe_webhook_secret',''))),message='须来自本系统回调地址的事件端点',required=True)]
        try:origin(config.public_origin);ok=True
        except ValueError:ok=False
        checks.append(dict(label='HTTPS公网地址',ok=ok,message='',required=True))
        return dict(ready=all(c['ok'] for c in checks),checks=checks,certificates={},serials={},merchant_candidate='')
    checks=[];metadata={};serials={};merchant_candidate=''
    def check(label,ok,message='',required=True):
        checks.append(dict(label=label,ok=bool(ok),message=message,required=required))
    check('网关环境',config.environment in ({'production','sandbox'} if config.provider=='alipay' else {'production'}))
    check('加签模式',config.signing_mode in {'certificate','public_key'})
    check('内容加密模式',config.encryption_mode in ({'AES','none'} if config.provider=='alipay' else {'AESGCM'}))
    check('应用AppID',bool(re.fullmatch(r'\d{16,32}' if config.provider=='alipay' else r'wx[A-Za-z0-9]{8,40}',config.app_id)))
    check('收款方PID/商户号',bool(re.fullmatch(r'2088\d{12}' if config.provider=='alipay' else r'\d{8,20}',config.merchant_id)))
    try:origin(config.public_origin);check('HTTPS公网回调地址格式',True,'外网可达性仍需部署后验证')
    except ValueError:check('HTTPS公网回调地址格式',False,'须填写实际公网HTTPS源站')
    key=None
    try:key=crypto.private_key(material.get('private_key',''));check('签名私钥格式及长度',True)
    except ValueError as exc:check('签名私钥格式及长度',False,str(exc))
    if config.provider=='alipay':
        if config.encryption_mode=='AES':
            try:crypto.aes_key(material.get('aes_key',''));check('AES密钥格式',True)
            except ValueError as exc:check('AES密钥格式',False,str(exc))
        if config.signing_mode=='certificate':
            bundles={}
            for name,label in [('app_cert','应用公钥证书'),('alipay_cert','支付宝公钥证书'),('root_cert','支付宝根证书链')]:
                try:
                    certs=crypto.certificates(material.get(name,''));bundles[name]=certs
                    metadata[name]=[dict(serial=format(c.serial_number,'X'),fingerprint=c.fingerprint(hashes.SHA256()).hex(),expires_at=c.not_valid_after_utc.isoformat(),valid_now=crypto.current(c)) for c in certs]
                    check(label,True)
                except ValueError as exc:check(label,False,str(exc))
            roots=bundles.get('root_cert',[])
            for name in ('app_cert','alipay_cert'):
                certs=bundles.get(name,[])
                if name == 'alipay_cert':
                    certs = crypto.alipay_signers(certs, roots)
                leaf=certs[0] if certs else None
                valid=False
                try:valid=bool(leaf and isinstance(leaf.public_key(),rsa.RSAPublicKey) and crypto.current(leaf))
                except Exception:pass
                check(('应用证书有效期及RSA' if name=='app_cert' else '支付宝证书有效期、RSA及根链'),valid)
                if leaf:
                    serials[name]=crypto.cert_sn(leaf)
                    if name=='app_cert':
                        cn=[a.value for a in leaf.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
                        # 真实应用证书CN可为收款PID而非AppID；绑定关系由网关登记及连接校验确认。
                        merchant_candidate=next((v for v in cn if re.fullmatch(r'2088\d{12}',v)),'')
                        if not merchant_candidate and any(re.fullmatch(r'20\d{14}',v) for v in cn):check('应用证书AppID信息',config.app_id in cn)
                        check('应用证书与AppID平台登记关系',False,'证书CN不必是AppID；请在开放平台核对登记关系，公开证书查询不能证明AppID登记',required=False)
                        if merchant_candidate:check('证书PID与配置收款方一致',merchant_candidate==config.merchant_id)
                        try:check('私钥与应用证书配对',bool(key and key.public_key().public_numbers()==leaf.public_key().public_numbers()))
                        except Exception:check('私钥与应用证书配对',False)
            serials['root_cert']='_'.join(crypto.cert_sn(c) for c in roots if c.signature_algorithm_oid.dotted_string in {'1.2.840.113549.1.1.5','1.2.840.113549.1.1.11'})
            check('RSA根证书协议序号',bool(serials['root_cert']))
        else:
            try:crypto.public_key(material.get('alipay_public_key',''));check('支付宝RSA2验签公钥',True)
            except ValueError as exc:check('支付宝RSA2验签公钥',False,str(exc))
    elif config.provider=='wechat':
        check('APIv3密钥长度',len(material.get('api_v3_key','').encode())==32)
        try:
            cert=crypto.certificates(material.get('merchant_cert',''))[0]
            check('商户证书有效期及私钥配对',crypto.current(cert) and bool(key and key.public_key().public_numbers()==cert.public_key().public_numbers()))
            check('商户证书商户号绑定',config.merchant_id in [a.value for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)])
            serials['merchant_cert']=format(cert.serial_number,'X')
            metadata['merchant_cert']=[dict(serial=serials['merchant_cert'],expires_at=cert.not_valid_after_utc.isoformat(),fingerprint=cert.fingerprint(hashes.SHA256()).hex(),valid_now=crypto.current(cert))]
        except Exception:check('商户证书',False,'须上传商户API证书并配套私钥')
        if config.signing_mode=='public_key':
            try:crypto.public_key(material.get('wechat_public_key',''));check('微信支付公钥',True)
            except ValueError as exc:check('微信支付公钥',False,str(exc))
            check('微信支付公钥ID',bool(re.fullmatch(r'PUB_KEY_ID_[A-Za-z0-9]+',material.get('wechat_public_key_id',''))))
            serials['wechat_key']=material.get('wechat_public_key_id','')
        else:
            try:
                cert=crypto.certificates(material.get('wechat_public_key',''))[0]
                check('微信平台证书有效期及RSA',crypto.current(cert) and isinstance(cert.public_key(),rsa.RSAPublicKey))
                serials['wechat_key']=format(cert.serial_number,'X')
            except Exception:check('微信平台证书',False,'上传微信平台证书，不能使用商户API证书代替')
    else:check('通道实现',False,'仅保留配置入口，尚未实现收款协议，不可启用')
    return dict(ready=all(c['ok'] for c in checks if c['required']),checks=checks,certificates=metadata,serials=serials,merchant_candidate=merchant_candidate)

def public(config):
    if config is None:return None
    result={k:getattr(config,k) for k in ('id','provider','environment','app_id','merchant_id','signing_mode','encryption_mode','public_origin','enabled')}
    try:material=crypto.unseal(config.encrypted_material);result['material_status']={k:bool(v) for k,v in material.items()};result['validation']=validate(config,material)
    except Exception:result.update(material_status={},validation=dict(ready=False,checks=[dict(label='凭据解密',ok=False,message='凭据无法解密，请重新上传或配置')]))
    result['notify_url']=config.public_origin+'/api/payments/'+config.provider+'/notify'
    result['connection_test']=config.connection_test or {}
    if result['connection_test'].get('ok'):
        for item in result['validation'].get('checks',[]):
            if item.get('required') is False:item.update(ok=True,message='当前配置已通过官方网关连接验签；仍须单独验收真实付款')
    return result

def save(db,provider,values,material_updates=None):
    previous=get_current(db,provider)
    readable=True
    try:original=crypto.unseal(previous.encrypted_material) if previous else {}
    except Exception as exc:
        from fastapi import HTTPException
        if not isinstance(exc,HTTPException) or exc.status_code!=409:raise
        # 原AUTH_SECRET丢失时允许超管逐份重新上传到新停用版本；旧密文/订单版本仍保留。
        # 不把不可解密的材料当成已保存，更不能沿用旧连接测试或直接启用。
        original={};readable=False
    material=dict(original)
    material.update(material_updates or {})
    kwargs={k:values.get(k,getattr(previous,k) if previous else default) for k,default in dict(environment='production',app_id='',merchant_id='',signing_mode='certificate' if provider=='alipay' else 'public_key',encryption_mode='AES' if provider=='alipay' else 'none' if provider=='stripe' else 'AESGCM',public_origin='',enabled=False).items()}
    if kwargs['environment'] not in {'production','sandbox'} or provider=='wechat' and kwargs['environment']!='production':raise ValueError('环境选项不支持')
    if kwargs['signing_mode'] not in {'certificate','public_key'}:raise ValueError('加签方式不支持')
    if kwargs['encryption_mode'] not in ({'AES','none'} if provider=='alipay' else {'none'} if provider=='stripe' else {'AESGCM'}):raise ValueError('内容加密方式不支持')
    if type(kwargs['enabled']) is not bool:raise ValueError('启用状态须为布尔值')
    if any(not isinstance(v,str) or len(v)>300 for k,v in kwargs.items() if k!='enabled'):raise ValueError('配置字段格式或长度无效')
    for name in ('app_id','merchant_id','public_origin'):kwargs[name]=kwargs[name].strip()
    if kwargs['public_origin']:kwargs['public_origin']=origin(kwargs['public_origin'])
    config=PaymentConfig(provider=provider,**kwargs)
    result=validate(config,material)
    if config.enabled and not result['ready']:raise ValueError('校验未通过，不能启用收款；请先保存停用配置查看逐项结果')
    same=readable and previous and material==original and all(getattr(previous,k)==v for k,v in kwargs.items() if k!='enabled')
    config.connection_test=previous.connection_test if same else {}
    if config.enabled and not (config.connection_test or {}).get('ok'):raise ValueError('请先保存停用配置并通过官方网关连接校验，再启用收款')
    config.encrypted_material=crypto.seal(material);config.validation=result
    db.add(config);db.flush()
    channel=db.get(PaymentChannel,provider)
    if channel:channel.config_id=config.id
    else:db.add(PaymentChannel(provider=provider,config_id=config.id))
    db.commit();return public(config)
