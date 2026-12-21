"""只传输加密备份；HTTP不跟随重定向、SSH先核固定主机指纹。"""
import base64
import hashlib
import hmac
import importlib.util
import io
import ipaddress
import os
import queue
import socket
import ssl
import threading
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit, quote


def capabilities():
    return {'webdav':True,'s3':importlib.util.find_spec('boto3') is not None,'sftp':importlib.util.find_spec('paramiko') is not None}


def host_ips(host, port, allow_private=False):
    box=queue.Queue()
    def resolve():
        try:box.put(socket.getaddrinfo(host,port,type=socket.SOCK_STREAM))
        except Exception:box.put(None)
    threading.Thread(target=resolve,daemon=True).start()
    values=box.get(timeout=8)
    if not values:raise ValueError('备份目标域名无法解析')
    ips=sorted({v[4][0] for v in values})
    for value in ips:
        ip=ipaddress.ip_address(value)
        testing=os.getenv('CW_PLATFORM_BACKUP_TEST_NETWORK')=='1'
        if (ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified) and not testing:raise ValueError('不允许使用回环、链路本地或元数据地址作为备份目标')
        if ip.is_private and not allow_private and not testing:raise ValueError('内网存储须明确确认授权访问后再校验')
    return ips


def endpoint(config):
    parsed=urlsplit(config['endpoint'])
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:raise ValueError('远程备份地址须为无账号、查询串或片段的HTTPS地址')
    host_ips(parsed.hostname,parsed.port or 443,config.get('allow_private',False))
    return parsed


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def checksum(stream):
    h=hashlib.sha256();deadline=time.monotonic()+900
    while part:=stream.read(1024*1024):
        if time.monotonic()>deadline:raise TimeoutError('远程备份校验超过时限')
        h.update(part)
    return h.hexdigest()


def prefix(config):
    raw=config.get('directory','cw2').strip('/')
    if '..' in PurePosixPath(raw).parts or '\\' in raw:raise ValueError('远程备份目录不能包含上级路径')
    return raw


@contextmanager
def storage(config, credentials):
    mode=config['mode']
    if mode=='webdav':
        endpoint(config)
        context=ssl.create_default_context(cadata=config.get('ca_pem') or None)
        opener=urllib.request.build_opener(NoRedirect(),urllib.request.HTTPSHandler(context=context))
        authorization='Basic '+base64.b64encode((credentials['username']+':'+credentials['password']).encode()).decode()
        def request(key,method,body=None,size=None):
            url=config['endpoint'].rstrip('/')+'/'+quote(key,safe='/')
            headers={'Authorization':authorization,'Content-Type':'application/octet-stream'}
            if size is not None:headers['Content-Length']=str(size)
            return opener.open(urllib.request.Request(url,data=body,headers=headers,method=method),timeout=30)
        class WebDAV:
            def upload(self,path,key):
                with path.open('rb') as body,request(key,'PUT',body,path.stat().st_size) as response:
                    if response.status not in (200,201,204):raise ValueError('远程写入未确认')
            def sha256(self,key):
                with request(key,'GET') as response:return checksum(response)
            def delete(self,key):
                try:
                    with request(key,'DELETE'):pass
                except urllib.error.HTTPError as exc:
                    if exc.code!=404:raise
        yield WebDAV();return
    if mode=='s3':
        endpoint(config)
        import boto3
        from botocore.config import Config
        ca_directory=None
        ca_path=None
        if config.get('ca_pem'):
            ssl.create_default_context(cadata=config['ca_pem'])
            ca_directory=tempfile.TemporaryDirectory(prefix='cw-backup-ca-')
            ca_path=Path(ca_directory.name)/'ca.pem'
            ca_path.write_text(config['ca_pem']);ca_path.chmod(0o600)
        try:
            client=boto3.client('s3',endpoint_url=config['endpoint'],region_name=config.get('region') or 'us-east-1',
            aws_access_key_id=credentials['access_key_id'],aws_secret_access_key=credentials['secret_access_key'],
            verify=str(ca_path) if ca_path else True,config=Config(signature_version='s3v4',connect_timeout=10,read_timeout=30,retries={'max_attempts':0},s3={'addressing_style':'path'}))
        except Exception:
            if ca_directory:ca_directory.cleanup()
            raise
        class S3:
            def upload(self,path,key):
                with path.open('rb') as body:client.put_object(Bucket=config['bucket'],Key=key,Body=body,ContentLength=path.stat().st_size)
            def sha256(self,key):
                response=client.get_object(Bucket=config['bucket'],Key=key)
                try:return checksum(response['Body'])
                finally:response['Body'].close()
            def delete(self,key):client.delete_object(Bucket=config['bucket'],Key=key)
        try:yield S3()
        finally:
            client.close()
            if ca_directory:ca_directory.cleanup()
        return
    if mode=='sftp':
        import paramiko
        port=int(config.get('port') or 22);ips=host_ips(config['host'],port,config.get('allow_private',False))
        transport=paramiko.Transport((ips[0],port));transport.banner_timeout=10;transport.auth_timeout=15
        client=None
        try:
            transport.start_client(timeout=10)
            actual='SHA256:'+base64.b64encode(hashlib.sha256(transport.get_remote_server_key().asbytes()).digest()).decode().rstrip('=')
            if not hmac.compare_digest(actual,config.get('host_key_sha256','')):raise ValueError('SFTP主机公钥指纹不匹配，未发送认证资料')
            if credentials.get('private_key'):
                key=None
                for cls in (paramiko.RSAKey,paramiko.Ed25519Key,paramiko.ECDSAKey):
                    try:key=cls.from_private_key(io.StringIO(credentials['private_key']),password=credentials.get('key_passphrase') or None);break
                    except paramiko.SSHException:continue
                if key is None:raise ValueError('SFTP私钥格式或口令无效')
                transport.auth_publickey(credentials['username'],key)
            else:transport.auth_password(credentials['username'],credentials['password'])
            client=paramiko.SFTPClient.from_transport(transport);client.get_channel().settimeout(30)
            root=config.get('directory') or '.'
            if '..' in PurePosixPath(root).parts:raise ValueError('SFTP目录不能包含上级路径')
            class SFTP:
                def upload(self,path,key):client.put(str(path),root.rstrip('/')+'/'+PurePosixPath(key).name,confirm=True)
                def sha256(self,key):
                    with client.open(root.rstrip('/')+'/'+PurePosixPath(key).name,'rb') as stream:return checksum(stream)
                def delete(self,key):
                    try:client.remove(root.rstrip('/')+'/'+PurePosixPath(key).name)
                    except FileNotFoundError:pass
            yield SFTP()
        finally:
            if client:client.close()
            transport.close()
        return
    raise ValueError('未知远程备份方式')
