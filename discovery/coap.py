"""CoAP resource discovery (RFC 7252, link format RFC 6690, Block2 RFC 7959)."""
from __future__ import annotations

import os
import struct

from store import Service
from .prober import Prober

TYPE_CON, TYPE_NON, TYPE_ACK, TYPE_RST = range(4)
GET = 0x01
CONTENT = 0x45          # 2.05
OPT_URI_PATH = 11
OPT_CONTENT_FORMAT = 12
OPT_BLOCK2 = 23
MAX_BLOCKS = 64
PATH = (".well-known", "core")


def _option(delta: int, value: bytes) -> bytes:
    def nibble(n):
        if n < 13:
            return n, b""
        if n < 269:
            return 13, bytes([n - 13])
        return 14, struct.pack("!H", n - 269)
    d, d_ext = nibble(delta)
    l, l_ext = nibble(len(value))
    return bytes([(d << 4) | l]) + d_ext + l_ext + value


def _uint(value: int) -> bytes:
    return value.to_bytes((value.bit_length() + 7) // 8, "big")


def build_get(message_id: int, token: bytes, block: int | None = None, szx: int = 6,
              type_: int = TYPE_NON) -> bytes:
    """GET /.well-known/core, optionally asking for one Block2 block."""
    out = bytes([(1 << 6) | (type_ << 4) | len(token), GET]) + struct.pack("!H", message_id) + token
    number = 0
    for segment in PATH:
        out += _option(OPT_URI_PATH - number, segment.encode())
        number = OPT_URI_PATH
    if block is not None:
        out += _option(OPT_BLOCK2 - number, _uint((block << 4) | szx))
    return out


def parse_message(data: bytes) -> dict | None:
    """type, code, id, token, options {number: [bytes]}, payload; None if malformed."""
    if len(data) < 4 or data[0] >> 6 != 1:
        return None
    token_length = data[0] & 0x0F
    if token_length > 8 or len(data) < 4 + token_length:
        return None
    message = dict(type=(data[0] >> 4) & 3, code=data[1], id=struct.unpack("!H", data[2:4])[0],
                   token=data[4:4 + token_length], options={}, payload=b"")
    pos, number = 4 + token_length, 0
    while pos < len(data):
        if data[pos] == 0xFF:
            message["payload"] = data[pos + 1:]
            break
        delta, length = data[pos] >> 4, data[pos] & 0x0F
        pos += 1
        fields = []
        for nibble in (delta, length):
            if nibble == 13:
                if pos + 1 > len(data):
                    return None
                nibble, pos = data[pos] + 13, pos + 1
            elif nibble == 14:
                if pos + 2 > len(data):
                    return None
                nibble, pos = struct.unpack("!H", data[pos:pos + 2])[0] + 269, pos + 2
            elif nibble == 15:
                return None
            fields.append(nibble)
        delta, length = fields
        if pos + length > len(data):
            return None
        number += delta
        message["options"].setdefault(number, []).append(data[pos:pos + length])
        pos += length
    return message


def block2(message: dict) -> tuple[int, bool, int] | None:
    """(block number, more, szx) of a response, or None when it is not block-wise."""
    values = message["options"].get(OPT_BLOCK2)
    if not values:
        return None
    value = int.from_bytes(values[0], "big")
    return value >> 4, bool(value & 0x08), value & 0x07


def _split(text: str, separator: str) -> list[str]:
    """Split outside "quoted strings" and <URI references>."""
    parts, part, quoted, angle = [], "", False, False
    for ch in text:
        if ch == '"' and not angle:
            quoted = not quoted
        elif ch == "<" and not quoted:
            angle = True
        elif ch == ">" and not quoted:
            angle = False
        if ch == separator and not quoted and not angle:
            parts.append(part)
            part = ""
        else:
            part += ch
    parts.append(part)
    return [p.strip() for p in parts if p.strip()]


def parse_links(text: str) -> list[tuple[str, dict[str, str]]]:
    """CoRE link format: [(path, {attribute: value})]."""
    out = []
    for link in _split(text, ","):
        if not link.startswith("<") or ">" not in link:
            continue
        path, _, rest = link[1:].partition(">")
        attributes = {}
        for part in _split(rest, ";"):
            name, sep, value = part.partition("=")
            attributes[name.strip()] = value.strip().strip('"') if sep else ""
        out.append((path, attributes))
    return out


class Coap(Prober):
    name = "CoAP"
    group = "224.0.1.187"
    port = 5683
    listen = 8.0   # multicast responses are delayed by up to the default leisure (~5 s)

    def __init__(self, store):
        super().__init__(store)
        self._token = b""
        self._message_id = 0
        self._partial: dict[str, list[bytes]] = {}

    def reset(self):
        self._token = os.urandom(4)
        self._message_id = int.from_bytes(os.urandom(2), "big")
        self._partial = {}

    def _next_id(self) -> int:
        self._message_id = (self._message_id + 1) & 0xFFFF
        return self._message_id

    def probes(self):
        return [build_get(self._next_id(), self._token)]

    def handle(self, data, ip, port, sock):
        message = parse_message(data)
        if message is None or message["token"] != self._token or message["code"] != CONTENT:
            return
        if message["type"] == TYPE_CON:
            sock.sendto(bytes([(1 << 6) | (TYPE_ACK << 4), 0]) + struct.pack("!H", message["id"]), (ip, port))
        block = block2(message)
        if block is None:
            self._report(ip, port, message["payload"])
            return
        number, more, szx = block
        blocks = self._partial.setdefault(ip, [])
        if number != len(blocks):
            return  # duplicate or out of order: the repeated probe restarts at block 0
        blocks.append(message["payload"])
        if more and len(blocks) < MAX_BLOCKS:
            sock.sendto(build_get(self._next_id(), self._token, len(blocks), szx, TYPE_CON), (ip, port))
        else:
            self._report(ip, port, b"".join(blocks))

    def _report(self, ip: str, port: int, payload: bytes):
        links = parse_links(payload.decode("utf-8", "replace"))
        details = [("Resources", str(len(links)))]
        for path, attributes in links:
            details.append((path, " ".join(f'{k}="{v}"' if v else k for k, v in attributes.items())))
        self.report(
            addresses=[ip],
            service=Service(source=self.name, id=f"{ip}:{port}", name="CoAP", type="coap",
                            port=port, url="", details=details),
        )
