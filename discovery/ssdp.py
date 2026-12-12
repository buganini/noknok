"""SSDP / UPnP: routers, media renderers, TVs, DIAL."""
from __future__ import annotations

from urllib.parse import urljoin

from store import Service
from . import apps
from .net import find_all, find_text, http_fetch, local, safe_xml, url_host_is
from .prober import Prober

M_SEARCH = (
    "M-SEARCH * HTTP/1.1\r\n"
    "HOST: 239.255.255.250:1900\r\n"
    'MAN: "ssdp:discover"\r\n'
    "MX: 2\r\n"
    "ST: ssdp:all\r\n"
    "\r\n"
).encode()

DESCRIPTION_FIELDS = (
    ("friendlyName", "Friendly name"),
    ("manufacturer", "Manufacturer"),
    ("modelName", "Model"),
    ("modelNumber", "Model number"),
    ("modelDescription", "Description"),
    ("serialNumber", "Serial number"),
    ("UDN", "UDN"),
)


def parse_response(data: bytes) -> dict[str, str] | None:
    """Headers of an M-SEARCH response (lower-cased names), or None."""
    text = data.decode("utf-8", "replace")
    head, _, _ = text.partition("\r\n\r\n")
    lines = head.split("\r\n")
    if not lines or not lines[0].upper().startswith("HTTP/"):
        return None
    status = lines[0].split()
    if len(status) < 2 or status[1] != "200":
        return None
    headers = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    return headers


def usn_uuid(usn: str) -> str:
    """'uuid:1234::urn:...' -> 'uuid:1234'."""
    head = usn.split("::", 1)[0].strip()
    return head.lower() if head.lower().startswith("uuid:") else ""


def parse_description(data: bytes) -> dict:
    """Root device fields, device types and service types of a UPnP description."""
    root = safe_xml(data)
    if root is None:
        return {}
    device = next((e for e in root.iter() if local(e.tag) == "device"), None)
    if device is None:
        return {}
    out: dict = {"fields": []}
    for tag, label in DESCRIPTION_FIELDS:
        value = next(((c.text or "").strip() for c in device if local(c.tag) == tag), "")
        if value:
            out["fields"].append((label, value))
            out[tag] = value
    out["presentationURL"] = next(
        ((c.text or "").strip() for c in device if local(c.tag) == "presentationURL"), "")
    out["deviceTypes"] = [t for t in ((e.text or "").strip() for e in find_all(root, "deviceType")) if t]
    out["serviceTypes"] = [t for t in ((e.text or "").strip() for e in find_all(root, "serviceType")) if t]
    return out


def short_urn(urn: str) -> str:
    """'urn:schemas-upnp-org:device:MediaRenderer:1' -> 'MediaRenderer:1'."""
    parts = urn.split(":")
    return ":".join(parts[-2:]) if urn.startswith("urn:") and len(parts) >= 4 else urn


class Ssdp(Prober):
    name = "SSDP"
    group = "239.255.255.250"
    port = 1900

    def __init__(self, store):
        super().__init__(store)
        # One entry per responder and description URL.
        self._entries: dict[tuple[str, str], dict] = {}

    def clear(self):
        self._entries = {}

    def probes(self):
        return [M_SEARCH]

    def handle(self, data, ip, port, sock):
        headers = parse_response(data)
        if headers is None:
            return
        location = headers.get("location", "")
        uuid = usn_uuid(headers.get("usn", ""))
        key = (ip, location or uuid)
        if not key[1]:
            return
        entry = self._entries.get(key)
        new = entry is None
        if new:
            entry = self._entries[key] = dict(ip=ip, location=location, uuids=set(), targets=set(),
                                              server="", description={})
        before = (len(entry["uuids"]), len(entry["targets"]), entry["server"])
        if uuid:
            entry["uuids"].add(uuid)
        if headers.get("st"):
            entry["targets"].add(headers["st"])
        entry["server"] = headers.get("server", entry["server"])
        if new or before != (len(entry["uuids"]), len(entry["targets"]), entry["server"]):
            self._report(entry)
        if new and url_host_is(location, ip):
            self.submit(self._fetch_description, entry)

    def _fetch_description(self, entry: dict):
        body = http_fetch(entry["location"])
        description = parse_description(body) if body else {}
        if description:
            entry["description"] = description
            self._report(entry)

    def _report(self, entry: dict):
        ip, location, description = entry["ip"], entry["location"], entry["description"]
        details = list(description.get("fields", []))
        if entry["server"]:
            details.append(("Server", entry["server"]))
        if location:
            details.append(("Location", location))
        types = description.get("deviceTypes", [])
        details += [("Device type", t) for t in types]
        details += [("Service type", t) for t in description.get("serviceTypes", [])]
        described = set(types) | set(description.get("serviceTypes", []))
        details += [("Search target", t) for t in sorted(entry["targets"])
                    if t not in described and not t.startswith("uuid:") and t != "upnp:rootdevice"]

        url = description.get("presentationURL", "")
        if url and location:
            url = urljoin(location, url)
        name = description.get("friendlyName", "")
        self.report(
            addresses=[ip],
            uuids=entry["uuids"],
            names={name: 25} if name else None,
            service=Service(
                source=self.name, id=f"{ip} {location or sorted(entry['uuids'])[0]}",
                name=name,
                type=short_urn(types[0]) if types else "UPnP",
                url=url if url_host_is(url, ip) else "",
                details=details,
                apps=apps.upnp([*types, *description.get("serviceTypes", []), *entry["targets"]]),
            ),
        )
