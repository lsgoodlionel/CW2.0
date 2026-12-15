"""网关握手真实HTTP；合成证书、零外发、不会变更业务授权。"""
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

import pytest
from cryptography.hazmat.primitives import serialization
from sqlalchemy import select

from app import alipay_merchant as merchant, payment_crypto as crypto
from app.billing_models import ProviderMessage
from app.alipay_merchant_notifications import PATH
from tests.test_alipay_merchant import system, keys, ledger, APP, pem


def public_pem(keys):
    return keys['provider'].public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def handshake(keys, *, xml=None, changes=None, v1=False):
    xml = xml or ('<?xml version="1.0" encoding="gbk"?><XML><AppId>' + APP
        + '</AppId><FromUserId/><CreateTime>1900000000000</CreateTime><MsgType>event</MsgType>'
        '<EventType>verifygw</EventType><ActionParam/><AgreementId/><AccountNo/></XML>')
    data = dict(service='alipay.service.check', charset='GBK', sign_type='RSA2', biz_content=xml)
    data.update(changes or {})
    content = '&'.join(f'{k}={v}' for k, v in sorted(data.items()) if v and (not v1 or k != 'sign_type'))
    data['sign'] = crypto.sign(pem(keys['provider']), content)
    return urlencode(data)


def send(client, body):
    return client.post(PATH, content=body, headers={'Content-Type': 'application/x-www-form-urlencoded'})


@pytest.mark.parametrize('mode', ['certificate', 'public_key', 'configured-AES'])
def test_verified_handshake_has_signed_exact_xml_without_side_effects(system, keys, mode):
    db, _, _, _, _, client, calls, _ = system
    app = merchant.application(db)
    app.settings_json = {**app.settings_json, 'enabled': False, 'application_type': 'unconfirmed',
                        'funds_bill_delegation_confirmed': False,
                        'signing_mode': 'public_key' if mode == 'public_key' else 'certificate',
                        'encryption_mode': 'AES' if mode == 'configured-AES' else 'none'}
    if mode == 'public_key':
        app.encrypted_material = crypto.seal({**keys['material'], 'alipay_public_key': public_pem(keys)})
    db.commit()
    before = app.revision, app.encrypted_material, dict(app.settings_json)
    result = send(client, handshake(keys))
    assert result.status_code == 200 and result.headers['content-type'].startswith('application/xml')
    root = ET.fromstring(result.text)
    assert root.findtext('response/success') == 'true'
    assert root.findtext('sign_type') == 'RSA2'
    assert crypto.verify(keys['app'].public_key(), root.findtext('sign'), '<success>true</success>')
    assert bool(root.findtext('app_cert_sn')) == (mode != 'public_key')
    if mode != 'public_key':
        assert root.findtext('app_cert_sn') == crypto.cert_sn(crypto.certificates(keys['material']['app_cert'])[0])
    assert not calls and not db.scalar(select(ProviderMessage))
    db.expire_all()
    assert (app.revision, app.encrypted_material, app.settings_json) == before
    assert 'PRIVATE KEY' not in result.text
    assert send(client, handshake(keys)).text == result.text  # 幂等握手，不产生业务队列


@pytest.mark.parametrize('case', ['bad-sign', 'v1', 'wrong-app', 'wrong-envelope-app', 'duplicate-form',
    'duplicate-xml', 'entity', 'doctype', 'nested', 'unknown-event', 'missing-field', 'oversize',
    'ciphertext', 'encrypt-type', 'unknown-service', 'wrong-serial', 'foreign-key', 'rsa1', 'charset', 'mixed'])
def test_invalid_check_fails_closed_without_business_fallback(system, keys, case):
    db, _, _, _, _, client, calls, _ = system
    xml = ('<XML><AppId>' + APP + '</AppId><FromUserId/><CreateTime>1900000000000</CreateTime>'
           '<MsgType>event</MsgType><EventType>verifygw</EventType><ActionParam/><AgreementId/><AccountNo/></XML>')
    changes = {}
    if case == 'wrong-app': xml = xml.replace(APP, '2021000000000099')
    if case == 'wrong-envelope-app': changes['app_id'] = '2021000000000099'
    if case == 'duplicate-xml': xml = xml.replace('</XML>', '<AppId>'+APP+'</AppId></XML>')
    if case == 'entity': xml = '<!DOCTYPE XML [<!ENTITY x "'+APP+'">]>' + xml.replace(APP, '&x;')
    if case == 'doctype': xml = '<!DOCTYPE XML SYSTEM "file:///etc/passwd">' + xml
    if case == 'nested': xml = xml.replace('verifygw', '<x>verifygw</x>')
    if case == 'unknown-event': xml = xml.replace('verifygw', 'follow')
    if case == 'missing-field': xml = xml.replace('<AccountNo/>', '')
    if case == 'ciphertext': xml = crypto.encrypt_aes(xml, keys['material']['aes_key'])
    if case == 'encrypt-type': changes['encrypt_type'] = 'AES'
    if case == 'unknown-service': changes['service'] = 'alipay.service.other'
    if case == 'wrong-serial': changes['alipay_cert_sn'] = '0'*32
    if case == 'foreign-key': changes['alipay_public_key'] = public_pem(keys)
    if case == 'rsa1': changes['sign_type'] = 'RSA'
    if case == 'charset': changes['charset'] = 'UTF-16'
    if case == 'mixed': changes.update(msg_method='alipay.open.auth.appauth.cancelled', notify_id='synthetic')
    body = handshake(keys, xml=xml, changes=changes, v1=case == 'v1')
    if case == 'bad-sign': body = body[:body.index('&sign=')] + '&sign=bad'
    if case == 'duplicate-form': body += '&service=alipay.service.check'
    if case == 'oversize': body += '&x=' + 'x'*65536
    result = send(client, body)
    assert result.status_code == 400 and result.text == 'fail'
    assert not calls and not db.scalar(select(ProviderMessage))
