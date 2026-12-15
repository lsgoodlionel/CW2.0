"""开发设置的 alipay.service.check 握手；不处理 FROM 业务或改变授权状态。

协议：opendocs.alipay.com/fw/guide，SDK getSignCheckContentV2（保留 sign_type）。
握手仅含固定 ASCII XML 字段，GBK/UTF-8 的待签名字节相同；不接受密文、
DTD、实体声明或任何传入的信任材料，不尝试其他签名协议。
"""
import re
from urllib.parse import parse_qsl
from xml.etree import ElementTree as ET

from fastapi import HTTPException

from . import alipay_merchant as merchant, payment_crypto as crypto
from .tenant import get_current_tenant, set_current_tenant

SERVICE = 'alipay.service.check'
FIELDS = {'AppId', 'FromUserId', 'CreateTime', 'MsgType', 'EventType',
          'ActionParam', 'AgreementId', 'AccountNo'}


def reply(db, raw):
    """返回 (是否握手请求, 安全XML或None)。已识别的失败绝不回退业务处理。"""
    previous = get_current_tenant()
    set_current_tenant(None)
    handled = False
    try:
        pairs = parse_qsl(raw.decode('ascii'), keep_blank_values=True, max_num_fields=100,
                          encoding='ascii', errors='strict')
        data = dict(pairs)
        handled = any(k == 'service' for k, _ in pairs)
        if not handled:
            return False, None
        if (len(raw) > 65536 or len(data) != len(pairs) or data.get('service') != SERVICE
                or data.get('sign_type') != 'RSA2' or data.get('charset', '').upper() not in {'GBK', 'UTF-8'}
                or set(data) - {'service', 'sign', 'sign_type', 'charset', 'biz_content', 'app_id', 'alipay_cert_sn'}):
            raise ValueError()
        app = merchant.application(db)
        if not app:
            raise ValueError()
        identity, material = merchant.app_credentials(db, app)
        if not identity.validation['ready'] or ('app_id' in data and data['app_id'] != identity.app_id):
            raise ValueError()
        # 仅使用本应用已保存且离线校验通过的支付宝公钥/独立根链。
        content = '&'.join(f'{k}={v}' for k, v in sorted(data.items()) if k != 'sign' and v)
        serial = data.get('alipay_cert_sn', '')
        if not any((not serial or not sn or serial == sn) and crypto.verify(key, data.get('sign', ''), content)
                   for sn, key in merchant.gateway.alipay_keys(identity, material)):
            raise ValueError()
        xml = data.get('biz_content', '')
        # 先验签再解析；显式阻止实体/DTD，限制深度、字段及重复节点。
        if not xml.isascii() or re.search(r'<!\s*(?:DOCTYPE|ENTITY)', xml, re.I):
            raise ValueError()
        root = ET.fromstring(xml)
        values = {node.tag: node.text or '' for node in root}
        if (root.tag != 'XML' or root.attrib or (root.text or '').strip()
                or len(root) != len(values) or set(values) != FIELDS
                or any(len(node) or node.attrib or (node.tail or '').strip() for node in root)
                or values['AppId'] != identity.app_id or values['MsgType'] != 'event'
                or values['EventType'] != 'verifygw' or not re.fullmatch(r'[0-9]{1,20}', values['CreateTime'])
                or any(values[k] for k in ('FromUserId', 'ActionParam', 'AgreementId', 'AccountNo'))):
            raise ValueError()
        body = '<success>true</success>'
        signature = crypto.sign(material['private_key'], body)
        cert = ('<app_cert_sn>' + identity.validation['serials']['app_cert'] + '</app_cert_sn>'
                if identity.signing_mode == 'certificate' else '')
        return True, ('<?xml version="1.0" encoding="UTF-8"?><alipay><response>' + body
                      + '</response>' + cert + '<sign>' + signature + '</sign><sign_type>RSA2</sign_type></alipay>')
    except (ValueError, TypeError, KeyError, UnicodeError, ET.ParseError, HTTPException):
        return handled, None
    finally:
        set_current_tenant(previous)
