"""本机真实TLS/SigV4与SSH/SFTP，材料全部合成。"""
import base64,hashlib,io,ipaddress,os,socket,ssl,threading
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import pytest,paramiko
from botocore.auth import S3SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from cryptography import x509
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from app import platform_backup_remote as remote

@pytest.fixture
def tls(tmp_path):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048);name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'localhost')]);at=datetime.now(timezone.utc)
    cert=x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(at-timedelta(minutes=1)).not_valid_after(at+timedelta(days=1)).add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]),critical=False).sign(key,hashes.SHA256())
    crt=tmp_path/'server.crt';pem=tmp_path/'server.key';crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM));pem.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()));return crt,pem

@contextmanager
def s3_server(tls):
    objects={};events=[]
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        def log_message(self,*args):pass
        def handle_request(self):
            def chunks(stream):
                parts=[]
                while True:
                    size=int(stream.readline().strip().split(b';')[0],16)
                    if not size:
                        while stream.readline().strip():pass
                        return b''.join(parts)
                    parts.append(stream.read(size));assert stream.read(2)==b'\r\n'
            body=chunks(self.rfile) if self.headers.get('Transfer-Encoding')=='chunked' else self.rfile.read(int(self.headers.get('Content-Length','0')))
            if self.headers.get('Content-Encoding')=='aws-chunked':body=chunks(io.BytesIO(body))
            auth=self.headers.get('Authorization','');signed=auth.split('SignedHeaders=')[-1].split(',')[0].split(';')
            request=AWSRequest(method=self.command,url=f'https://{self.headers["Host"]}{self.path}',headers={k:self.headers[k] for k in signed},data=body)
            signer=S3SigV4Auth(Credentials('synthetic-access','synthetic-secret'),'s3','us-east-1');request.context['timestamp']=self.headers['X-Amz-Date']
            expected=signer.signature(signer.string_to_sign(request,signer.canonical_request(request)),request);valid=auth.endswith('Signature='+expected) and 'Credential=synthetic-access/' in auth;events.append((self.command,valid));data=b''
            if valid:
                if self.command=='PUT':objects[self.path]=body
                elif self.command=='GET':data=objects[self.path]
                elif self.command=='DELETE':objects.pop(self.path,None)
            self.send_response(200 if valid else 403);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        do_PUT=do_GET=do_DELETE=handle_request
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(*tls);server.socket=context.wrap_socket(server.socket,server_side=True);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield {'mode':'s3','endpoint':f'https://127.0.0.1:{server.server_port}','bucket':'synthetic','ca_pem':tls[0].read_text()},objects,events
    finally:server.shutdown();server.server_close();thread.join(2)

def test_s3_verified_tls_signed_put_get_delete(tls,tmp_path,monkeypatch):
    monkeypatch.setenv('CW_PLATFORM_BACKUP_TEST_NETWORK','1')
    with s3_server(tls) as (config,objects,events):
        path=tmp_path/'encrypted.cwb';path.write_bytes(os.urandom(4096));credentials={'access_key_id':'synthetic-access','secret_access_key':'synthetic-secret'}
        with remote.storage(config,credentials) as store:
            store.upload(path,'cw2/test.cwb');assert store.sha256('cw2/test.cwb')==hashlib.sha256(path.read_bytes()).hexdigest();store.delete('cw2/test.cwb')
        assert not objects and events==[('PUT',True),('GET',True),('DELETE',True)]
        with pytest.raises(Exception):
            with remote.storage({**config,'ca_pem':''},credentials) as store:store.upload(path,'cw2/untrusted.cwb')
        assert len(events)==3
        with pytest.raises(Exception):
            with remote.storage(config,{**credentials,'secret_access_key':'wrong-synthetic'}) as store:store.upload(path,'cw2/denied.cwb')
        assert events[-1]==('PUT',False) and not objects

@contextmanager
def sftp_server(tmp_path):
    hostkey=paramiko.RSAKey.generate(2048);clientkey=paramiko.RSAKey.generate(2048);events=[];transports=[];stopping=threading.Event()
    class Server(paramiko.ServerInterface):
        def check_auth_password(self,username,password):
            events.append(('password',username));return paramiko.AUTH_SUCCESSFUL if (username,password)==('synthetic','synthetic') else paramiko.AUTH_FAILED
        def check_auth_publickey(self,username,key):
            events.append(('publickey',username));return paramiko.AUTH_SUCCESSFUL if username=='synthetic' and key==clientkey else paramiko.AUTH_FAILED
        def check_channel_request(self,kind,chanid):return paramiko.OPEN_SUCCEEDED if kind=='session' else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
    class Files(paramiko.SFTPServerInterface):
        def path(self,path):
            p=(tmp_path/path.lstrip('/')).resolve()
            if tmp_path.resolve() not in p.parents:raise PermissionError()
            return p
        def open(self,path,flags,attr):
            fd=os.open(self.path(path),flags,0o600);stream=os.fdopen(fd,'r+b' if flags&os.O_RDWR else 'wb' if flags&os.O_WRONLY else 'rb');h=paramiko.SFTPHandle(flags)
            if flags&os.O_WRONLY or flags&os.O_RDWR:h.writefile=stream
            if not flags&os.O_WRONLY:h.readfile=stream
            return h
        def stat(self,path):return paramiko.SFTPAttributes.from_stat(self.path(path).stat())
        def remove(self,path):self.path(path).unlink();return paramiko.SFTP_OK
    listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen();listener.settimeout(.2)
    def serve():
        while not stopping.is_set():
            try:conn,_=listener.accept()
            except socket.timeout:continue
            except OSError:break
            transport=paramiko.Transport(conn);transports.append(transport);transport.add_server_key(hostkey);transport.set_subsystem_handler('sftp',paramiko.SFTPServer,Files)
            try:transport.start_server(server=Server())
            except (EOFError,OSError,paramiko.SSHException):transport.close()
    thread=threading.Thread(target=serve,daemon=True);thread.start();keytext=io.StringIO();clientkey.write_private_key(keytext);(tmp_path/'backups').mkdir()
    config={'mode':'sftp','host':'127.0.0.1','port':listener.getsockname()[1],'directory':'backups','host_key_sha256':'SHA256:'+base64.b64encode(hashlib.sha256(hostkey.asbytes()).digest()).decode().rstrip('=')}
    try:yield config,keytext.getvalue(),events
    finally:
        stopping.set();listener.close()
        for transport in transports:transport.close()
        thread.join(2)

