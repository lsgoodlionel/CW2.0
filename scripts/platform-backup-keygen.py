#!/usr/bin/env python3
"""部署负责人离线生成平台备份专用恢复密钥；私钥永不上传平台。"""
import argparse
import hashlib
import os
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def generate(folder, bits=3072):
    if bits not in (2048, 3072, 4096):raise ValueError("恢复密钥位数须为 2048、3072 或 4096")
    folder=Path(folder).resolve();folder.mkdir(parents=True,exist_ok=True,mode=0o700)
    if folder.stat().st_mode&0o077:raise ValueError('恢复密钥目录须为700权限')
    private=folder/'cw-platform-recovery-private.pem';public=folder/'cw-platform-recovery-public.pem'
    if private.exists() or public.exists():raise ValueError('目标已有恢复材料，禁止覆盖')
    key=rsa.generate_private_key(public_exponent=65537,key_size=bits)
    der=key.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
    values=[(private,key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())),
            (public,key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))]
    for path,value in values:
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as out:out.write(value)
    return hashlib.sha256(der).hexdigest()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--directory',required=True)
    parser.add_argument('--bits',type=int,choices=(2048,3072,4096),default=3072)
    args=parser.parse_args()
    try:fingerprint=generate(args.directory,args.bits)
    except ValueError as exc:raise SystemExit(str(exc)) from None
    print('已生成独立恢复材料；私钥仅留在所选受限目录，平台页面只上传public.pem。')
    print('部署侧登记 CW_PLATFORM_BACKUP_RECOVERY_KEY_FINGERPRINT='+fingerprint)
