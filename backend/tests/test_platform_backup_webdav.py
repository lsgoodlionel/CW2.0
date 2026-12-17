"""本机合成HTTPS存储验证WebDAV，拒绝明文/重定向与未知主机；不连接外部存储。"""
import base64
from datetime import datetime,timedelta,timezone
import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import ipaddress
import ssl
import threading
from pathlib import Path
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from app import platform_backup_remote as remote


def test_webdav_put_readback_delete_through_verified_tls(tmp_path,monkeypatch):
    monkeypatch.setenv('CW_PLATFORM_BACKUP_TEST_NETWORK','1')
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'localhost')])
    at=datetime.now(timezone.utc)
    cert=x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(at-timedelta(minutes=1)).not_valid_after(at+timedelta(days=1)).add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]),critical=False).sign(key,hashes.SHA256())
    certfile=tmp_path/'test.crt';keyfile=tmp_path/'test.pem';certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM));keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    objects={};events=[]
    authorization='Basic '+base64.b64encode(b'synthetic:synthetic').decode()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_PUT(self):
            assert self.headers['Authorization']==authorization
            objects[self.path]=self.rfile.read(int(self.headers['Content-Length']));events.append('PUT');self.send_response(201);self.end_headers()
        def do_GET(self):
            events.append('GET');self.send_response(200);self.end_headers();self.wfile.write(objects[self.path])
        def do_DELETE(self):
            events.append('DELETE');del objects[self.path];self.send_response(204);self.end_headers()
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(certfile,keyfile);server.socket=context.wrap_socket(server.socket,server_side=True)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        config={'mode':'webdav','endpoint':f'https://127.0.0.1:{server.server_port}/backup','directory':'cw2','ca_pem':certfile.read_text()}
        path=tmp_path/'cipher.cwb';path.write_bytes(b'synthetic encrypted archive')
        with remote.storage(config,{'username':'synthetic','password':'synthetic'}) as store:
            store.upload(path,'cw2/sample.cwb');assert store.sha256('cw2/sample.cwb')==hashlib.sha256(path.read_bytes()).hexdigest();store.delete('cw2/sample.cwb')
        assert events==['PUT','GET','DELETE'] and not objects
    finally:server.shutdown();server.server_close();thread.join(timeout=2)


def test_forbidden_storage_targets_and_parent_paths():
    with pytest.raises(ValueError,match='HTTPS'):remote.endpoint({'endpoint':'http://example.com'})
    with pytest.raises(ValueError,match='回环'):remote.host_ips('127.0.0.1',443)
    with pytest.raises(ValueError,match='上级'):remote.prefix({'directory':'../outside'})
