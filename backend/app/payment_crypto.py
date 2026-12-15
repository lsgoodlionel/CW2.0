"""RSA2、支付宝证书序号/AES-CBC、微信v3验签/AES-GCM。密钥不进入异常正文。"""
import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization, padding as sympadding
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from .config import settings

def vault():
    if len(settings.auth_secret)<24 or settings.auth_secret=='change-me-please-set-AUTH_SECRET':
        raise HTTPException(503,'请先配置至少24字符的独立安全 AUTH_SECRET，再保存支付凭据')
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('cw-payments-v1:'+settings.auth_secret).encode()).digest()))

def seal(data):return vault().encrypt(json.dumps(data,ensure_ascii=False).encode()).decode()
def unseal(value):
    try:return json.loads(vault().decrypt(value.encode())) if value else {}
    except (InvalidToken,ValueError,TypeError):raise HTTPException(409,'支付凭据无法解密，请由平台管理员重新配置；未执行支付操作') from None

def private_key(value):
    try:
        raw=value.strip()
        if not raw.startswith('-----BEGIN'):
            raw='-----BEGIN PRIVATE KEY-----\n'+raw+'\n-----END PRIVATE KEY-----'
        key=serialization.load_pem_private_key(raw.encode(),password=None)
        if not isinstance(key,rsa.RSAPrivateKey) or key.key_size<2048:raise ValueError()
        return key
    except (ValueError,TypeError,UnsupportedAlgorithm):raise ValueError('应用/商户私钥须为未加口令的RSA 2048位或以上PEM，或PKCS8内容') from None

def public_key(value):
    try:
        key=serialization.load_pem_public_key(value.encode())
        if not isinstance(key,rsa.RSAPublicKey) or key.key_size<2048:raise ValueError()
        return key
    except (ValueError,TypeError,UnsupportedAlgorithm):raise ValueError('验签公钥格式或长度不符合要求') from None

def sign(key,value):return base64.b64encode(private_key(key).sign(value.encode(),padding.PKCS1v15(),hashes.SHA256())).decode()
def verify(key,signature,value):
    try:key.verify(base64.b64decode(signature,validate=True),value.encode(),padding.PKCS1v15(),hashes.SHA256());return True
    except (InvalidSignature,ValueError,TypeError):return False

def certificates(raw):
    try:
        found=x509.load_pem_x509_certificates(raw.encode())
        if not found:raise ValueError()
        return found
    except (ValueError,TypeError):raise ValueError('证书须为PEM格式.crt/.pem，不能把私钥作为证书上传') from None

def cert_sn(cert):
    # SDK协议标识使用issuer RFC4514顺序与十进制serial拼接MD5；不是以MD5验证信任。
    return hashlib.md5((cert.issuer.rfc4514_string()+str(cert.serial_number)).encode(),usedforsecurity=False).hexdigest()

def current(cert):
    now=datetime.now(timezone.utc)
    return cert.not_valid_before_utc<=now<=cert.not_valid_after_utc

def chained(cert,roots,seen=()):
    if cert.fingerprint(hashes.SHA256()) in seen or not current(cert):return False
    for root in roots:
        try:
            if not current(root):continue
            cert.verify_directly_issued_by(root)
            if root.subject==root.issuer:return True
            if chained(root,roots,(*seen,cert.fingerprint(hashes.SHA256()))):return True
        except (ValueError,TypeError,InvalidSignature,UnsupportedAlgorithm):pass
    return False

def aes_key(value):
    try:
        value=re.sub(r'^AES(?:密钥)?\s*[:：=]\s*','',value.strip(),flags=re.I).strip('"\'')
        key=base64.b64decode(value,validate=True)
        if len(key)!=16:raise ValueError()
        return key
    except (ValueError,TypeError):raise ValueError('支付宝AES密钥须为Base64编码的16字节密钥') from None

def encrypt_aes(value,key):
    padder=sympadding.PKCS7(128).padder();raw=padder.update(value.encode())+padder.finalize()
    enc=Cipher(algorithms.AES(aes_key(key)),modes.CBC(bytes(16))).encryptor()
    return base64.b64encode(enc.update(raw)+enc.finalize()).decode()

def decrypt_aes(value,key):
    dec=Cipher(algorithms.AES(aes_key(key)),modes.CBC(bytes(16))).decryptor()
    raw=dec.update(base64.b64decode(value,validate=True))+dec.finalize()
    unpad=sympadding.PKCS7(128).unpadder()
    return (unpad.update(raw)+unpad.finalize()).decode()

def json_unique(raw):
    def pairs(items):
        data={}
        for key,value in items:
            if key in data:raise ValueError('重复字段')
            data[key]=value
        return data
    return json.loads(raw,object_pairs_hook=pairs)

def response_value(raw,name):
    """取顶层值的原始字节跨度，保留空白/顺序/密文引号，不重新JSON序列化验签。"""
    decoder=json.JSONDecoder();i=0
    def ws(n):
        while n<len(raw) and raw[n].isspace():n+=1
        return n
    i=ws(i)
    if raw[i:i+1]!='{':raise ValueError('网关响应格式错误')
    i+=1;found=None;keys=set()
    while True:
        i=ws(i)
        if raw[i:i+1]=='}':break
        key,end=decoder.raw_decode(raw,i)
        if not isinstance(key,str) or key in keys:raise ValueError('网关响应字段重复')
        keys.add(key);i=ws(end)
        if raw[i:i+1]!=':':raise ValueError('网关响应格式错误')
        i=ws(i+1);_,end=decoder.raw_decode(raw,i)
        if key==name:found=raw[i:end]
        i=ws(end)
        if raw[i:i+1]=='}':break
        if raw[i:i+1]!=',':raise ValueError('网关响应格式错误')
        i+=1
    if found is None:raise ValueError('缺少网关响应对象')
    return found


def certificate_authority(cert):
    try:
        return cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except x509.ExtensionNotFound:
        return False


def alipay_signers(bundle, roots):
    """只允许有效 RSA 叶证书沿 CA 路径回到单独配置的根。"""
    anchors = [c for c in roots if certificate_authority(c) and c.subject == c.issuer]
    intermediates = [c for c in [*roots, *bundle] if certificate_authority(c) and c.subject != c.issuer]
    signers = []
    for leaf in bundle:
        if certificate_authority(leaf) or not chained(leaf, anchors + intermediates):
            continue
        try:
            key = leaf.public_key()
        except UnsupportedAlgorithm:
            continue
        if isinstance(key, rsa.RSAPublicKey) and key.key_size >= 2048:
            signers.append(leaf)
    return signers
