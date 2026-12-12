"""DNS-SD over mDNS (RFC 6762 / 6763)."""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from zeroconf import ServiceBrowser, ServiceInfo, ServiceStateChange, Zeroconf

from store import Service
from . import apps
from .base import Discovery

log = logging.getLogger(__name__)

META = "_services._dns-sd._udp.local."
RESOLVE_TIMEOUT_MS = 3000

# Service types that are reachable with a browser.
URL_SCHEMES = {
    "_http._tcp.local.": "http",
    "_https._tcp.local.": "https",
}


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


class DnsSd(Discovery):
    name = "DNS-SD"

    def __init__(self, store):
        super().__init__(store)
        self._zc: Zeroconf | None = None
        self._lock = threading.Lock()
        self._browsers: dict[str, ServiceBrowser] = {}
        self._pool: ThreadPoolExecutor | None = None
        self._stopped = True

    def start(self):
        if not self._stopped:
            return
        self._stopped = False
        # zeroconf invokes handlers on its event loop thread, where blocking
        # calls are not allowed, so all real work is handed to this pool.
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="dnssd")
        self._zc = Zeroconf()
        self._browse(META, self._on_type)

    def rescan(self):
        """Restart every browser so each type is queried afresh."""
        if self._stopped:
            return
        with self._lock:
            browsers, self._browsers = self._browsers, {}
        for browser in browsers.values():
            self._submit(self._cancel, browser)
        self._submit(self._browse, META, self._on_type)
        for type_ in browsers:
            if type_ != META:
                self._submit(self._browse, type_, self._on_service)

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            self._browsers = {}
        zc, self._zc = self._zc, None
        if zc:
            zc.close()

    # -- browsing ----------------------------------------------------------

    def _browse(self, type_: str, handler):
        with self._lock:
            if self._stopped or type_ in self._browsers:
                return
            try:
                self._browsers[type_] = ServiceBrowser(self._zc, type_, handlers=[handler])
            except Exception as e:  # malformed type names seen in the wild
                log.debug("cannot browse %s: %s", type_, e)

    @staticmethod
    def _cancel(browser):
        try:
            browser.cancel()
        except Exception as e:
            log.debug("cancel failed: %s", e)

    def _submit(self, fn, *args):
        try:
            self._pool.submit(fn, *args)
        except RuntimeError:  # pool already shut down
            pass

    def _on_type(self, zeroconf, service_type, name, state_change):
        # For the meta query, "name" is itself a service type.
        if state_change is ServiceStateChange.Added:
            self._submit(self._browse, name, self._on_service)

    def _on_service(self, zeroconf, service_type, name, state_change):
        if state_change is ServiceStateChange.Removed:
            self._submit(self.store.remove_service, self.name, name)
        else:
            self._submit(self._resolve, service_type, name)

    # -- resolving ---------------------------------------------------------

    def _resolve(self, type_: str, name: str):
        zc = self._zc
        if zc is None:
            return
        try:
            info = ServiceInfo(type_, name)
            if not info.request(zc, RESOLVE_TIMEOUT_MS):
                return
        except Exception as e:
            log.debug("cannot resolve %s: %s", name, e)
            return

        addresses = info.parsed_scoped_addresses()
        host = (info.server or "").rstrip(".")
        if not addresses and not host:
            return

        instance = name[: -len(type_) - 1] if name.endswith("." + type_) else name
        short_type = type_.removesuffix(".local.")

        txt = [(_text(k), _text(v)) for k, v in (info.properties or {}).items()]
        url = ""
        scheme = URL_SCHEMES.get(type_)
        if scheme:
            target = next((a for a in addresses if ":" not in a), host)
            path = dict(txt).get("path", "/")
            if not path.startswith("/"):
                path = "/" + path
            url = f"{scheme}://{target}:{info.port}{path}"

        details = [("Instance", instance), ("Type", short_type)]
        if host:
            details.append(("Host", host))
        if info.port:
            details.append(("Port", str(info.port)))
        details += [(f"TXT {k}", v) for k, v in txt]

        names = {}
        if host:
            names[host.removesuffix(".local")] = 50

        if self._stopped:
            return
        self.store.report(
            addresses=addresses,
            hostnames=[host],
            names=names,
            service=Service(
                source=self.name, id=name, name=instance, type=short_type,
                port=info.port or None, url=url, details=details,
                apps=apps.dnssd(short_type),
            ),
        )
