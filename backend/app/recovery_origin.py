"""部署负责人配置的 HTTPS 独立恢复站地址。"""
import ipaddress
import re
from urllib.parse import urlsplit


def proxy_origin(value: str) -> str:
    error = '恢复代理地址必须为独立域名的 HTTPS 根地址'
    if re.search(r'[^!-~]|\\', value) or len(value) > 300:
        raise ValueError(error)
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        raise ValueError(error) from None
    if (url.scheme != 'https' or not host or url.username is not None or url.password is not None
        or url.path not in ('', '/') or '?' in value or '#' in value or port == 0
        or not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z][a-z0-9-]+', host)
        or host.endswith('.localhost') or any(p.startswith('-') or p.endswith('-') or len(p)>63 for p in host.split('.'))):
        raise ValueError(error)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(error)
    # Browsers omit the default HTTPS port and normalize host case.
    expected = host + (f':{port}' if port is not None else '')
    if url.netloc.lower() != expected:
        raise ValueError(error)
    return 'https://' + host + (f':{port}' if port not in (None, 443) else '')
