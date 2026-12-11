#!/usr/bin/env python3
"""固定发布镜像的可校验离线交付。仅 docker save/load，不操作服务或数据库。"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile


def command(args, **kwargs):
    return subprocess.run(args, check=True, timeout=300, **kwargs)


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for data in iter(lambda:f.read(1024*1024),b''):h.update(data)
    return h.hexdigest()


def identity(info, commit):
    if info.get('Os')!='linux' or info.get('Architecture')!='amd64':raise ValueError('离线包仅接受linux/amd64镜像')
    if info.get('Config',{}).get('Labels',{}).get('org.opencontainers.image.revision')!=commit:raise ValueError('镜像构建提交不匹配')


def saved_config(tar, image, commit):
    members={}
    for member in tar:
        if member.name in members or member.name.startswith('/') or '..' in Path(member.name).parts or not (member.isfile() or member.isdir()):raise ValueError('镜像归档路径无效')
        members[member.name]=member
    member=members.get('manifest.json')
    if not member or member.size>2*1024*1024:raise ValueError('缺少镜像清单')
    manifest=json.load(tar.extractfile(member))
    if len(manifest)!=1 or manifest[0].get('RepoTags')!=[image]:raise ValueError('镜像清单标签不匹配')
    config=members.get(manifest[0]['Config'])
    if not config or config.size>2*1024*1024:raise ValueError('缺少镜像配置')
    raw=tar.extractfile(config).read()
    data=json.loads(raw)
    identity({'Os':data.get('os'),'Architecture':data.get('architecture'),'Config':data.get('config')},commit)
    return 'sha256:'+hashlib.sha256(raw).hexdigest()


def verify(path, version, commit, component):
    name=f'CW2-{component}-{version}-linux-amd64'
    meta=json.loads((path/(name+'.json')).read_text())
    archive=path/(name+'.tar.gz')
    if meta.get('version')!=version or meta.get('commit')!=commit or meta.get('component')!=component:raise ValueError('离线包发布身份不匹配')
    if archive.is_symlink() or sha(archive)!=meta.get('sha256'):raise ValueError('离线包文件摘要不匹配')
    image=f'ghcr.io/lsgoodlionel/cw2-{component}:{version}'
    if meta.get('image')!=image:raise ValueError('镜像引用不匹配')
    # 只读tar，不提取文件；拒绝重复路径、目录逃逸及错误镜像清单。
    with tarfile.open(archive,'r:gz') as tar:
        if saved_config(tar,image,commit)!=meta.get('image_config_id',meta.get('image_id')):raise ValueError('镜像配置摘要不匹配')
    return meta,archive


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['export','verify','load'])
    parser.add_argument('--directory',type=Path,required=True)
    parser.add_argument('--version',required=True)
    parser.add_argument('--commit',required=True)
    parser.add_argument('--component',choices=['backend','frontend'],required=True)
    parser.add_argument('--registry-digest',default='')
    args=parser.parse_args()
    if args.registry_digest and not re.fullmatch(r'sha256:[0-9a-f]{64}',args.registry_digest):parser.error('官方镜像digest格式无效')
    if not re.fullmatch(r'v\d+\.\d+\.\d+',args.version) or not re.fullmatch(r'[0-9a-f]{40}',args.commit):parser.error('须提供固定v版本和完整40位提交')
    args.directory.mkdir(parents=True,exist_ok=True)
    name=f'CW2-{args.component}-{args.version}-linux-amd64'
    image=f'ghcr.io/lsgoodlionel/cw2-{args.component}:{args.version}'
    if args.action=='export':
        info=json.loads(command(['docker','image','inspect',image],capture_output=True,text=True).stdout)[0]
        identity(info,args.commit)
        raw=args.directory/(name+'.tar')
        archive=args.directory/(name+'.tar.gz')
        try:
            command(['docker','save','--output',str(raw),image])
            with tarfile.open(raw,'r:') as tar:config_id=saved_config(tar,image,args.commit)
            with raw.open('rb') as src,archive.open('wb') as dst,gzip.GzipFile(fileobj=dst,mode='wb',mtime=0) as z:
                for data in iter(lambda:src.read(1024*1024),b''):z.write(data)
        finally:raw.unlink(missing_ok=True)
        meta=dict(version=args.version,commit=args.commit,component=args.component,image=image,export_image_id=info['Id'],image_config_id=config_id,registry_digest=args.registry_digest,sha256=sha(archive),bytes=archive.stat().st_size,source='GitHub Actions official release image; linux/amd64')
        (args.directory/(name+'.json')).write_text(json.dumps(meta,indent=2)+'\n')
        (args.directory/(name+'.sha256')).write_text(meta['sha256']+'  '+archive.name+'\n')
    meta,archive=verify(args.directory,args.version,args.commit,args.component)
    if args.action=='load':
        command(['docker','load','--input',str(archive)])
        info=json.loads(command(['docker','image','inspect',image],capture_output=True,text=True).stdout)[0]
        identity(info,args.commit)
        expected=meta.get('image_config_id',meta.get('image_id'))
        if info['Id']!=expected:
            # containerd模式的inspect.Id可能为manifest摘要，与经典Docker配置ID不同。
            # 再保存当前精确标签，比较配置内容身份；不将二者误判为同一个digest。
            with tempfile.NamedTemporaryFile(suffix='.tar') as local:
                command(['docker','save','--output',local.name,image])
                with tarfile.open(local.name,'r:') as tar:
                    if saved_config(tar,image,args.commit)!=expected:raise ValueError('已加载镜像配置与发布包不一致')
        command(['docker','tag',image,f'ghcr.io/lsgoodlionel/cw2-{args.component}:sha-{args.commit[:7]}'])
    print(json.dumps(dict(ok=True,action=args.action,image=image,commit=args.commit),ensure_ascii=False))


if __name__=='__main__':main()
