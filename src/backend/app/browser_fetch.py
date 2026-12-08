"""Fetch public HTTP data without touching the desktop browser."""
import http.client
import ipaddress
import json
import socket
import ssl
import time
from contextlib import closing
from urllib.parse import quote, urldefrag, urljoin, urlsplit

MAX_BYTES = 64 * 1024
MAX_CHARS = 12000
MAX_REDIRECTS = 5
REDIRECTS = {301, 302, 303, 307, 308}


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('后台请求超时。')
    return remaining


def _public_addresses(host, port):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0].split('%', 1)[0])
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            elif ip not in ipaddress.IPv6Network('2000::/3') or ip.sixtofour or ip.teredo:
                raise ValueError('后台读取只支持公开网络地址。')
        if not ip.is_global or ip.is_multicast:
            raise ValueError('后台读取只支持公开网络地址。')
    return addresses


def _connect(host, port, secure, deadline):
    for family, kind, protocol, _, address in _public_addresses(host, port):
        stream = socket.socket(family, kind, protocol)
        try:
            stream.settimeout(min(4, _remaining(deadline)))
            stream.connect(address)
            if secure:
                stream.settimeout(_remaining(deadline))
                stream = ssl.create_default_context().wrap_socket(stream, server_hostname=host)
            return stream
        except OSError as error:
            stream.close()
            if isinstance(error, ssl.SSLCertVerificationError):
                raise
    raise OSError('无法连接到目标网站。')


def _result(response, stream, url, deadline):
    mime = response.headers.get_content_type() if response.getheader('Content-Type') else None
    result = {'url': url, 'status': response.status, 'content_type': mime, 'text': None, 'truncated': False}
    if mime and not (mime.startswith('text/') or mime.endswith(('+json', '+xml'))
                     or mime in ('application/json', 'application/xml')):
        return result
    if (response.getheader('Content-Encoding') or 'identity').strip().lower() != 'identity':
        raise ValueError('网站返回了后台工具不支持的内容编码。')
    body = bytearray()
    while len(body) <= MAX_BYTES:
        stream.settimeout(_remaining(deadline))
        chunk = response.read1(min(8192, MAX_BYTES + 1 - len(body)))
        if not chunk:
            break
        body.extend(chunk)
    try:
        text = body[:MAX_BYTES].decode(response.headers.get_content_charset() or 'utf-8-sig', errors='replace')
    except (LookupError, UnicodeError, ValueError):
        text = body[:MAX_BYTES].decode('utf-8-sig', errors='replace')
    if not mime or mime == 'text/plain':
        if any(ord(char) < 32 and char not in '\t\r\n\f' for char in text[:512]):
            return result
        if len(body) <= MAX_BYTES and text.lstrip().startswith(('{', '[')):
            try:
                json.loads(text)
                result['content_type'] = 'application/json'
            except (ValueError, RecursionError):
                pass
    result['text'] = text[:MAX_CHARS]
    result['truncated'] = len(body) > MAX_BYTES or len(text) > MAX_CHARS
    return result


def fetch_public(url, validate_url):
    deadline = time.monotonic() + 12
    for hop in range(MAX_REDIRECTS + 1):
        validate_url(url)
        url = urldefrag(url).url
        target = urlsplit(url)
        secure = target.scheme == 'https'
        port = target.port or (443 if secure else 80)
        path = quote(target.path or '/', safe="/%:@!$&'()*+,;=-._~")
        if target.query:
            path += '?' + quote(target.query, safe="/%?=:@!$&'()*+,;~-._")
        try:
            host = target.hostname.encode('idna').decode('ascii')
            with closing(http.client.HTTPConnection(host, port)) as connection:
                connection.auto_open = False
                with closing(_connect(host, port, secure, deadline)) as stream:
                    connection.sock = stream
                    stream.settimeout(_remaining(deadline))
                    connection.request('GET', path, headers={'User-Agent': 'TriAgentWorkbench/1.0', 'Connection': 'close'})
                    with connection.getresponse() as response:
                        location = response.getheader('Location')
                        if response.status not in REDIRECTS or not location:
                            return _result(response, stream, url, deadline)
                        if hop == MAX_REDIRECTS:
                            raise ValueError('后台请求重定向次数过多。')
                        url = urljoin(url, location)
        except (OSError, http.client.HTTPException, UnicodeError) as error:
            raise ValueError('后台请求失败或超时，请检查网站是否可达。') from error
