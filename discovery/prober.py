"""Base for protocols that multicast a probe and collect unicast answers."""
from __future__ import annotations

import logging
import select
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .base import Discovery
from .net import local_ipv4

log = logging.getLogger(__name__)


class Prober(Discovery):
    group = ""          # multicast group
    port = 0
    listen = 4.0        # seconds to collect answers after the last probe
    repeat = 2          # UDP is lossy: send each probe this many times
    ttl = 2

    def __init__(self, store):
        super().__init__(store)
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._running = False
        self._pool: ThreadPoolExecutor | None = None

    # -- protocol hooks ----------------------------------------------------

    def probes(self) -> list[bytes]:
        raise NotImplementedError

    def handle(self, data: bytes, ip: str, port: int, sock: socket.socket):
        """Called on the prober thread for every datagram received."""
        raise NotImplementedError

    def reset(self):
        """Forget per-scan state before a new round."""

    def clear(self):
        """Forget everything learned so far; called when the module (re)starts."""

    # -- lifecycle ---------------------------------------------------------

    def start(self):
        if self._running:
            return
        self.clear()
        self._running = True
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix=self.name)
        self._wake.set()
        self._thread = threading.Thread(target=self._loop, name=self.name, daemon=True)
        self._thread.start()

    def rescan(self):
        self._wake.set()

    def stop(self):
        self._running = False
        self._wake.set()
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)
        thread, self._thread = self._thread, None
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)

    def submit(self, fn, *args):
        """Run slow follow-up work (HTTP fetches) off the prober thread."""
        try:
            self._pool.submit(self._guard, fn, *args)
        except RuntimeError:  # pool shut down
            pass

    def _guard(self, fn, *args):
        if not self._running:
            return
        try:
            fn(*args)
        except Exception:
            log.exception("%s follow-up failed", self.name)

    def report(self, **kwargs):
        if self._running:
            self.store.report(**kwargs)

    # -- probing -----------------------------------------------------------

    def _loop(self):
        while True:
            self._wake.wait()
            if not self._running:
                return
            self._wake.clear()
            try:
                self._scan()
            except Exception:
                log.exception("%s scan failed", self.name)

    def _open(self, ip: str) -> socket.socket | None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, self.ttl)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
            sock.bind((ip, 0))
            sock.setblocking(False)
            return sock
        except OSError as e:
            log.debug("%s: cannot open socket on %s: %s", self.name, ip, e)
            return None

    def _scan(self):
        self.reset()
        socks = [s for s in (self._open(ip) for ip in local_ipv4()) if s]
        if not socks:
            return
        try:
            probes = self.probes()
            for round_ in range(self.repeat):
                for sock in socks:
                    for probe in probes:
                        try:
                            sock.sendto(probe, (self.group, self.port))
                        except OSError as e:
                            log.debug("%s: send failed: %s", self.name, e)
                self._receive(socks, 0.3 if round_ < self.repeat - 1 else self.listen)
        finally:
            for sock in socks:
                sock.close()

    def _receive(self, socks, duration: float):
        deadline = time.monotonic() + duration
        while self._running:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            readable, _, _ = select.select(socks, [], [], min(remaining, 0.2))
            for sock in readable:
                try:
                    data, addr = sock.recvfrom(65535)
                except OSError:
                    continue
                try:
                    self.handle(data, addr[0], addr[1], sock)
                except Exception:
                    log.exception("%s: bad datagram from %s", self.name, addr[0])
