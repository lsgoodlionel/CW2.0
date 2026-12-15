"""只读证书取回：根信任证明不等于应用登记或商家授权，不修改业务验签。"""
import base64
from types import SimpleNamespace
from urllib.parse import urlencode

from . import payment_crypto as crypto, payment_providers as gateway

METHOD = 'alipay.open.app.alipaycert.download'
SCOPE = ('仅核验下载证书的有效期、RSA、独立根链及请求序号；证书可信不等于应用登记、'
         'AES通信、上线或产品签约通过。商家授权须本人扫码，账单权限须按授权清单另行只读查询。')
MESSAGES = {
    'connection': '未完成证书查询连接；请检查服务器网络或TLS，未更改任何业务状态',
    'json': '网关返回内容不是有效的唯一字段JSON；未认定为风控或应用配置错误',
    'response': '缺少有效证书查询响应节点；未依据未经验证的业务错误认定配置有效',
    'signature': '响应含签名但验签未通过；已停止，不接受下载证书',
    'decryption': '证书查询意外返回加密内容；本接口按官方SDK默认不启用请求AES，请核对接口协议',
    'business': '未取得成功的证书查询结果；此结果不能证明应用登记或接口权限通过',
    'certificate': '下载证书未通过格式、有效期、RSA根信任或请求序号核对；未更新本地证书',
}


def probe(identity, material):
    result = dict(accepted=False, certificate_trusted=False, response_verified=False,
                  application_verified=False, scope=SCOPE, stage='offline', checks=[])

    def checked(stage, ok, label):
        result['checks'].append(dict(stage=stage, ok=ok, label=label))

    def fail(stage):
        result.update(stage=stage, message=MESSAGES[stage])
        checked(stage, False, MESSAGES[stage])
        return result

    if not identity.validation['ready']:
        result['message'] = '离线校验未通过，请补齐材料后保存并重试'
        return result
    if identity.signing_mode != 'certificate':
        result['message'] = '裸公钥模式不适用证书查询，请在开放平台核对应用登记'
        return result
    checked('offline', True, '已保存材料的离线校验通过')
    # SDK AlipayOpenAppAlipaycertDownloadRequest.needEncrypt=false：仅本次公开证书
    # 查询不用AES；保留RSA2请求签名、app_cert_sn及根协议序号，不改持久配置。
    request_identity = SimpleNamespace(**{**vars(identity), 'encryption_mode': 'none'})
    serial = identity.validation['serials']['alipay_cert']
    params = gateway.alipay_sign(material, gateway.alipay_params(
        request_identity, material, METHOD, {'alipay_cert_sn': serial}))
    try:
        raw, _ = gateway.transport('POST', gateway.ALIPAY[identity.environment],
            urlencode(params).encode(), {'Content-Type': 'application/x-www-form-urlencoded;charset=utf-8'})
    except gateway.PaymentError:
        return fail('connection')
    checked('connection', True, '已收到响应；未仅凭HTTP或Content-Type判断业务结果')
    try:
        parsed = crypto.json_unique(raw)
        if not isinstance(parsed, dict):
            raise ValueError()
    except (ValueError, TypeError):
        return fail('json')
    checked('json', True, 'JSON结构有效（内容类型标签不代替正文核对）')
    name = METHOD.replace('.', '_') + '_response'
    value = parsed.get(name)
    if 'sign' in parsed:
        try:
            value = gateway.alipay_response(request_identity, material, METHOD, raw)
            result['response_verified'] = True
        except gateway.PaymentError:
            return fail('signature')
        checked('signature', True, '响应签名核验通过')
    else:
        checked('signature', None, '无外层签名：仅允许以下载证书自身根信任判断证书，不作为业务或应用登记证明')
    if isinstance(value, str):
        return fail('decryption')
    if not isinstance(value, dict):
        return fail('response')
    if value.get('code') != '10000':
        return fail('business')
    try:
        content = value.get('alipay_cert_content')
        if not isinstance(content, str) or len(content) > 131072:
            raise ValueError()
        bundle = crypto.certificates(base64.b64decode(content, validate=True).decode('utf-8'))
        roots = crypto.certificates(material['root_cert'])
        if not any(crypto.cert_sn(c) == serial for c in crypto.alipay_signers(bundle, roots)):
            raise ValueError()
    except (ValueError, TypeError, UnicodeError):
        return fail('certificate')
    checked('certificate', True, '下载证书有效期、RSA、独立根链及请求序号一致')
    result.update(accepted=True, certificate_trusted=True, stage='certificate',
                  message='公开证书查询校验通过；应用登记与商家授权仍须分别核验')
    return result
