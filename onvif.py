"""Minimal ONVIF client: credentials in, RTSP stream URLs out.

Only the calls needed for that are implemented, as hand-written SOAP 1.2:
GetSystemDateAndTime, GetCapabilities / GetServices, GetProfiles, GetStreamUri.
"""
from __future__ import annotations

import base64
import calendar
import hashlib
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import quote, urlsplit, urlunsplit

from discovery.net import find_all, find_text, local, safe_xml

TIMEOUT = 6
LIMIT = 1024 * 1024

NS_SOAP = "http://www.w3.org/2003/05/soap-envelope"
NS_DEVICE = "http://www.onvif.org/ver10/device/wsdl"
NS_MEDIA = "http://www.onvif.org/ver10/media/wsdl"
NS_SCHEMA = "http://www.onvif.org/ver10/schema"
NS_WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
NS_WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
PASSWORD_DIGEST = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
NONCE_BASE64 = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary"


class OnvifError(Exception):
    """A failure worth showing to the user as-is."""


class AuthError(OnvifError):
    pass


class Unreachable(OnvifError):
    pass


@dataclass
class Profile:
    token: str
    name: str
    encoding: str = ""
    width: int = 0
    height: int = 0
    uri: str = ""
    error: str = ""

    @property
    def summary(self) -> str:
        parts = [self.encoding] if self.encoding else []
        if self.width and self.height:
            parts.append(f"{self.width}x{self.height}")
        return " ".join(parts)


def _xml(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def password_digest(nonce: bytes, created: str, password: str) -> str:
    """WS-Security UsernameToken: Base64(SHA1(nonce + created + password))."""
    return base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()


def security_header(user: str, password: str, offset: float = 0.0) -> str:
    """UsernameToken header; offset is device clock minus local clock, in seconds."""
    nonce = os.urandom(16)
    created = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + offset))
    return (
        f'<wsse:Security xmlns:wsse="{NS_WSSE}" xmlns:wsu="{NS_WSU}" s:mustUnderstand="1">'
        "<wsse:UsernameToken>"
        f"<wsse:Username>{_xml(user)}</wsse:Username>"
        f'<wsse:Password Type="{PASSWORD_DIGEST}">{password_digest(nonce, created, password)}</wsse:Password>'
        f'<wsse:Nonce EncodingType="{NONCE_BASE64}">{base64.b64encode(nonce).decode()}</wsse:Nonce>'
        f"<wsu:Created>{created}</wsu:Created>"
        "</wsse:UsernameToken></wsse:Security>"
    )


def envelope(body: str, header: str = "") -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<s:Envelope xmlns:s="{NS_SOAP}" xmlns:tds="{NS_DEVICE}" xmlns:trt="{NS_MEDIA}" xmlns:tt="{NS_SCHEMA}">'
        f"<s:Header>{header}</s:Header><s:Body>{body}</s:Body></s:Envelope>"
    ).encode()


