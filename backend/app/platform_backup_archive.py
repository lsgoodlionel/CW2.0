"""全平台一致性数据+上传文件清单，RSA封装AES流式加密；恢复私钥不进入服务端设置。"""
import base64
import codecs
import hashlib
import json
import os
import re
import struct
import tempfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZIP_DEFLATED
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from sqlalchemy import MetaData, select
from .config import settings
from .recovery_recipient import restore_recipient
from .version import APP_VERSION, build_commit

MAGIC=b'CWPB1\x00'
CHUNK=1024*1024


def wire(value):
    if isinstance(value,bytes):return {'$bytes':base64.b64encode(value).decode()}
    if isinstance(value,(Decimal,date,datetime)):return str(value) if isinstance(value,Decimal) else value.isoformat()
    raise TypeError('不支持的数据库字段类型')


def canonical(value):return json.dumps(value,default=wire,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
def digest(data):return hashlib.sha256(data).hexdigest()


def file_digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        while chunk:=f.read(CHUNK):h.update(chunk)
    return h.hexdigest()


def public_key(pem):
    key=serialization.load_pem_public_key(pem.encode())
    if not isinstance(key,rsa.RSAPublicKey) or key.key_size<2048:raise ValueError('备份恢复公钥须为RSA 2048位或以上；请勿使用支付证书私钥')
    der=key.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
    return key,digest(der)


def parse_public_key_text(raw: bytes):
    """Recognize one RSA public key in PEM or Base64 DER, without accepting private material."""
    if len(raw) > 20000:
        raise ValueError('文件过大')
    encoding = 'utf-16' if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else 'utf-8-sig'
    text = raw.decode(encoding).strip()
    boundaries = re.findall(r'-----((?:BEGIN|END) [A-Z0-9 ]+)-----', text)
    if boundaries:
        if boundaries not in (['BEGIN PUBLIC KEY', 'END PUBLIC KEY'],
                              ['BEGIN RSA PUBLIC KEY', 'END RSA PUBLIC KEY']):
            raise ValueError('只允许单份公钥')
        start, end = (f'-----{line}-----' for line in boundaries)
        text = text.split(start, 1)[1].split(end, 1)[0]
    der = base64.b64decode(''.join(text.split()), validate=True)
    key = serialization.load_der_public_key(der)
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
        raise ValueError('须使用 RSA 2048 位或以上恢复公钥')
    spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    pkcs1 = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.PKCS1)
    if der not in (spki, pkcs1):
        raise ValueError('公钥文件含其他数据')
    pem = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return pem.decode(), digest(spki), key.key_size


def snapshot(engine, target, backup_root, max_bytes):
    """独立数据库快照；文件二次校验且拒绝符号链接、缺失或越界存储路径。"""
    upload=Path(settings.upload_dir).resolve();excluded=Path(backup_root).resolve()
    Path(target).touch(mode=0o600,exist_ok=False)
    tables={};files={};total=0
    connection=engine.connect()
    if engine.dialect.name=='postgresql':connection=connection.execution_options(isolation_level='REPEATABLE READ')
    try:
        with connection.begin():
            meta=MetaData();meta.reflect(bind=connection)
            for name,table in sorted(meta.tables.items()):
                values=[dict(row) for row in connection.execute(select(table)).mappings()]
                values.sort(key=canonical)
                raw=canonical(values)
                total+=len(raw)
                if total>max_bytes:raise ValueError('备份数据超过当前配置大小上限')
                tables[name]={'rows':values,'columns':[c.name for c in table.columns],'sha256':digest(raw)}
            with ZipFile(target,'w',ZIP_DEFLATED,compresslevel=4) as archive:
                for path in sorted(upload.rglob('*')):
                    if path==excluded or excluded in path.parents:continue
                    if path.is_symlink():raise ValueError('上传目录存在符号链接，未生成可能越界的备份')
                    if not path.is_file():continue
                    before=path.stat();total+=before.st_size
                    if total>max_bytes:raise ValueError('备份文件超过当前配置大小上限')
                    relative=path.relative_to(upload).as_posix();sha=file_digest(path)
                    archive.write(path,'files/'+relative)
                    after=path.stat()
                    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns) or file_digest(path)!=sha:raise ValueError('附件在备份期间变化，请重新备份')
                    files[relative]={'sha256':sha,'bytes':before.st_size}
                for name,data in tables.items():
                    for row in data['rows']:
                        value=row.get('stored_path')
                        if value and name!='platform_backup_jobs':
                            path=Path(value)
                            try:relative=path.resolve().relative_to(upload).as_posix()
                            except ValueError:raise ValueError('业务附件存储路径不在上传根目录，需运维核实后备份') from None
                            if relative not in files:raise ValueError('数据库引用的附件缺失，未把不完整备份标为成功')
                manifest={'format':'cw-platform-1','version':APP_VERSION,'commit':build_commit(),
                    'created_at':datetime.now(timezone.utc).isoformat(),'upload_root':str(upload),
                    'tables':tables,'files':files,'recovery_settings':{'auth_secret':settings.auth_secret,'deploy_mode':settings.deploy_mode},
                    'notice':'全平台受限备份；恢复须新空数据库/上传目录并暂停外发，私钥与部署配置由运维独立保管'}
                archive.writestr('manifest.json',canonical(manifest))
    finally:connection.close()
    return {'tables':len(tables),'rows':sum(len(t['rows']) for t in tables.values()),'files':len(files),'plaintext_bytes':total}