@pytest.mark.parametrize('authentication',['password','private_key'])
def test_sftp_fingerprint_authentication_put_get_delete(tmp_path,monkeypatch,authentication):
    monkeypatch.setenv('CW_PLATFORM_BACKUP_TEST_NETWORK','1')
    with sftp_server(tmp_path) as (config,privatekey,events):
        path=tmp_path/'encrypted.cwb';path.write_bytes(os.urandom(4096));credentials={'username':'synthetic',authentication:privatekey if authentication=='private_key' else 'synthetic'}
        with remote.storage(config,credentials) as store:
            store.upload(path,'cw2/test.cwb');assert store.sha256('cw2/test.cwb')==hashlib.sha256(path.read_bytes()).hexdigest();store.delete('cw2/test.cwb')
        assert not list((tmp_path/'backups').iterdir()) and len(events)==1
        with pytest.raises(ValueError,match='指纹不匹配'):
            with remote.storage({**config,'host_key_sha256':'SHA256:untrusted'},credentials):pass
        assert len(events)==1
        with pytest.raises(paramiko.AuthenticationException):
            with remote.storage(config,{'username':'synthetic','password':'wrong-synthetic'}):pass

from app import platform_backups as backup
from app.platform_backup_models import PlatformBackupJob
from tests.test_platform_backups import configured,recovery_keys
from tests.test_payments import ledger,keys

@pytest.mark.parametrize('mode',['s3','sftp'])
def test_real_remote_backup_failure_and_retention(configured,tls,monkeypatch,mode):
    db,t,u,e,keys,path=configured;monkeypatch.setenv('CW_PLATFORM_BACKUP_TEST_NETWORK','1')
    server=s3_server(tls) if mode=='s3' else sftp_server(path)
    with server as result:
        if mode=='s3':
            config,objects,events=result;credentials={'access_key_id':'synthetic-access','secret_access_key':'synthetic-secret'}
            def names():return list(objects)
        else:
            config,privatekey,events=result;credentials={'username':'synthetic','password':'synthetic'}
            def names():return list((path/'backups').iterdir())
        values=backup.public(db)['config'];values.pop('verification',None)
        saved=backup.save(backup.BackupSettingsIn(**{**values,'expected_revision':1,'remote':config,'credentials':credentials,'retention':1}),db,u)
        assert backup.test_saved(backup.BackupActionIn(expected_revision=2),db,u)['ok']
        assert not names()
        def run():
            result=backup.run_once(backup.BackupActionIn(expected_revision=2),db,u);backup.tick(db)
            job=db.get(PlatformBackupJob,result['id']);db.refresh(job);return job
        first=run();assert first.state=='completed' and len(names())==1
        original=remote.checksum
        monkeypatch.setattr(remote,'checksum',lambda stream:'bad-hash')
        failed=run();assert failed.state=='partial' and first.local_path and Path(first.local_path).is_file()
        assert len(names())==2
        monkeypatch.setattr(remote,'checksum',original)
        second=run();assert second.state=='completed'
        db.refresh(first);assert first.state=='retained_history'
        assert len(names())==2  # 失败对象仍保留待核查，仅轮换已成功的旧备份。


def test_each_remote_mode_preserves_its_own_credentials(configured):
    db,t,u,e,keys,path=configured
    for revision,mode,secret in [(1,'s3',{'access_key_id':'synthetic-access','secret_access_key':'s3-synthetic'}),(2,'sftp',{'username':'synthetic','password':'sftp-synthetic'}),(3,'webdav',{'username':'synthetic','password':'webdav-synthetic'}),(4,'s3',{})]:
        values=backup.public(db)['config'];values.pop('verification',None)
        backup.save(backup.BackupSettingsIn(**{**values,'expected_revision':revision,'remote':{'mode':mode},'credentials':secret}),db,u)
    row=db.get(backup.PlatformBackupSettings,1)
    assert backup.credentials(row)=={'access_key_id':'synthetic-access','secret_access_key':'s3-synthetic'}
    public=backup.public(db);assert 'credentials' not in public['config'] and 's3-synthetic' not in str(public)
