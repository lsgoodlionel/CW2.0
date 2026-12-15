import json
import base64
from urllib.parse import parse_qs
import pytest
from app import alipay_merchant as merchant, payment_crypto as crypto
from app.alipay_material_upload import identify
from tests.test_alipay_merchant import system, keys, ledger, authorization, APP


def selected(keys):
    m=keys['material']
    return [('private.txt',m['private_key'].encode()),
            ('appCertPublicKey_'+APP+'.crt',m['app_cert'].encode()),
            ('alipayCertPublicKey_RSA2.crt',m['alipay_cert'].encode()),
            ('alipayRootCert.crt',m['root_cert'].encode()),('AES.txt',m['aes_key'].encode())]


def test_batch_identification_and_http_encrypted_disabled_save(system, keys):
    db,tenant,other,user,platform,client,calls,switches=system
    app=merchant.application(db)
    original=crypto.unseal(app.encrypted_material)
    values={**app.settings_json,'expected_revision':app.revision,'enabled':True}
    body=[('files',(n,v,'application/octet-stream')) for n,v in reversed(selected(keys))]
    response=client.post('/api/platform/alipay-merchant-application/materials',
                         headers=authorization(platform),data={'configuration':json.dumps(values)},files=body)
    assert response.status_code==200,response.text
    result=response.json()
    assert len(result['detected'])==5 and not result['configuration']['enabled']
    assert result['configuration']['validation']['ready']
    assert 'PRIVATE KEY' not in response.text and keys['material']['aes_key'] not in response.text
    db.expire_all()
    app=merchant.application(db)
    assert crypto.unseal(app.encrypted_material)==original
    assert app.revision!=values['expected_revision'] and not calls
    replay=client.post('/api/platform/alipay-merchant-application/materials',headers=authorization(platform),
                       data={'configuration':json.dumps(values)},files=body)
    assert replay.status_code==409
    assert client.post('/api/platform/alipay-merchant-application/materials',headers=authorization(user,tenant),
                       data={'configuration':json.dumps(values)},files=body).status_code==403


@pytest.mark.parametrize('case',['duplicate','invalid','csr','oversize','reference','wrong-app'])
def test_invalid_batch_never_changes_existing_application(system, keys, case):
    db,tenant,other,user,platform,client,calls,switches=system
    app=merchant.application(db)
    before=(app.revision,app.encrypted_material,app.enabled)
    values={**app.settings_json,'expected_revision':app.revision}
    files=selected(keys)
    if case=='duplicate':files.append(files[0])
    elif case=='invalid':files.append(('notes.txt',b'not a credential'))
    elif case=='csr':files=[('request.csr',b'-----BEGIN CERTIFICATE REQUEST-----')]
    elif case=='oversize':files=[('big.key',b'x'*64001)]
    elif case=='reference':values['reference']='old-reference'
    elif case=='wrong-app':files=[('appCertPublicKey_2021000000000099.crt',keys['material']['app_cert'].encode())]
    response=client.post('/api/platform/alipay-merchant-application/materials',headers=authorization(platform),
        data={'configuration':json.dumps(values)},files=[('files',(n,v)) for n,v in files])
    assert response.status_code in (422,413)
    db.expire_all()
    app=merchant.application(db)
    assert (app.revision,app.encrypted_material,app.enabled)==before and not calls


def test_partial_aes_and_bom_material_recognition(keys):
    assert identify([('arbitrary.txt',b'\xef\xbb\xbf'+keys['material']['aes_key'].encode())],APP,'certificate')=={'aes_key':keys['material']['aes_key']}
    assert set(identify([('unlabelled.pem',keys['material']['app_cert'].encode()),selected(keys)[0]],APP,'certificate'))=={'app_cert','private_key'}
    bundle=(keys['material']['alipay_cert']*2).encode()
    assert identify([('alipayCertPublicKey_RSA2.crt',bundle)],APP,'certificate')['alipay_cert'].encode()==bundle.strip()


def test_intermediate_and_rotated_signers(keys):
    from cryptography.hazmat.primitives.asymmetric import rsa
    from tests.test_payments import cert
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    intermediate, chain = cert(ca_key, 'intermediate', keys['root_key'], keys['root'].subject, ca=True)
    second, leaf = cert(keys['provider'], 'rotated', ca_key, intermediate.subject)
    bundle = keys['material']['alipay_cert'] + chain + leaf
    assert set(identify([('alipayCertPublicKey_RSA2.crt', bundle.encode())], APP, 'certificate')) == {'alipay_cert'}
    signers = crypto.alipay_signers(crypto.certificates(bundle), [keys['root']])
    assert len(signers) == 2 and second in signers
    assert not crypto.alipay_signers(crypto.certificates(bundle + keys['material']['root_cert']), [])


@pytest.mark.parametrize('accepted',[True,False])
def test_saved_probe(system, keys, monkeypatch, accepted):
    db,tenant,other,user,platform,client,calls,switches=system
    revision = merchant.application(db).revision
    def probe(method, url, body, headers):
        params = {k:v[0] for k,v in parse_qs(body.decode()).items()}
        assert params['method'] == 'alipay.open.app.alipaycert.download'
        assert 'encrypt_type' not in params
        calls.append(params['method'])
        value = {'code': '10000' if accepted else '40004',
                 'alipay_cert_content':base64.b64encode(keys['material']['alipay_cert'].encode()).decode()}
        return json.dumps({'alipay_open_app_alipaycert_download_response':value}), {'Content-Type':'text/html'}
    monkeypatch.setattr(merchant.gateway, 'transport', probe)
    path = '/api/platform/alipay-merchant-application/verify'
    assert client.post(path, params={'revision':revision},headers=authorization(user,tenant)).status_code == 403
    assert client.post(path, params={'revision':'stale'},headers=authorization(platform)).status_code == 409
    response = client.post(path,params={'revision':revision},headers=authorization(platform))
    assert response.status_code == 200 and response.json()['accepted'] == accepted
    assert response.json()['diagnostic_id'] and 'synthetic-private-response' not in response.text
    assert len(calls) == 1
