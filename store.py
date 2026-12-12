"""Device data model and merge logic shared by all discovery modules."""
from __future__ import annotations

import ipaddress
import threading
import time
from dataclasses import dataclass, field


@dataclass
class Service:
    source: str                 # "DNS-SD", "WS-Discovery", "SSDP", "CoAP"
    id: str                     # unique within the source
    name: str = ""
    type: str = ""
    port: int | None = None
    url: str = ""
    details: list[tuple[str, str]] = field(default_factory=list)
    extra: dict[str, str] = field(default_factory=dict)   # data for the program, not shown as-is
    apps: list[str] = field(default_factory=list)         # application protocols this confirms ("ONVIF", "IPP", …)


def _ip_sort_key(addr: str):
    """IPv4 first, then routable IPv6, link-local, loopback; numeric within each."""
    host, _, scope = addr.partition("%")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return (9, 0, addr)
    if ip.is_loopback:
        rank = 3
    elif ip.version == 4:
        rank = 0
    elif ip.is_link_local:
        rank = 2
    else:
        rank = 1
    return (rank, int(ip), scope)


@dataclass
class Device:
    id: int
    addresses: set[str] = field(default_factory=set)
    hostnames: set[str] = field(default_factory=set)
    uuids: set[str] = field(default_factory=set)
    mac: str = ""
    names: dict[str, int] = field(default_factory=dict)   # name -> priority, lower wins
    name_sources: dict[str, str] = field(default_factory=dict)   # name -> protocol that reported it
    services: dict[tuple[str, str], Service] = field(default_factory=dict)
    first_seen: float = 0.0
    last_seen: float = 0.0

    @property
    def keys(self) -> set[str]:
        return self.addresses | self.hostnames | self.uuids

    @property
    def sorted_addresses(self) -> list[str]:
        return sorted(self.addresses, key=_ip_sort_key)

    @property
    def ip(self) -> str:
        addrs = self.sorted_addresses
        return addrs[0] if addrs else ""

    @property
    def name(self) -> str:
        if self.names:
            return min(self.names.items(), key=lambda kv: (kv[1], kv[0]))[0]
        return ""

    @property
    def sources(self) -> list[str]:
        return sorted({s.source for s in self.services.values()})

    @property
    def apps(self) -> list[str]:
        return sorted({a for s in self.services.values() for a in s.apps}, key=str.lower)

    @property
    def protocols(self) -> str:
        """'DNS-SD, WS-Discovery (IPP, ONVIF)': how it was found, then what it speaks."""
        text = ", ".join(self.sources)
        return f"{text} ({', '.join(self.apps)})" if self.apps else text

    @property
    def anonymous(self) -> bool:
        """Nothing but nameless BLE advertisements: hidden unless asked for."""
        return bool(self.services) and all(s.extra.get("anonymous") for s in self.services.values())

    @property
    def sort_key(self):
        return _ip_sort_key(self.ip) if self.addresses else (8, 0, self.name)

    def copy(self) -> "Device":
        return Device(
            self.id, set(self.addresses), set(self.hostnames), set(self.uuids), self.mac,
            dict(self.names), dict(self.name_sources), dict(self.services), self.first_seen, self.last_seen,
        )


