"""合成证书与原始HTTP响应，不读取真实材料、不调用网关。"""
import base64
import json
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app import payment_config, payment_crypto as crypto, payment_providers as gw
from app.alipay_certificate_probe import METHOD, probe
from tests.test_payments import keys, cert, pem


@pytest.fixture
def identity(keys):
    c = SimpleNamespace(provider='alipay', environment='production', app_id='2021000000000001',
        merchant_id='2088000000000001', public_origin='https://synthetic.example.test',
        signing_mode='certificate', encryption_mode='AES')
    c.validation = payment_config.validate(c, keys['material'])
    return c


def response(keys, content=None, **extra):
    if content is None:
        content = keys['material']['alipay_cert']
    value = {'code':'10000', 'alipay_cert_content':base64.b64encode(content.encode()).decode()}
    return json.dumps({METHOD.replace('.', '_')+'_response':value, **extra}, separators=(',', ':'))


def test_unsigned_certificate_uses_independent_trust_not_registration(identity, keys, monkeypatch):
    calls = []
    def transport(method, url, body, headers):
        params = {k:v[0] for k,v in parse_qs(body.decode()).items()}
        signature = params.pop('sign')
        assert crypto.verify(keys['app'].public_key(), signature, '&'.join(f'{k}={v}' for k,v in sorted(params.items())))
        assert json.loads(params['biz_content']) == {'alipay_cert_sn':identity.validation['serials']['alipay_cert']}
        assert 'encrypt_type' not in params and params['app_cert_sn'] and params['alipay_root_cert_sn']
        assert method == 'POST' and url == gw.ALIPAY['production']
        calls.append(1)
        return response(keys), {'Content-Type':'text/html'}
    monkeypatch.setattr(gw, 'transport', transport)
    result = probe(identity, keys['material'])
    assert result['certificate_trusted'] and result['accepted']
    assert not result['application_verified'] and not result['response_verified']
    assert len(calls) == 1 and identity.encryption_mode == 'AES'
    assert 'PRIVATE KEY' not in json.dumps(result) and 'alipay_cert_content' not in json.dumps(result)
    # 公开证书专用路径不能改变普通业务验签契约。
    with pytest.raises(gw.PaymentError):
        gw.alipay_response(identity, keys['material'], METHOD, response(keys))


@pytest.mark.parametrize('case,stage',[
    ('html','json'), ('duplicate','json'), ('missing','response'), ('encrypted','decryption'),
    ('business','business'), ('bad-base64','certificate'), ('invalid-cert','certificate'),
    ('wrong-serial','certificate'), ('expired','certificate'), ('untrusted','certificate'),
    ('bad-sign','signature'), ('empty-sign','signature'), ('network','connection'),
])
def test_failure_is_safe_specific_and_single_request(identity, keys, monkeypatch, case, stage):
    raw = response(keys)
    marker = 'sensitive-upstream-detail-never-expose'
    if case=='html': raw='<html>'+marker+'</html>'
    elif case=='duplicate': raw='{"sign":"a","sign":"b"}'
    elif case=='missing': raw=json.dumps({'error_response':{'code':'40002','sub_msg':marker}})
    elif case=='encrypted': raw=json.dumps({METHOD.replace('.', '_')+'_response':marker})
    elif case=='business': raw=json.dumps({METHOD.replace('.', '_')+'_response':{'code':'40004','sub_msg':marker}})
    elif case=='bad-base64': raw=json.dumps({METHOD.replace('.', '_')+'_response':{'code':'10000','alipay_cert_content':'!'}})
    elif case=='invalid-cert': raw=response(keys,marker)
    elif case in {'wrong-serial','expired','untrusted'}:
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        _, certificate=cert(key,'other', keys['root_key'] if case!='untrusted' else None,
                            keys['root'].subject if case!='untrusted' else None, expired=case=='expired')
        raw=response(keys,certificate)
    elif case=='bad-sign': raw=response(keys,sign=marker)
    elif case=='empty-sign': raw=response(keys,sign='')
    calls=[]
    def transport(*args):
        calls.append(1)
        if case=='network': raise gw.PaymentError(marker)
        return raw,{}
    monkeypatch.setattr(gw,'transport',transport)
    result=probe(identity,keys['material'])
    assert result['stage']==stage and not result['accepted'] and not result['application_verified']
    assert marker not in json.dumps(result) and len(calls)==1


def test_signed_response_must_verify(identity,keys,monkeypatch):
    raw=response(keys)
    parsed=json.loads(raw)
    content=crypto.response_value(raw,METHOD.replace('.', '_')+'_response')
    parsed['sign']=crypto.sign(pem(keys['provider']),content)
    monkeypatch.setattr(gw,'transport',lambda *a:(json.dumps(parsed,separators=(',',':')),{}))
    result=probe(identity,keys['material'])
    assert result['accepted'] and result['response_verified'] and not result['application_verified']


def test_offline_failure_never_connects(identity,keys,monkeypatch):
    monkeypatch.setattr(gw,'transport',lambda *a:pytest.fail('must not connect'))
    identity.validation={'ready':False}
    assert not probe(identity,keys['material'])['accepted']
