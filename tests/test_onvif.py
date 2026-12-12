"""ONVIF client against a fake device served on localhost."""
import base64
import hashlib
import http.server
import os
import re
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import onvif

USER, PASSWORD = "admin", "s3cret & <more>"
CLOCK_SKEW = -7200   # the fake device's clock is two hours behind


def soap(body):
    return ('<?xml version="1.0"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:tt="http://www.onvif.org/ver10/schema" xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
            'xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
            f"<s:Body>{body}</s:Body></s:Envelope>").encode()


FAULT = soap('<s:Fault><s:Code><s:Value>s:Sender</s:Value><s:Subcode><s:Value>ter:NotAuthorized</s:Value></s:Subcode>'
             '</s:Code><s:Reason><s:Text xml:lang="en">Sender not Authorized</s:Text></s:Reason></s:Fault>')


class FakeCamera:
    """Device and media service on one HTTP server.

    mode: "wsse" checks the UsernameToken digest, "http-digest" demands HTTP
    Digest authentication, "services" has no GetCapabilities.
    """

    def __init__(self, mode="wsse", host="127.0.0.1"):
        camera = self
        self.mode = mode
        self.requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def send(self, status, body, headers=()):
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Type", "application/soap+xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                data = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                operation = re.search(r"<(?:tds|trt):(\w+)", data).group(1)
                camera.requests.append((self.path, operation))
                if operation == "GetSystemDateAndTime":
                    t = time.gmtime(time.time() + CLOCK_SKEW)
                    return self.send(200, soap(
                        "<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tt:UTCDateTime>"
                        f"<tt:Time><tt:Hour>{t.tm_hour}</tt:Hour><tt:Minute>{t.tm_min}</tt:Minute><tt:Second>{t.tm_sec}</tt:Second></tt:Time>"
                        f"<tt:Date><tt:Year>{t.tm_year}</tt:Year><tt:Month>{t.tm_mon}</tt:Month><tt:Day>{t.tm_mday}</tt:Day></tt:Date>"
                        "</tt:UTCDateTime></tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse>"))
                if camera.mode == "http-digest":
                    if "Digest " not in self.headers.get("Authorization", ""):
                        return self.send(401, b"", [("WWW-Authenticate", 'Digest realm="cam", nonce="abc123", qop="auth"')])
                elif not camera.authorized(data):
                    return self.send(400, FAULT)
                self.send(200, camera.answer(operation, data))

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer((host, 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://{host}:{self.port}/onvif/device_service"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def authorized(self, data):
        match = re.search(r"<wsse:Username>(.*?)</wsse:Username>.*?<wsse:Password[^>]*>(.*?)</wsse:Password>"
                          r".*?<wsse:Nonce[^>]*>(.*?)</wsse:Nonce>.*?<wsu:Created>(.*?)</wsu:Created>", data, re.S)
        if not match:
            return False
        user, digest, nonce, created = match.groups()
        # Like a real device: the timestamp must be close to the device's own clock.
        stamp = time.mktime(time.strptime(created[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
        if abs(stamp - (time.time() + CLOCK_SKEW)) > 30:
            return False
        expected = base64.b64encode(hashlib.sha1(
            base64.b64decode(nonce) + created.encode() + PASSWORD.encode()).digest()).decode()
        return user == USER and digest == expected

    def answer(self, operation, data):
        # The device believes it lives at 10.9.9.9; clients must keep talking to the real host.
        media = f"http://10.9.9.9:{self.port}/onvif/media"
        if operation == "GetCapabilities":
            if self.mode == "services":
                return soap('<s:Fault><s:Code><s:Value>s:Receiver</s:Value></s:Code>'
                            '<s:Reason><s:Text>Action Not Supported</s:Text></s:Reason></s:Fault>')
            return soap(f"<tds:GetCapabilitiesResponse><tds:Capabilities><tt:Media><tt:XAddr>{media}</tt:XAddr>"
                        "</tt:Media></tds:Capabilities></tds:GetCapabilitiesResponse>")
        if operation == "GetServices":
            return soap("<tds:GetServicesResponse><tds:Service><tds:Namespace>http://www.onvif.org/ver10/media/wsdl"
                        f"</tds:Namespace><tds:XAddr>{media}</tds:XAddr></tds:Service></tds:GetServicesResponse>")
        if operation == "GetProfiles":
            return soap(
                '<trt:GetProfilesResponse>'
                '<trt:Profiles token="main" fixed="true"><tt:Name>Main Stream</tt:Name><tt:VideoEncoderConfiguration token="v1">'
                '<tt:Name>enc</tt:Name><tt:Encoding>H264</tt:Encoding><tt:Resolution><tt:Width>1920</tt:Width>'
                '<tt:Height>1080</tt:Height></tt:Resolution></tt:VideoEncoderConfiguration></trt:Profiles>'
                '<trt:Profiles token="sub"><tt:Name>Sub Stream</tt:Name></trt:Profiles>'
                '<trt:Profiles token="broken"><tt:Name>Broken</tt:Name></trt:Profiles>'
                '</trt:GetProfilesResponse>')
        if operation == "GetStreamUri":
            token = re.search(r"<trt:ProfileToken>(.*?)</trt:ProfileToken>", data).group(1)
            if token == "broken":
                return soap('<s:Fault><s:Code><s:Value>s:Sender</s:Value></s:Code>'
                            '<s:Reason><s:Text>No such profile</s:Text></s:Reason></s:Fault>')
            return soap("<trt:GetStreamUriResponse><trt:MediaUri>"
                        f"<tt:Uri>rtsp://10.9.9.9:554/live/{token}?a=1&amp;b=2</tt:Uri>"
                        "</trt:MediaUri></trt:GetStreamUriResponse>")
        raise AssertionError(operation)


class HelperTests(unittest.TestCase):
    def test_password_digest_matches_the_specification_example(self):
        # Example from the ONVIF Core Specification / WS-UsernameToken.
        nonce = base64.b64decode("LKqI6G/AikKCQrN0zqZFlg==")
        self.assertEqual(onvif.password_digest(nonce, "2010-09-16T07:50:45Z", "userpassword"),
                         "tuOSpGlFlIXsozq4HFNeeGeFLEI=")

    def test_same_host(self):
        self.assertEqual(onvif.same_host("http://10.9.9.9:8080/media?x=1", "http://192.168.1.20/onvif/device_service"),
                         "http://192.168.1.20:8080/media?x=1")
        self.assertEqual(onvif.same_host("rtsp://cam.local/live", "http://192.168.1.20:80/x"), "rtsp://192.168.1.20/live")

    def test_with_credentials(self):
        self.assertEqual(onvif.with_credentials("rtsp://192.168.1.20:554/live?a=1", "admin", "p@ss:w/rd"),
                         "rtsp://admin:p%40ss%3Aw%2Frd@192.168.1.20:554/live?a=1")
        self.assertEqual(onvif.with_credentials("rtsp://192.168.1.20/live", "", "x"), "rtsp://192.168.1.20/live")
        self.assertEqual(onvif.with_credentials("rtsp://old:creds@192.168.1.20/live", "u", ""), "rtsp://u@192.168.1.20/live")


class ClientTests(unittest.TestCase):
    def camera(self, mode="wsse"):
        camera = FakeCamera(mode)
        self.addCleanup(camera.close)
        return camera

    def check(self, profiles):
        self.assertEqual([(p.token, p.name, p.summary) for p in profiles],
                         [("main", "Main Stream", "H264 1920x1080"), ("sub", "Sub Stream", ""), ("broken", "Broken", "")])
        self.assertEqual(profiles[0].uri, "rtsp://127.0.0.1:554/live/main?a=1&b=2")
        self.assertEqual(profiles[1].uri, "rtsp://127.0.0.1:554/live/sub?a=1&b=2")
        self.assertEqual((profiles[2].uri, profiles[2].error), ("", "No such profile"))

    def test_streams_with_skewed_device_clock(self):
        camera = self.camera()
        self.check(onvif.get_streams(camera.url, USER, PASSWORD))
        # Every request went to the discovered host, although the device advertised 10.9.9.9.
        self.assertEqual({path for path, _ in camera.requests}, {"/onvif/device_service", "/onvif/media"})

    def test_wrong_password(self):
        camera = self.camera()
        with self.assertRaises(onvif.AuthError) as raised:
            onvif.get_streams(camera.url, USER, "wrong")
        self.assertIn("Authentication failed", str(raised.exception))

    def test_missing_credentials(self):
        camera = self.camera()
        with self.assertRaises(onvif.AuthError) as raised:
            onvif.get_streams(camera.url, "", "")
        self.assertIn("requires a user name", str(raised.exception))

    def test_http_digest_fallback(self):
        camera = self.camera("http-digest")
        self.check(onvif.get_streams(camera.url, USER, PASSWORD))

    def test_get_services_fallback(self):
        camera = self.camera("services")
        self.check(onvif.get_streams(camera.url, USER, PASSWORD))
        self.assertIn(("/onvif/device_service", "GetServices"), camera.requests)

    def test_unreachable(self):
        camera = FakeCamera()
        url = camera.url
        camera.close()
        with self.assertRaises(onvif.Unreachable):
            onvif.get_streams(url, USER, PASSWORD)


if __name__ == "__main__":
    unittest.main()
