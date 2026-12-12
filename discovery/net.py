"""Small network helpers shared by the discovery modules."""
from __future__ import annotations

import ipaddress
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import ifaddr

HTTP_TIMEOUT = 4
HTTP_LIMIT = 512 * 1024


def local_ipv4() -> list[str]:
    """IPv4 addresses of this host that a multicast probe can be sent from."""
    out = []
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if not isinstance(ip.ip, str):
                continue
            addr = ipaddress.ip_address(ip.ip)
            if addr.is_loopback or addr.is_link_local:
                continue
            out.append(ip.ip)
    return out


def url_host_is(url: str, ip: str) -> bool:
    """True for an http(s) URL whose host is literally the given address.

    Discovery responses carry URLs to fetch. Only following the ones that
    point back at the responder keeps a device from steering requests to
    another host.
    """
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and parts.hostname == ip
    except ValueError:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


def http_fetch(url: str, data: bytes | None = None, headers: dict | None = None) -> bytes | None:
    """GET (or POST when data is given) with a timeout and a size cap; None on any failure."""
    try:
        request = urllib.request.Request(url, data=data, headers=headers or {})
        with _opener.open(request, timeout=HTTP_TIMEOUT) as response:
            return response.read(HTTP_LIMIT)
    except (OSError, ValueError, urllib.error.URLError):
        return None


def safe_xml(data: bytes):
    """Parse XML received from the network, or None. DTDs are refused: they carry entity bombs."""
    import xml.etree.ElementTree as ET
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        return None
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        return None


def local(tag: str) -> str:
    """Element tag without its namespace."""
    return tag.rsplit("}", 1)[-1]


def find_all(root, name: str):
    return [e for e in root.iter() if local(e.tag) == name]


def find_text(root, name: str) -> str:
    for e in root.iter():
        if local(e.tag) == name:
            return (e.text or "").strip()
    return ""
