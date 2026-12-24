"""Verify the private key against the archived RSA recipient."""
import base64
import codecs
import hashlib

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def restore_recipient(private_raw, head):
    """Match the provided private key to the historical archive recipient."""
    encoding = 'utf-16' if private_raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else 'utf-8-sig'
    content = private_raw.decode(encoding).strip().encode()
    if content.startswith(b'-----BEGIN '):
        key = serialization.load_pem_private_key(content, password=None)
    else:
        key = serialization.load_der_private_key(base64.b64decode(b''.join(content.split()), validate=True), password=None)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise ValueError('请选择 RSA 2048 位或以上的恢复私钥')
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if head.get('key_fingerprint') != hashlib.sha256(public).hexdigest():
        raise ValueError('恢复私钥与此备份的公钥指纹不匹配')
    return key
