"""WS-Discovery (OASIS 2005/04): ONVIF cameras, Windows hosts, WSD printers."""
from __future__ import annotations

import uuid
from urllib.parse import unquote

from store import Service
from . import apps
from .net import find_all, find_text, http_fetch, local, safe_xml, url_host_is
from .prober import Prober

NS_SOAP = "http://www.w3.org/2003/05/soap-envelope"
NS_WSA = "http://schemas.xmlsoap.org/ws/2004/08/addressing"
NS_WSD = "http://schemas.xmlsoap.org/ws/2005/04/discovery"
NS_ONVIF = "http://www.onvif.org/ver10/network/wsdl"
TO_DISCOVERY = "urn:schemas-xmlsoap-org:ws:2005:04:discovery"
ACTION_GET = "http://schemas.xmlsoap.org/ws/2004/09/transfer/Get"
ONVIF_SCOPE = "onvif://www.onvif.org/"


def _envelope(action: str, to: str, body: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<soap:Envelope xmlns:soap="{NS_SOAP}" xmlns:wsa="{NS_WSA}" xmlns:wsd="{NS_WSD}" xmlns:dn="{NS_ONVIF}">'
        "<soap:Header>"
        f"<wsa:To>{to}</wsa:To>"
        f"<wsa:Action>{action}</wsa:Action>"
        f"<wsa:MessageID>urn:uuid:{uuid.uuid4()}</wsa:MessageID>"
        "<wsa:ReplyTo><wsa:Address>http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</wsa:Address></wsa:ReplyTo>"
        "</soap:Header>"
        f"<soap:Body>{body}</soap:Body>"
        "</soap:Envelope>"
    ).encode()


def probe(types: str = "") -> bytes:
    body = f"<wsd:Probe><wsd:Types>{types}</wsd:Types></wsd:Probe>" if types else "<wsd:Probe/>"
    return _envelope(f"{NS_WSD}/Probe", TO_DISCOVERY, body)


def resolve(endpoint: str) -> bytes:
    body = (f"<wsd:Resolve><wsa:EndpointReference><wsa:Address>{_xml(endpoint)}</wsa:Address>"
            "</wsa:EndpointReference></wsd:Resolve>")
    return _envelope(f"{NS_WSD}/Resolve", TO_DISCOVERY, body)


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def parse_matches(data: bytes) -> list[dict]:
    """ProbeMatch / ResolveMatch entries of a response: endpoint, types, scopes, xaddrs, version."""
    root = safe_xml(data)
    if root is None:
        return []
    out = []
    for match in find_all(root, "ProbeMatch") + find_all(root, "ResolveMatch"):
        endpoint = ""
        for ref in match:
            if local(ref.tag) == "EndpointReference":
                endpoint = find_text(ref, "Address")
        if not endpoint:
            continue
        # Types are QNames; the prefix is only meaningful inside the message.
        types = [t.split(":")[-1] for t in find_text(match, "Types").split()]
        out.append(dict(
            endpoint=endpoint,
            types=types,
            scopes=find_text(match, "Scopes").split(),
            xaddrs=find_text(match, "XAddrs").split(),
            version=find_text(match, "MetadataVersion"),
        ))
    return out


def onvif_info(scopes: list[str]) -> dict[str, str]:
    """name / hardware / location / ... from onvif://www.onvif.org/<key>/<value> scopes."""
    info: dict[str, str] = {}
    for scope in scopes:
        if not scope.startswith(ONVIF_SCOPE):
            continue
        key, _, value = scope[len(ONVIF_SCOPE):].partition("/")
        if key and value and key not in ("type", "Profile"):
            info.setdefault(key, unquote(value))
    return info


def is_onvif(match: dict) -> bool:
    return "NetworkVideoTransmitter" in match["types"] or any(s.startswith(ONVIF_SCOPE) for s in match["scopes"])


