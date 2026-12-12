"""MAC addresses from the operating system's ARP cache. Sends nothing."""
from __future__ import annotations

import re
import subprocess
import sys

from hostenv import external_process_environment

_IP = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
_MAC = re.compile(r"\b([0-9A-Fa-f]{1,2}(?:[:-][0-9A-Fa-f]{1,2}){5})\b")


def parse_arp(text: str) -> dict[str, str]:
    """{ip: mac} from `arp -an` (macOS, Linux, BSD) or `arp -a` (Windows) output."""
    out = {}
    for line in text.splitlines():
        ip, mac = _IP.search(line), _MAC.search(line)
        if not ip or not mac:
            continue
        octets = [int(part, 16) for part in re.split("[:-]", mac.group(1))]
        if octets[0] & 1 or not any(octets):
            continue  # multicast / broadcast / incomplete
        out[ip.group(1)] = ":".join(f"{o:02x}" for o in octets)
    return out


def read_arp() -> dict[str, str]:
    command = ["arp", "-a"] if sys.platform == "win32" else ["arp", "-an"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=5,
                                env=external_process_environment(),
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return parse_arp(result.stdout)
