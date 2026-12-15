"""合成附件实际HTTP权限与ZIP只读预览边界，不使用生产材料。"""
import json
import stat
import zipfile
import pytest
from fastapi import HTTPException
from app import attachment_preview as preview, models
from app.routers.attachments import router
from tests.test_alipay_merchant import system, keys, ledger, authorization


def zipped(tmp_path, entries):
    p=tmp_path/'original.zip'
    with zipfile.ZipFile(p,'w',zipfile.ZIP_DEFLATED) as z:
        for name,raw in entries:z.writestr(name,raw)
    return p


def test_json_precision_and_escaped_text(tmp_path):
    p=tmp_path/'record.json'
    p.write_text('{"source":"支付宝已验签账务接口","transaction":{"id":12345678901234567890,"amount":0.03,"note":"<script>alert(1)</script>"}}')
    before=p.read_bytes();data=preview.data(p,p.name)
    assert data['kind']=='json' and '12345678901234567890' in data['text']
    assert json.loads(data['text'])['transaction']['amount']=='0.03' and p.read_bytes()==before
    p.write_text('{"escaped":"\\ud800"}')
    assert '\\ud800' in preview.data(p,p.name)['text']


def test_zip_csv_json_binary_and_unchanged_file(tmp_path):
    csv='账务流水号,收入,支出,备注\r\n12345678901234567890,5.00,0,"测试,含逗号"\r\nT2,0,-0.03,=1+1\r\n'
    path=zipped(tmp_path,[('账单.csv',csv.encode('gb18030')),('record.json',b'{"amount":5.00}'),('document.pdf',b'%PDF-1.4\n%%EOF')])
    before=path.read_bytes();manifest=preview.data(path,path.name)
    assert manifest['kind']=='archive' and len(manifest['entries'])==3
    assert manifest['entries'][0]['name']=='账单.csv'
    table=preview.data(path,path.name,0)
    assert table['encoding']=='gb18030' and table['rows'][1][3]=='测试,含逗号' and table['rows'][2][3]=='=1+1'
    assert preview.data(path,path.name,1)['kind']=='json'
    assert preview.data(path,path.name,2)['kind']=='binary'
    assert preview.binary_member(path,2)[1]=='application/pdf'
    assert path.read_bytes()==before and list(tmp_path.iterdir())==[path]


@pytest.mark.parametrize('name',['../outside.csv','/absolute.txt','C:\\bad.txt','nested.zip','page.html','x.svg'])
def test_unsafe_entries_not_read(tmp_path,name):
    path=zipped(tmp_path,[(name,b'unsafe')]);item=preview.data(path,path.name)['entries'][0]
    assert not item['previewable'] and item['reason']
    with pytest.raises(HTTPException):preview.data(path,path.name,0)


def test_symlink_duplicate_names_and_bounds(tmp_path):
    path=tmp_path/'original.zip'
    with zipfile.ZipFile(path,'w') as z:
        link=zipfile.ZipInfo('link.txt');link.create_system=3;link.external_attr=(stat.S_IFLNK|0o777)<<16
        z.writestr(link,'target');z.writestr('same.txt','first')
        with pytest.warns(UserWarning):z.writestr('same.txt','second')
    assert not preview.data(path,path.name)['entries'][0]['previewable']
    assert preview.data(path,path.name,1)['text']=='first' and preview.data(path,path.name,2)['text']=='second'
    for index in (-1,3):
        with pytest.raises(HTTPException) as e:preview.data(path,path.name,index)
        assert e.value.status_code==404


def test_resource_limits_and_corruption(tmp_path,monkeypatch):
    p=tmp_path/'bad.zip';p.write_bytes(b'not a zip')
    with pytest.raises(HTTPException):preview.data(p,p.name)
    p=zipped(tmp_path,[('large.txt',b'0'*(2*1024*1024))])
    assert not preview.data(p,p.name)['entries'][0]['previewable']
    monkeypatch.setattr(preview,'MAX_ENTRIES',0)
    with pytest.raises(HTTPException) as e:preview.data(p,p.name)
    assert e.value.status_code==413


def test_invalid_deep_large_json_and_csv_truncation(tmp_path):
    p=tmp_path/'record.json'
    for raw in ['invalid','['*40+'1'+']'*40,'{"x":NaN}']:
        p.write_text(raw)
        with pytest.raises(HTTPException):preview.data(p,p.name)
    p.write_bytes(b' '* (preview.MAX_TEXT+1))
    with pytest.raises(HTTPException) as e:preview.data(p,p.name)
    assert e.value.status_code==413
    csv=tmp_path/'bill.csv';csv.write_text('a,b\n'*1002);result=preview.data(csv,csv.name)
    assert len(result['rows'])==1000 and result['truncated']


def test_fake_binary_mime_rejected(tmp_path):
    p=zipped(tmp_path,[('fake.pdf',b'<html>active</html>')])
    with pytest.raises(HTTPException) as e:preview.binary_member(p,0)
    assert e.value.status_code==415


def test_http_tenant_permissions_download_and_missing_file(system,tmp_path):
    db,tenant,other,user,platform,client,calls,switches=system;client.app.include_router(router)
    p=zipped(tmp_path,[('bill.csv','流水号,金额\nT1,5\n'.encode()),('record.json',b'{"amount":5}'),('document.pdf',b'%PDF-1.4\n%%EOF')])
    a=models.Attachment(tenant_id=tenant.id,kind='payment_record',original_name='官方账单.zip',stored_path=str(p),mime_type='application/zip',size_bytes=p.stat().st_size)
    b=models.Attachment(tenant_id=other.id,kind='payment_record',original_name='other-private.zip',stored_path=str(p),mime_type='application/zip',size_bytes=p.stat().st_size)
    db.add_all([a,b]);db.commit();aid,bid=a.id,b.id;headers=authorization(user,tenant);base=f'/api/attachments/{aid}'
    for url in (base+'/preview-data',base+'/preview-entry?entry_index=2'):
        assert client.get(url).status_code==401
        assert client.get(url,headers=authorization(platform)).status_code==403
    result=client.get(base+'/preview-data',headers=headers)
    assert result.status_code==200 and result.json()['entries'][0]['previewable']
    assert result.headers['cache-control']=='no-store'
    assert client.get(base+'/preview-data?entry_index=0',headers=headers).json()['kind']=='table'
    assert client.get(base+'/preview-data?entry_index=1',headers=headers).json()['kind']=='json'
    pdf=client.get(base+'/preview-entry?entry_index=2',headers=headers)
    assert pdf.status_code==200 and pdf.content.startswith(b'%PDF-') and pdf.headers['x-content-type-options']=='nosniff'
    assert client.get(base+'/download',headers=headers).content==p.read_bytes()
    for suffix in ('preview-data','preview-data?entry_index=0','preview-entry?entry_index=2'):
        assert client.get(f'/api/attachments/{bid}/'+suffix,headers=headers).status_code==404
    p.unlink();assert client.get(base+'/preview-data',headers=headers).status_code==410
