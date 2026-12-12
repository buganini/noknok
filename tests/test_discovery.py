"""Discovery modules: parsers, and end-to-end runs against fake devices on this host."""
import http.server
import os
import socket
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from discovery import coap, ssdp, wsd
from discovery.arp import parse_arp
from discovery.net import local_ipv4, safe_xml, url_host_is
from store import Service, Store

LOCAL = local_ipv4()


class FakeDevice(threading.Thread):
    """Joins a multicast group and answers each datagram through reply()."""

    def __init__(self, group, port, reply):
        super().__init__(daemon=True)
        self.reply = reply
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        self.sock.bind(("", port))
        for ip in LOCAL:
            self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                 socket.inet_aton(group) + socket.inet_aton(ip))
        self.sock.settimeout(0.2)
        self.running = True
        self.start()

    def run(self):
        while self.running:
            try:
                data, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return
            for answer in self.reply(data) or []:
                self.sock.sendto(answer, addr)

    def close(self):
        self.running = False
        self.join(timeout=1)
        self.sock.close()


class HttpServer:
    """Serves fixed bodies by path on the first local address."""

    def __init__(self, routes):
        class Handler(http.server.BaseHTTPRequestHandler):
            def respond(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                body = routes.get(self.path)
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Length", str(len(body or b"")))
                self.end_headers()
                self.wfile.write(body or b"")
            do_GET = do_POST = respond

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer((LOCAL[0], 0), Handler)
        self.url = f"http://{LOCAL[0]}:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def wait_for(predicate, timeout=6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def services(store, source):
    return [s for d in store.snapshot() for s in d.services.values() if s.source == source]


PROBE_MATCH = """<?xml version="1.0"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing"
  xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
<s:Body><d:ProbeMatches><d:ProbeMatch>
<a:EndpointReference><a:Address>urn:uuid:%(uuid)s</a:Address></a:EndpointReference>
<d:Types>%(types)s</d:Types><d:Scopes>%(scopes)s</d:Scopes><d:XAddrs>%(xaddrs)s</d:XAddrs>
<d:MetadataVersion>7</d:MetadataVersion>
</d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>"""

METADATA = b"""<?xml version="1.0"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:p="http://schemas.xmlsoap.org/ws/2006/02/devprof">
<s:Body><p:ThisDevice><p:FriendlyName>Office Printer</p:FriendlyName><p:SerialNumber>SN1</p:SerialNumber></p:ThisDevice>
<p:ThisModel><p:Manufacturer>Acme</p:Manufacturer><p:ModelName>LaserThing</p:ModelName></p:ThisModel></s:Body></s:Envelope>"""

DESCRIPTION = b"""<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0"><device>
<deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
<friendlyName>Living Room TV</friendlyName><manufacturer>Acme</manufacturer><modelName>TV 9000</modelName>
<UDN>uuid:11111111-2222-3333-4444-555555555555</UDN><presentationURL>/ui</presentationURL>
<serviceList><service><serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType></service></serviceList>
</device></root>"""


class ParserTests(unittest.TestCase):
    def test_wsd_probe_is_well_formed(self):
        for message in (wsd.probe(), wsd.probe("dn:NetworkVideoTransmitter"), wsd.resolve("urn:uuid:a&b")):
            self.assertIsNotNone(safe_xml(message))

    def test_wsd_match(self):
        data = (PROBE_MATCH % dict(
            uuid="abc", types="dn:NetworkVideoTransmitter tds:Device",
            scopes="onvif://www.onvif.org/name/Front%20Door onvif://www.onvif.org/hardware/X1 onvif://www.onvif.org/type/video_encoder",
            xaddrs="http://192.168.1.20/onvif/device_service")).encode()
        match, = wsd.parse_matches(data)
        self.assertEqual(match["endpoint"], "urn:uuid:abc")
        self.assertEqual(match["types"], ["NetworkVideoTransmitter", "Device"])
        self.assertEqual(match["xaddrs"], ["http://192.168.1.20/onvif/device_service"])
        self.assertEqual(match["version"], "7")
        self.assertTrue(wsd.is_onvif(match))
        self.assertEqual(wsd.onvif_info(match["scopes"]), {"name": "Front Door", "hardware": "X1"})

    def test_wsd_rejects_dtd_and_garbage(self):
        self.assertEqual(wsd.parse_matches(b'<!DOCTYPE x [<!ENTITY a "b">]><x/>'), [])
        self.assertEqual(wsd.parse_matches(b"not xml"), [])

    def test_wsd_metadata(self):
        self.assertEqual(wsd.parse_metadata(METADATA), {
            "FriendlyName": "Office Printer", "Manufacturer": "Acme", "ModelName": "LaserThing", "SerialNumber": "SN1"})

    def test_ssdp_response(self):
        headers = ssdp.parse_response(
            b"HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=1800\r\nLocation: http://192.168.1.1:5000/desc.xml\r\n"
            b"ST: upnp:rootdevice\r\nUSN: uuid:ABC::upnp:rootdevice\r\nSERVER: Linux UPnP/1.0\r\n\r\n")
        self.assertEqual(headers["location"], "http://192.168.1.1:5000/desc.xml")
        self.assertEqual(ssdp.usn_uuid(headers["usn"]), "uuid:abc")
        self.assertIsNone(ssdp.parse_response(b"NOTIFY * HTTP/1.1\r\n\r\n"))
        self.assertIsNone(ssdp.parse_response(b"HTTP/1.1 404 Not Found\r\n\r\n"))

    def test_ssdp_description(self):
        description = ssdp.parse_description(DESCRIPTION)
        self.assertEqual(description["friendlyName"], "Living Room TV")
        self.assertEqual(description["presentationURL"], "/ui")
        self.assertEqual(description["deviceTypes"], ["urn:schemas-upnp-org:device:MediaRenderer:1"])
        self.assertEqual(description["serviceTypes"], ["urn:schemas-upnp-org:service:AVTransport:1"])
        self.assertEqual(ssdp.short_urn(description["deviceTypes"][0]), "MediaRenderer:1")
        self.assertEqual(ssdp.parse_description(b"<root/>"), {})

    def test_coap_request_round_trips(self):
        message = coap.parse_message(coap.build_get(0x1234, b"\x01\x02", block=3, szx=6))
        self.assertEqual((message["type"], message["code"], message["id"], message["token"]),
                         (coap.TYPE_NON, coap.GET, 0x1234, b"\x01\x02"))
        self.assertEqual(message["options"][coap.OPT_URI_PATH], [b".well-known", b"core"])
        self.assertEqual(coap.block2(message), (3, False, 6))

    def test_coap_long_option_and_malformed(self):
        data = bytes([0x50, coap.CONTENT, 0, 1]) + coap._option(300, b"x" * 20) + b"\xffpayload"
        message = coap.parse_message(data)
        self.assertEqual(message["options"], {300: [b"x" * 20]})
        self.assertEqual(message["payload"], b"payload")
        self.assertIsNone(coap.parse_message(b"\x50"))
        self.assertIsNone(coap.parse_message(bytes([0x50, 0x45, 0, 1, 0xB5, 0x61])))

    def test_coap_links(self):
        links = coap.parse_links('</sensors/temp>;rt="temperature-c";if="sensor";obs,</a,b>;title="x;y,z";ct=40')
        self.assertEqual(links, [
            ("/sensors/temp", {"rt": "temperature-c", "if": "sensor", "obs": ""}),
            ("/a,b", {"title": "x;y,z", "ct": "40"}),
        ])

    def test_app_protocols(self):
        from discovery import apps
        self.assertEqual(apps.dnssd("_airplay._tcp"), ["AirPlay"])
        self.assertEqual(apps.dnssd("_IPP._tcp"), ["IPP"])
        self.assertEqual(apps.dnssd("_something-private._udp"), [])
        self.assertEqual(apps.wsd(["Device", "ScanDeviceType", "PrintDeviceType"], False), ["WSD Scan", "WSD Print"])
        self.assertEqual(apps.wsd(["NetworkVideoTransmitter"], True), ["ONVIF"])
        self.assertEqual(apps.upnp(["urn:schemas-upnp-org:device:MediaRenderer:1",
                                    "urn:schemas-upnp-org:service:AVTransport:1",
                                    "urn:dial-multiscreen-org:service:dial:1", "upnp:rootdevice", "uuid:1"]),
                         ["DLNA renderer", "DIAL"])

    def test_arp(self):
        text = ("? (192.168.1.1) at a:b:c:1:2:3 on en0 ifscope [ethernet]\n"
                "? (192.168.1.9) at (incomplete) on en0 ifscope [ethernet]\n"
                "? (192.168.1.255) at ff:ff:ff:ff:ff:ff on en0\n"
                "? (224.0.0.251) at 1:0:5e:0:0:fb on en0\n"
                "  192.168.1.7          aa-bb-cc-dd-ee-ff     dynamic\n")
        self.assertEqual(parse_arp(text), {"192.168.1.1": "0a:0b:0c:01:02:03", "192.168.1.7": "aa:bb:cc:dd:ee:ff"})

    def test_url_host_is(self):
        self.assertTrue(url_host_is("http://10.0.0.5:80/x", "10.0.0.5"))
        self.assertFalse(url_host_is("http://10.0.0.6/x", "10.0.0.5"))
        self.assertFalse(url_host_is("file:///etc/passwd", "10.0.0.5"))
        self.assertFalse(url_host_is("", "10.0.0.5"))


class StoreTests(unittest.TestCase):
    def test_remove_source_and_macs(self):
        store = Store()
        store.report(addresses=["10.0.0.1"], service=Service("A", "1"))
        store.report(addresses=["10.0.0.1"], names={"from-b": 10}, service=Service("B", "1"))
        store.report(addresses=["10.0.0.1"], names={"from-a": 50}, service=Service("A", "1"))
        self.assertEqual(store.snapshot()[0].name, "from-b")
        store.report(addresses=["10.0.0.2"], service=Service("B", "2"))
        store.set_macs({"10.0.0.1": "aa:bb:cc:dd:ee:ff", "10.0.0.9": "11:22:33:44:55:66"})
        store.remove_source("B")
        device, = store.snapshot()
        self.assertEqual((device.ip, device.mac, device.sources, device.name),
                         ("10.0.0.1", "aa:bb:cc:dd:ee:ff", ["A"], "from-a"))
        store.remove_source("A")
        self.assertEqual(store.snapshot(), [])

    def test_protocols_column(self):
        store = Store()
        store.report(addresses=["10.0.0.1"], service=Service("DNS-SD", "1", apps=["IPP"]))
        store.report(addresses=["10.0.0.1"], service=Service("DNS-SD", "2", apps=["AirPlay", "IPP"]))
        store.report(addresses=["10.0.0.1"], service=Service("WS-Discovery", "1", apps=["ONVIF"]))
        store.report(addresses=["10.0.0.2"], service=Service("CoAP", "1"))
        first, second = store.snapshot()
        self.assertEqual(first.protocols, "DNS-SD, WS-Discovery (AirPlay, IPP, ONVIF)")
        self.assertEqual(second.protocols, "CoAP")
        store.remove_source("DNS-SD")
        self.assertEqual(store.snapshot()[0].protocols, "WS-Discovery (ONVIF)")


@unittest.skipUnless(LOCAL, "no local IPv4 address to multicast from")
class EndToEndTests(unittest.TestCase):
    def run_module(self, cls):
        store = Store()
        module = cls(store)
        module.start()
        self.addCleanup(module.stop)
        return store, module

    def test_wsd_onvif_and_dpws(self):
        http_server = HttpServer({"/dpws": METADATA})
        self.addCleanup(http_server.close)

        def reply(data):
            if b"Probe" not in data:
                return []
            return [
                (PROBE_MATCH % dict(uuid="cam", types="dn:NetworkVideoTransmitter",
                                    scopes="onvif://www.onvif.org/name/FakeCam",
                                    xaddrs=f"http://{LOCAL[0]}/onvif/device_service")).encode(),
                (PROBE_MATCH % dict(uuid="printer", types="wsdp:Device", scopes="",
                                    xaddrs=f"{http_server.url}/dpws http://203.0.113.9/elsewhere")).encode(),
            ]

        device = FakeDevice("239.255.255.250", 3702, reply)
        self.addCleanup(device.close)
        store, _ = self.run_module(wsd.WsDiscovery)
        found = wait_for(lambda: {s.id: s for s in services(store, "WS-Discovery")
                                  if s.id == "urn:uuid:cam" or s.name == "Office Printer"})
        self.assertEqual(sorted(found), ["urn:uuid:cam", "urn:uuid:printer"], found)
        self.assertEqual(found["urn:uuid:cam"].type, "ONVIF")
        self.assertEqual(found["urn:uuid:cam"].apps, ["ONVIF"])
        self.assertIn(("ONVIF name", "FakeCam"), found["urn:uuid:cam"].details)
        self.assertIn(("Manufacturer", "Acme"), found["urn:uuid:printer"].details)
        names = {d.name for d in store.snapshot()}
        self.assertIn("Office Printer", names)

    def test_ssdp_with_description(self):
        http_server = HttpServer({"/desc.xml": DESCRIPTION})
        self.addCleanup(http_server.close)

        def reply(data):
            if not data.startswith(b"M-SEARCH"):
                return []
            return [(f"HTTP/1.1 200 OK\r\nLOCATION: {http_server.url}/desc.xml\r\nSERVER: Fake/1.0\r\nST: {st}\r\n"
                     f"USN: uuid:11111111-2222-3333-4444-555555555555::{st}\r\n\r\n").encode()
                    for st in ("upnp:rootdevice", "urn:dial-multiscreen-org:service:dial:1")]

        device = FakeDevice("239.255.255.250", 1900, reply)
        self.addCleanup(device.close)
        store, _ = self.run_module(ssdp.Ssdp)
        service = wait_for(lambda: next((s for s in services(store, "SSDP") if s.name == "Living Room TV"), None))
        self.assertIsNotNone(service, [s.details for s in services(store, "SSDP")])
        self.assertEqual(service.type, "MediaRenderer:1")
        self.assertEqual(service.url, f"{http_server.url}/ui")
        self.assertIn(("Search target", "urn:dial-multiscreen-org:service:dial:1"), service.details)
        self.assertIn(("Service type", "urn:schemas-upnp-org:service:AVTransport:1"), service.details)

    def test_coap_blockwise(self):
        body = (",".join(f'</res/{i}>;rt="r{i}"' for i in range(8))).encode()
        size = 32

        def reply(data):
            request = coap.parse_message(data)
            if request is None or request["code"] != coap.GET:
                return []
            block = coap.block2(request)
            number = block[0] if block else 0
            chunk = body[number * size:(number + 1) * size]
            more = (number + 1) * size < len(body)
            value = (number << 4) | (0x08 if more else 0) | 1   # szx 1 = 32 bytes
            head = bytes([(1 << 6) | (coap.TYPE_NON << 4) | len(request["token"]), coap.CONTENT])
            return [head + struct.pack("!H", 100 + number) + request["token"]
                    + coap._option(coap.OPT_CONTENT_FORMAT, bytes([40]))
                    + coap._option(coap.OPT_BLOCK2 - coap.OPT_CONTENT_FORMAT, coap._uint(value) or b"\x00")
                    + b"\xff" + chunk]

        device = FakeDevice("224.0.1.187", 5683, reply)
        self.addCleanup(device.close)
        store, _ = self.run_module(coap.Coap)
        service = wait_for(lambda: next(iter(services(store, "CoAP")), None))
        self.assertIsNotNone(service)
        self.assertEqual(service.details[0], ("Resources", "8"))
        self.assertIn(("/res/7", 'rt="r7"'), service.details)

    def test_stopped_module_reports_nothing(self):
        device = FakeDevice("239.255.255.250", 1900, lambda data: [
            b"HTTP/1.1 200 OK\r\nST: upnp:rootdevice\r\nUSN: uuid:late::upnp:rootdevice\r\n\r\n"])
        self.addCleanup(device.close)
        store = Store()
        module = ssdp.Ssdp(store)
        module.start()
        self.assertTrue(wait_for(lambda: services(store, "SSDP")))
        module.stop()
        store.remove_source("SSDP")
        module.rescan()
        time.sleep(0.6)
        self.assertEqual(services(store, "SSDP"), [])
        module.start()
        self.addCleanup(module.stop)
        self.assertTrue(wait_for(lambda: services(store, "SSDP")))


if __name__ == "__main__":
    unittest.main()