def same_host(url: str, reference: str) -> str:
    """url with its host replaced by reference's host.

    Devices report service and stream URLs with whatever address they believe
    they have. Requests carry credentials, so they only ever go to the host
    the device was discovered at.
    """
    parts, ref = urlsplit(url), urlsplit(reference)
    host = ref.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def with_credentials(uri: str, user: str, password: str) -> str:
    """rtsp://host/path -> rtsp://user:password@host/path, percent-encoded."""
    parts = urlsplit(uri)
    if not user or not parts.hostname:
        return uri
    host = parts.netloc.rsplit("@", 1)[-1]
    auth = quote(user, safe="") + (":" + quote(password, safe="") if password else "")
    return urlunsplit((parts.scheme, f"{auth}@{host}", parts.path, parts.query, parts.fragment))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _post(url: str, data: bytes, digest: tuple[str, str] | None = None) -> tuple[int, bytes]:
    """POST a SOAP message; returns (HTTP status, body). SOAP faults arrive with 4xx/5xx."""
    handlers = [_NoRedirect, urllib.request.ProxyHandler({})]
    if digest:
        manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        manager.add_password(None, url, *digest)
        handlers.append(urllib.request.HTTPDigestAuthHandler(manager))
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/soap+xml; charset=utf-8"})
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            return response.status, response.read(LIMIT)
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read(LIMIT)
    except (TimeoutError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        raise Unreachable(f"Cannot reach the device: {reason}") from None


def _fault(root) -> str:
    fault = next((e for e in root.iter() if local(e.tag) == "Fault"), None)
    if fault is None:
        return ""
    text = find_text(fault, "Text")
    codes = [(e.text or "").strip().split(":")[-1] for e in find_all(fault, "Value")]
    return text or " / ".join(c for c in codes if c) or "SOAP fault"


class OnvifClient:
    def __init__(self, device_url: str, user: str = "", password: str = ""):
        self.device_url = device_url
        self.user, self.password = user, password
        self.offset = 0.0
        self._http_digest = False

    def call(self, url: str, body: str, auth: bool = True):
        """Send one request and return the parsed response envelope."""
        signed = auth and bool(self.user)
        header = security_header(self.user, self.password, self.offset) if signed else ""
        digest = (self.user, self.password) if signed and self._http_digest else None
        status, data = _post(url, envelope(body, header), digest)
        if status == 401 and signed and not self._http_digest:
            # Some devices only accept HTTP Digest authentication.
            self._http_digest = True
            status, data = _post(url, envelope(body, header), (self.user, self.password))
        root = safe_xml(data) if data else None
        fault = _fault(root) if root is not None else ""
        if status == 401 or "notauthorized" in fault.lower().replace(" ", "") or "unauthorized" in fault.lower():
            raise AuthError("Authentication failed: check the user name and password"
                            if self.user else "The device requires a user name and password")
        if fault:
            raise OnvifError(fault)
        if root is None or status >= 400:
            raise OnvifError(f"Unexpected response from the device (HTTP {status})")
        return root

    def sync_clock(self):
        """Measure the device clock; authentication digests are time-stamped."""
        try:
            root = self.call(self.device_url, "<tds:GetSystemDateAndTime/>", auth=False)
        except OnvifError:
            return
        utc = next((e for e in root.iter() if local(e.tag) == "UTCDateTime"), None)
        if utc is None:
            return
        try:
            fields = [int(find_text(utc, name)) for name in ("Year", "Month", "Day", "Hour", "Minute", "Second")]
            self.offset = calendar.timegm(tuple(fields) + (0, 0, 0)) - time.time()
        except (ValueError, OverflowError):
            pass

    def media_url(self) -> str:
        try:
            root = self.call(self.device_url,
                             "<tds:GetCapabilities><tds:Category>All</tds:Category></tds:GetCapabilities>")
            media = next((e for e in root.iter() if local(e.tag) == "Media"), None)
            url = find_text(media, "XAddr") if media is not None else ""
        except (AuthError, Unreachable):
            raise
        except OnvifError:
            url = ""   # GetCapabilities is optional in newer profiles; try GetServices
        if not url:
            root = self.call(self.device_url,
                             "<tds:GetServices><tds:IncludeCapability>false</tds:IncludeCapability></tds:GetServices>")
            for service in find_all(root, "Service"):
                if find_text(service, "Namespace") == NS_MEDIA:
                    url = find_text(service, "XAddr")
        if not url:
            raise OnvifError("The device does not offer a media service")
        return same_host(url, self.device_url)

    def profiles(self, media_url: str) -> list[Profile]:
        root = self.call(media_url, "<trt:GetProfiles/>")
        out = []
        for element in find_all(root, "Profiles"):
            token = element.get("token", "")
            if not token:
                continue
            profile = Profile(token=token, name=find_text(element, "Name") or token)
            encoder = next((e for e in element if local(e.tag) == "VideoEncoderConfiguration"), None)
            if encoder is not None:
                profile.encoding = find_text(encoder, "Encoding")
                try:
                    profile.width = int(find_text(encoder, "Width"))
                    profile.height = int(find_text(encoder, "Height"))
                except ValueError:
                    pass
            out.append(profile)
        return out

    def stream_uri(self, media_url: str, token: str) -> str:
        root = self.call(media_url, (
            "<trt:GetStreamUri><trt:StreamSetup>"
            "<tt:Stream>RTP-Unicast</tt:Stream><tt:Transport><tt:Protocol>RTSP</tt:Protocol></tt:Transport>"
            f"</trt:StreamSetup><trt:ProfileToken>{_xml(token)}</trt:ProfileToken></trt:GetStreamUri>"))
        uri = find_text(root, "Uri")
        if not uri:
            raise OnvifError("The device returned no stream URI")
        return same_host(uri, self.device_url)


def get_streams(device_url: str, user: str, password: str) -> list[Profile]:
    """Every media profile of the device with its RTSP URL. Raises OnvifError."""
    client = OnvifClient(device_url, user, password)
    client.sync_clock()
    media_url = client.media_url()
    profiles = client.profiles(media_url)
    if not profiles:
        raise OnvifError("The device has no media profiles")
    for profile in profiles:
        try:
            profile.uri = client.stream_uri(media_url, profile.token)
        except OnvifError as error:
            profile.error = str(error)
    return profiles