class Store:
    """Thread-safe collection of devices.

    Discovery modules call report() / remove_service() from their own threads.
    on_change is invoked (outside the lock is not guaranteed, keep it cheap)
    whenever the content changes.
    """

    def __init__(self, on_change=None):
        self._lock = threading.RLock()
        self._devices: dict[int, Device] = {}
        self._index: dict[str, int] = {}      # merge key -> device id
        self._alias: dict[int, int] = {}      # merged-away id -> surviving id
        self._next_id = 1
        self.on_change = on_change

    # -- writing -----------------------------------------------------------

    def report(self, *, addresses=(), hostnames=(), uuids=(), names=None,
               mac: str = "", service: Service | None = None) -> int | None:
        """Record an observation and return the id of the device it landed on."""
        addresses = {a for a in addresses if a}
        hostnames = {h.lower().rstrip(".") for h in hostnames if h}
        uuids = {u.lower() for u in uuids if u}
        keys = addresses | hostnames | uuids
        if not keys:
            return None
        now = time.time()
        with self._lock:
            ids = sorted({self._index[k] for k in keys if k in self._index})
            if ids:
                dev = self._devices[ids[0]]
                for other in ids[1:]:
                    self._merge(dev, self._devices.pop(other))
            else:
                dev = Device(self._next_id, first_seen=now)
                self._next_id += 1
                self._devices[dev.id] = dev
            dev.addresses |= addresses
            dev.hostnames |= hostnames
            dev.uuids |= uuids
            for k in keys:
                self._index[k] = dev.id
            for name, prio in (names or {}).items():
                if name:
                    dev.names[name] = min(prio, dev.names.get(name, prio))
                    if service is not None:
                        dev.name_sources.setdefault(name, service.source)
            if mac:
                dev.mac = mac
            if service is not None:
                dev.services[(service.source, service.id)] = service
            dev.last_seen = now
            dev_id = dev.id
        self._changed()
        return dev_id

    def _merge(self, dev: Device, other: Device):
        dev.addresses |= other.addresses
        dev.hostnames |= other.hostnames
        dev.uuids |= other.uuids
        dev.mac = dev.mac or other.mac
        for name, prio in other.names.items():
            dev.names[name] = min(prio, dev.names.get(name, prio))
        for name, source in other.name_sources.items():
            dev.name_sources.setdefault(name, source)
        dev.services.update(other.services)
        dev.first_seen = min(dev.first_seen, other.first_seen)
        for k in other.keys:
            self._index[k] = dev.id
        self._alias[other.id] = dev.id

    def remove_service(self, source: str, service_id: str):
        """Drop a service; a device left with no services is dropped too."""
        changed = False
        with self._lock:
            for dev in list(self._devices.values()):
                if dev.services.pop((source, service_id), None) is not None:
                    changed = True
                    if not dev.services:
                        self._drop(dev)
        if changed:
            self._changed()

    def remove_source(self, source: str):
        """Drop everything a protocol reported (it was switched off)."""
        changed = False
        with self._lock:
            for dev in list(self._devices.values()):
                keys = [k for k in dev.services if k[0] == source]
                for k in keys:
                    del dev.services[k]
                for name in [n for n, src in dev.name_sources.items() if src == source]:
                    del dev.name_sources[name]
                    dev.names.pop(name, None)
                if keys:
                    changed = True
                    if not dev.services:
                        self._drop(dev)
        if changed:
            self._changed()

    def set_macs(self, macs: dict[str, str]):
        """Fill in MAC addresses of known devices; never creates a device."""
        changed = False
        with self._lock:
            for ip, mac in macs.items():
                dev = self._devices.get(self._index.get(ip))
                if dev is not None and dev.mac != mac:
                    dev.mac = mac
                    changed = True
        if changed:
            self._changed()

    def _drop(self, dev: Device):
        del self._devices[dev.id]
        for k in dev.keys:
            if self._index.get(k) == dev.id:
                del self._index[k]

    def touch(self):
        """Ask for a redraw although no device changed (a module's status did)."""
        self._changed()

    def _changed(self):
        if self.on_change:
            self.on_change()

    # -- reading -----------------------------------------------------------

    def resolve(self, dev_id: int | None) -> int | None:
        """Follow merges: return the id that now holds dev_id's data."""
        with self._lock:
            while dev_id in self._alias:
                dev_id = self._alias[dev_id]
            return dev_id if dev_id in self._devices else None

    def get(self, dev_id) -> Device | None:
        """Copy of one device, following merges; None when it is gone."""
        with self._lock:
            dev = self._devices.get(self.resolve(dev_id))
            return dev.copy() if dev else None

    def snapshot(self) -> list[Device]:
        """Copies of all devices, sorted by address."""
        with self._lock:
            devices = [d.copy() for d in self._devices.values()]
        devices.sort(key=lambda d: d.sort_key)
        return devices