def encrypt(source, target, pem):
    key,fingerprint=public_key(pem);secret=os.urandom(32);nonce=os.urandom(12)
    wrapped=key.encrypt(secret,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
    header=canonical({'algorithm':'RSA-OAEP-SHA256/AES-256-GCM','key_fingerprint':fingerprint,
        'nonce':base64.b64encode(nonce).decode(),'key':base64.b64encode(wrapped).decode()})
    encryptor=Cipher(algorithms.AES(secret),modes.GCM(nonce)).encryptor();encryptor.authenticate_additional_data(header)
    with open(target,'wb') as out,open(source,'rb') as inp:
        os.chmod(target,0o600);out.write(MAGIC+struct.pack('>I',len(header))+header)
        while chunk:=inp.read(CHUNK):out.write(encryptor.update(chunk))
        out.write(encryptor.finalize());out.write(encryptor.tag);out.flush();os.fsync(out.fileno())
    # 瞬时数据密钥仅用于本次写后完整验证，不持久化、不返回客户端。
    if _decrypt_digest(target,secret)!=file_digest(source):raise ValueError('加密备份写后核验失败')
    return fingerprint


def envelope(stream):
    if stream.read(len(MAGIC))!=MAGIC:raise ValueError('不是CW全平台加密备份')
    length=struct.unpack('>I',stream.read(4))[0]
    if not 0<length<=16384:raise ValueError('加密备份头无效')
    raw=stream.read(length);return raw,json.loads(raw)


def _decrypt_digest(path, secret, output=None):
    h=hashlib.sha256()
    with open(path,'rb') as inp:
        raw,head=envelope(inp);start=inp.tell();inp.seek(-16,2);tag=inp.read(16);end=inp.tell()-16;inp.seek(start)
        decryptor=Cipher(algorithms.AES(secret),modes.GCM(base64.b64decode(head['nonce']),tag)).decryptor();decryptor.authenticate_additional_data(raw)
        remaining=end-start
        while remaining:
            chunk=inp.read(min(CHUNK,remaining))
            if not chunk:raise ValueError('加密备份被截断')
            remaining-=len(chunk);plain=decryptor.update(chunk);h.update(plain)
            if output:output.write(plain)
        tail=decryptor.finalize();h.update(tail)
        if output:output.write(tail)
    return h.hexdigest()


def decrypt(path, private_pem, target):
    with open(path,'rb') as inp:_,head=envelope(inp)
    key=restore_recipient(private_pem,head)
    secret=key.decrypt(base64.b64decode(head['key']),padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
    try:
        with open(target,'wb') as out:
            os.chmod(target,0o600);_decrypt_digest(path,secret,out)
        with ZipFile(target) as archive:
            if archive.testzip():raise ValueError('备份ZIP校验失败')
            manifest=json.loads(archive.read('manifest.json'))
            if manifest['format']!='cw-platform-1':raise ValueError('未知备份格式')
            for table in manifest['tables'].values():
                if digest(canonical(table['rows']))!=table['sha256']:raise ValueError('数据表摘要不一致')
            for name,fact in manifest['files'].items():
                part=PurePosixPath(name)
                if part.is_absolute() or '..' in part.parts:raise ValueError('备份文件路径越界')
                content=archive.read('files/'+name)
                if len(content)!=fact['bytes'] or digest(content)!=fact['sha256']:raise ValueError('备份附件摘要不一致')
        return manifest
    except Exception:
        Path(target).unlink(missing_ok=True);raise
