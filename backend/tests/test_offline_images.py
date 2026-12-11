"""官方离线包身份、摘要与路径检查；不访问网络或改Docker服务。"""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

import pytest

spec=importlib.util.spec_from_file_location('offline_images',Path(__file__).resolve().parents[2]/'scripts/offline-images.py')
offline=importlib.util.module_from_spec(spec);spec.loader.exec_module(offline)
SHA='a'*40
VERSION='v2.0.99'


def bundle(tmp_path,*,labels=None,tag=None,extra=None):
    image='ghcr.io/lsgoodlionel/cw2-backend:'+VERSION
    raw=json.dumps(dict(os='linux',architecture='amd64',config={'Labels':labels or {'org.opencontainers.image.revision':SHA}})).encode()
    config=hashlib.sha256(raw).hexdigest()+'.json'
    manifest=json.dumps([{'Config':config,'RepoTags':[tag or image],'Layers':[]}]).encode()
    name='CW2-backend-'+VERSION+'-linux-amd64'
    archive=tmp_path/(name+'.tar.gz')
    with tarfile.open(archive,'w:gz') as tar:
        for key,value in [('manifest.json',manifest),(config,raw)]+([extra] if extra else []):
            item=tarfile.TarInfo(key);item.size=len(value);tar.addfile(item,io.BytesIO(value))
    meta=dict(version=VERSION,commit=SHA,component='backend',image=image,image_id='sha256:'+hashlib.sha256(raw).hexdigest(),sha256=offline.sha(archive))
    (tmp_path/(name+'.json')).write_text(json.dumps(meta))
    return archive


def test_verified_archive_uses_fixed_full_commit_and_config_digest(tmp_path):
    bundle(tmp_path)
    meta,path=offline.verify(tmp_path,VERSION,SHA,'backend')
    assert meta['commit']==SHA and path.exists()


@pytest.mark.parametrize('change',['hash','commit','tag','path','revision'])
def test_tampering_and_wrong_identity_rejected(tmp_path,change):
    archive=bundle(tmp_path,tag='untrusted:latest' if change=='tag' else None,
                   extra=('../escape',b'x') if change=='path' else None,
                   labels={'org.opencontainers.image.revision':'b'*40} if change=='revision' else None)
    if change=='hash':archive.write_bytes(archive.read_bytes()+b'changed')
    with pytest.raises(ValueError):offline.verify(tmp_path,VERSION,'b'*40 if change=='commit' else SHA,'backend')


def test_containerd_engine_id_is_not_compared_as_configuration_id(tmp_path):
    bundle(tmp_path)
    path=next(tmp_path.glob('*.json'))
    meta=json.loads(path.read_text())
    meta['image_config_id']=meta.pop('image_id')
    meta['export_image_id']='sha256:'+'c'*64
    path.write_text(json.dumps(meta))
    verified,_=offline.verify(tmp_path,VERSION,SHA,'backend')
    assert verified['image_config_id']!=verified['export_image_id']


def test_load_verifies_saved_config_when_engine_reports_manifest_id(tmp_path,monkeypatch):
    archive=bundle(tmp_path)
    calls=[]
    class Result:
        stdout=json.dumps([{'Os':'linux','Architecture':'amd64','Id':'sha256:'+'d'*64,'Config':{'Labels':{'org.opencontainers.image.revision':SHA}}}])
    def fake(args,**kwargs):
        calls.append(args)
        if args[1]=='save':
            import gzip
            Path(args[args.index('--output')+1]).write_bytes(gzip.decompress(archive.read_bytes()))
        return Result()
    monkeypatch.setattr(offline,'command',fake)
    monkeypatch.setattr('sys.argv',['offline-images.py','load','--directory',str(tmp_path),'--version',VERSION,'--commit',SHA,'--component','backend'])
    offline.main()
    assert any(c[1]=='save' for c in calls) and calls[-1][1]=='tag'
