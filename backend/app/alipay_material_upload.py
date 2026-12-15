"""识别上传材料；不以扩展名证明证书信任，不返回材料正文。"""
import re
from cryptography.x509.oid import NameOID
from . import payment_crypto as crypto

LABELS = {'private_key':'应用私钥','app_cert':'应用公钥证书','alipay_cert':'支付宝公钥证书',
          'root_cert':'根证书链','aes_key':'AES密钥','alipay_public_key':'支付宝公钥'}


def identify(files, app_id, signing_mode):
    result = {}
    certs = []
    for position, (name, raw) in enumerate(files, 1):
        try:
            value = raw.decode('utf-8-sig').strip()
            if not value or len(raw) > 64000:
                raise ValueError()
            if 'CERTIFICATE REQUEST' in value:
                raise ValueError()
            if 'BEGIN CERTIFICATE' in value:
                certs.append((position, name, value, crypto.certificates(value)))
                continue
            try:
                crypto.private_key(value)
                kind = 'private_key'
            except ValueError:
                try:
                    crypto.aes_key(value)
                    kind = 'aes_key'
                except ValueError:
                    crypto.public_key(value)
                    kind = 'alipay_public_key'
            if kind in result:
                raise ValueError()
            result[kind] = value
        except (ValueError, UnicodeError):
            raise ValueError(f'第{position}份文件为空、重复或格式不支持，请核对文件顺序并排除 CSR 和压缩包') from None
    private = crypto.private_key(result['private_key']).public_key().public_numbers() if 'private_key' in result else None
    for position, name, value, bundle in certs:
        leaves = [c for c in bundle if not crypto.certificate_authority(c)]
        filename = name.lower()
        app_name = re.fullmatch(r'appcertpublickey_(\d+)\.(?:crt|pem)', filename)
        if app_name and app_name[1] != app_id:
            raise ValueError(f'第{position}份应用证书文件名与所填 AppID 不一致')
        if not leaves:
            kind = 'root_cert'
        elif filename.startswith('alipaycertpublickey'):
            kind = 'alipay_cert'
        elif len(leaves) == 1:
            cert = leaves[0]
            cn = [a.value for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
            paired = private and cert.public_key_algorithm_oid.dotted_string == '1.2.840.113549.1.1.1' and cert.public_key().public_numbers() == private
            if app_name or paired or app_id in cn:
                kind = 'app_cert'
                if bundle[0] != cert:
                    raise ValueError(f'第{position}份应用证书链须以应用叶证书开头')
            elif 'openapi.alipay.com' in cn:
                kind = 'alipay_cert'
            else:
                raise ValueError(f'第{position}份证书归属不明，请选择标准文件名或同时选择应用私钥')
        else:
            raise ValueError(f'第{position}份文件含多张叶证书，请核对来源和标准文件名')
        if kind in result:
            raise ValueError(f'第{position}份文件重复提供{LABELS[kind]}')
        result[kind] = value
    if signing_mode == 'public_key' and any(k in result for k in ('app_cert','alipay_cert','root_cert')):
        raise ValueError('当前为公钥模式，请改为RSA2证书模式后上传证书')
    if signing_mode == 'certificate' and 'alipay_public_key' in result:
        raise ValueError('证书模式请上传支付宝公钥证书，不是裸公钥')
    return result