def parse_metadata(data: bytes) -> dict[str, str]:
    """ThisDevice / ThisModel fields of a WS-Transfer Get response (DPWS)."""
    root = safe_xml(data)
    if root is None:
        return {}
    out = {}
    for name in ("FriendlyName", "Manufacturer", "ModelName", "ModelNumber", "SerialNumber",
                 "FirmwareVersion", "PresentationUrl", "Computer"):
        value = find_text(root, name)
        if value:
            out[name] = value
    return out


class WsDiscovery(Prober):
    name = "WS-Discovery"
    group = "239.255.255.250"
    port = 3702

    def __init__(self, store):
        super().__init__(store)
        self._seen: dict[str, dict] = {}       # endpoint -> match
        self._metadata: dict[str, dict] = {}   # endpoint -> DPWS metadata
        self._resolving: set[str] = set()

    def reset(self):
        self._resolving.clear()

    def clear(self):
        self._seen, self._metadata = {}, {}

    def probes(self):
        # Some ONVIF devices only answer a probe that names their type.
        return [probe(), probe("dn:NetworkVideoTransmitter")]

    def handle(self, data, ip, port, sock):
        for match in parse_matches(data):
            endpoint = match["endpoint"]
            if not match["xaddrs"] and endpoint not in self._resolving:
                self._resolving.add(endpoint)
                sock.sendto(resolve(endpoint), (self.group, self.port))
            known = self._seen.get(endpoint)
            if known and not match["xaddrs"]:
                match["xaddrs"] = known["xaddrs"]
            match["ip"] = ip
            self._seen[endpoint] = match
            self._report(match)
            xaddr = next((x for x in match["xaddrs"] if url_host_is(x, ip)), "")
            if xaddr and not is_onvif(match) and endpoint not in self._metadata:
                self._metadata[endpoint] = {}
                self.submit(self._fetch_metadata, endpoint, xaddr)

    def _fetch_metadata(self, endpoint: str, xaddr: str):
        body = http_fetch(xaddr, _envelope(ACTION_GET, _xml(endpoint), ""),
                          {"Content-Type": "application/soap+xml; charset=utf-8"})
        metadata = parse_metadata(body) if body else {}
        if metadata:
            self._metadata[endpoint] = metadata
            match = self._seen.get(endpoint)
            if match:
                self._report(match)

    def _report(self, match: dict):
        endpoint, ip = match["endpoint"], match["ip"]
        metadata = self._metadata.get(endpoint, {})
        onvif = onvif_info(match["scopes"]) if is_onvif(match) else {}
        xaddr = next((x for x in match["xaddrs"] if url_host_is(x, ip)), "")

        details = [("Endpoint", endpoint)]
        if match["types"]:
            details.append(("Types", " ".join(match["types"])))
        if is_onvif(match):
            details.append(("ONVIF", "yes"))
        details += [(f"ONVIF {k}", v) for k, v in onvif.items()]
        details += [(k, v) for k, v in metadata.items() if k != "PresentationUrl"]
        details += [("XAddr", x) for x in match["xaddrs"]]
        details += [("Scope", s) for s in match["scopes"]]
        if match["version"]:
            details.append(("Metadata version", match["version"]))

        names = {}
        if metadata.get("FriendlyName"):
            names[metadata["FriendlyName"]] = 20
        if metadata.get("Computer"):
            # Windows: "NAME/Workgroup:WG" or "NAME\\Domain:D"
            names[metadata["Computer"].replace("\\", "/").split("/")[0]] = 25
        if onvif.get("name"):
            names[onvif["name"]] = 30

        url = metadata.get("PresentationUrl", "")
        self.report(
            addresses=[ip],
            uuids=[endpoint],
            names=names,
            service=Service(
                source=self.name, id=endpoint,
                name=metadata.get("FriendlyName") or onvif.get("name", ""),
                type="ONVIF" if is_onvif(match) else " ".join(match["types"]) or "WS-Discovery",
                url=url if url_host_is(url, ip) else "",
                details=details,
                # The device service the ONVIF client talks to.
                extra={"onvif": xaddr} if xaddr and is_onvif(match) else {},
                apps=apps.wsd(match["types"], is_onvif(match)),
            ),
        )
