"""Application-layer protocols a discovery result confirms.

Only what the device itself announced counts: a DNS-SD service type, a
WS-Discovery type, a UPnP device or service type, a BLE advertisement kind.
Nothing is guessed from ports or vendors; unknown types map to nothing.
"""
from __future__ import annotations

# DNS-SD service type (without the leading underscore and the transport)
DNSSD = {
    "http": "HTTP", "https": "HTTPS", "ssh": "SSH", "sftp-ssh": "SFTP", "ftp": "FTP", "telnet": "Telnet",
    "smb": "SMB", "afpovertcp": "AFP", "nfs": "NFS", "webdav": "WebDAV", "webdavs": "WebDAV",
    "rfb": "VNC", "rdp": "RDP", "rtsp": "RTSP", "mqtt": "MQTT", "secure-mqtt": "MQTT", "coap": "CoAP",
    "ipp": "IPP", "ipps": "IPPS", "printer": "LPD", "pdl-datastream": "RAW print",
    "scanner": "Scanner", "uscan": "eSCL", "uscans": "eSCL",
    "airplay": "AirPlay", "raop": "AirPlay audio", "airdrop": "AirDrop", "airport": "AirPort",
    "companion-link": "Apple Companion", "mediaremotetv": "Apple TV Remote", "touch-able": "Apple Remote",
    "sleep-proxy": "Sleep Proxy", "adisk": "Time Machine", "daap": "DAAP", "dpap": "DPAP",
    "hap": "HomeKit", "homekit": "HomeKit", "matter": "Matter", "matterc": "Matter", "matterd": "Matter",
    "meshcop": "Thread", "trel": "Thread",
    "googlecast": "Google Cast", "googlezone": "Google Cast", "androidtvremote2": "Android TV Remote",
    "spotify-connect": "Spotify Connect", "sonos": "Sonos", "amzn-wplay": "Amazon Fire TV",
    "hue": "Philips Hue", "esphomelib": "ESPHome", "miio": "Xiaomi miIO", "home-assistant": "Home Assistant",
    "elg": "Elgato", "nvstream": "NVIDIA GameStream", "workstation": "Workstation",
}

# WS-Discovery type local names
WSD = {
    "NetworkVideoTransmitter": "ONVIF", "NetworkVideoDisplay": "ONVIF",
    "PrintDeviceType": "WSD Print", "ScanDeviceType": "WSD Scan", "Computer": "Windows host",
}

# UPnP device / service type names (the part before the version)
UPNP = {
    "MediaRenderer": "DLNA renderer", "MediaServer": "DLNA server",
    "InternetGatewayDevice": "IGD", "WANIPConnection": "IGD", "WANPPPConnection": "IGD",
    "WFADevice": "WPS", "WFAWLANConfig": "WPS", "dial": "DIAL",
    "ZonePlayer": "Sonos", "RenderingControl": "", "AVTransport": "", "ConnectionManager": "",
}


def _unique(values) -> list[str]:
    out = []
    for value in values:
        if value and value not in out:
            out.append(value)
    return out


def dnssd(service_type: str) -> list[str]:
    """'_airplay._tcp' -> ['AirPlay']."""
    label = service_type.split(".")[0].lstrip("_").lower()
    return _unique([DNSSD.get(label, "")])


def wsd(types, onvif: bool) -> list[str]:
    return _unique((["ONVIF"] if onvif else []) + [WSD.get(t, "") for t in types])


def upnp(urns) -> list[str]:
    """Device types, service types and search targets -> protocols."""
    out = []
    for urn in urns:
        parts = urn.split(":")
        if urn.startswith("urn:") and len(parts) >= 5:
            out.append(UPNP.get(parts[3], ""))
    return _unique(out)
