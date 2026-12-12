"""Bluetooth Low Energy: advertisement scan, and GATT access on demand.

Bluetooth itself is used by a worker process (ble_worker.py); this module
starts it and turns what it prints into store entries.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time

from store import Service
from .base import Discovery

log = logging.getLogger(__name__)

EXPIRY = 60.0        # seconds without an advertisement before a device is dropped
GATT_TIMEOUT = 25.0
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class GattError(Exception):
    """A failure worth showing to the user as-is."""


class Ble(Discovery):
    name = "BLE"
    # In a packaged build the executable is the application itself (see main.py).
    command = ([sys.executable, "--ble-worker"] if getattr(sys, "frozen", False)
               else [sys.executable, "-m", "discovery.ble_worker"])
    expiry = EXPIRY
    anonymous = False   # also list devices that advertise no name
    always_listed = {"iBeacon"}   # kinds listed even without a name

    def __init__(self, store):
        super().__init__(store)
        self._lock = threading.Lock()
        self._process = None
        self._seen = {}       # address -> time of the last advertisement
        self._names = {}      # address -> last name advertised; a name is not in every advertisement
        self._kinds = {}      # address -> "iBeacon" | "Mesh" | "Find My"
        self._keep = set()    # addresses exempt from expiry (GATT read or being read)
        self._pending = {}    # request id -> [threading.Event, result]
        self._connected = set()   # addresses with an open GATT connection
        # Called as on_update(address, update or None, ended or None) from a worker thread.
        # update: {"values": {handle: text}, "notifying": {handle, …}}, the whole current state.
        # ended: "" or the reason, once the connection is over.
        self.on_update = None
        self._next_request = 0

    # -- lifecycle ---------------------------------------------------------

    def start(self):
        if self._process is not None:
            return
        self._seen, self._keep, self._names, self._kinds = {}, set(), {}, {}
        self.error = ""
        try:
            process = subprocess.Popen(self.command, cwd=ROOT if os.path.isdir(ROOT) else None,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        except OSError as error:
            self._fail(f"Cannot start the BLE worker: {error}")
            return
        self._process = process
        threading.Thread(target=self._read, args=(process,), daemon=True).start()
        threading.Thread(target=self._expire, args=(process,), daemon=True).start()

    def rescan(self):
        self._send({"cmd": "rescan"})

    def stop(self):
        process, self._process = self._process, None
        if process is None:
            return
        try:
            process.stdin.close()   # the worker exits at end of input
        except OSError:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        self._abort_pending("BLE scanning was switched off")

    def _send(self, message: dict) -> bool:
        process = self._process
        if process is None:
            return False
        try:
            with self._lock:
                process.stdin.write(json.dumps(message) + "\n")
                process.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def _fail(self, message: str):
        self.error = message
        self.store.touch()

    # -- worker output -----------------------------------------------------

    def _read(self, process):
        for line in process.stdout:
            if self._process is not process:
                break
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if "adv" in message:
                self._advertisement(message)
            elif "update" in message:
                self._update(message["update"], message)
            elif "gatt" in message:
                pending = self._pending.pop(message["gatt"], None)
                if pending:
                    pending[1] = message
                    pending[0].set()
            elif "error" in message:
                self._fail(str(message["error"]))
        process.stdout.close()
        code = process.wait()
        if self._process is not process:
            return   # stopped on purpose
        self._process = None
        if not self.error:
            if code == -signal.SIGABRT and sys.platform == "darwin":
                self._fail("macOS stopped the BLE scan: allow Bluetooth for the application noknok was "
                           "started from (System Settings > Privacy & Security > Bluetooth)")
            else:
                self._fail(f"The BLE worker stopped unexpectedly (exit code {code})")
        self._abort_pending("The BLE worker stopped")

    def _advertisement(self, message):
        address = message["adv"]
        name = message.get("name") or self._names.get(address, "")
        # A beacon often alternates its beacon frame with other advertisements,
        # so what it was recognised as is remembered like its name.
        kind = message.get("kind") or self._kinds.get(address, "")
        if name:
            self._names[address] = name
        if kind:
            self._kinds[address] = kind
        if not (name or kind in self.always_listed or self.anonymous):
            return
        self._seen[address] = time.monotonic()
        self.store.report(
            addresses=[address],
            names={name: 40} if name else None,
            service=Service(source=self.name, id=address, name=name, type=kind or "BLE",
                            details=[tuple(d) for d in message.get("details", [])],
                            extra={"ble": address}, apps=[kind] if kind else []),
        )

    def set_anonymous(self, on: bool):
        """List nameless devices too, or drop the ones listed and ignore them from now on."""
        self.anonymous = on
        if not on:
            for address in [a for a in list(self._seen)
                            if a not in self._names and self._kinds.get(a) not in self.always_listed]:
                self._seen.pop(address, None)
                self._keep.discard(address)
                self.store.remove_service(self.name, address)

    def _expire(self, process):
        while self._process is process:
            time.sleep(min(5.0, self.expiry / 4))
            now = time.monotonic()
            for address, seen in list(self._seen.items()):
                if now - seen > self.expiry and address not in self._keep and self._process is process:
                    self._seen.pop(address, None)
                    self._names.pop(address, None)
                    self._kinds.pop(address, None)
                    self.store.remove_service(self.name, address)

    # -- GATT --------------------------------------------------------------

    def connect(self, address: str) -> list:
        """Connect and stay connected; returns the services (see ble_worker.describe).

        Blocking; call it from a worker thread. Raises GattError. Values read
        or notified later, and the end of the connection, arrive through
        on_update.
        """
        with self._lock:
            self._next_request += 1
            request = self._next_request
        pending = self._pending[request] = [threading.Event(), None]
        self._keep.add(address)
        if not self._send({"cmd": "connect", "id": request, "address": address}):
            self._pending.pop(request, None)
            raise GattError("BLE scanning is switched off")
        if not pending[0].wait(GATT_TIMEOUT):
            self._pending.pop(request, None)
            self._send({"cmd": "disconnect", "address": address})
            raise GattError("Timed out connecting to the device")
        result = pending[1]
        if "error" in result:
            raise GattError(str(result["error"]))
        self._connected.add(address)
        return result.get("services", [])

    def read(self, address: str, handle: int):
        """Read one characteristic; the value arrives through on_update."""
        self._send({"cmd": "read", "address": address, "handle": handle})

    def set_notify(self, address: str, handle: int, on: bool):
        """Subscribe to, or unsubscribe from, one characteristic's notifications / indications."""
        self._send({"cmd": "notify", "address": address, "handle": handle, "on": on})

    def disconnect(self, address: str):
        self._send({"cmd": "disconnect", "address": address})

    def _update(self, address, message):
        ended = message.get("ended")
        if ended is not None:
            self._connected.discard(address)
        update = None
        if "values" in message:
            update = {"values": {int(h): v for h, v in message["values"].items()},
                      "notifying": set(message.get("notifying", []))}
        if self.on_update:
            try:
                self.on_update(address, update, ended)
            except Exception:
                log.exception("BLE update handler failed")

    def _abort_pending(self, reason: str):
        for address in list(self._connected):
            self._update(address, {"ended": reason})
        for request in list(self._pending):
            pending = self._pending.pop(request, None)
            if pending:
                pending[1] = {"error": reason}
                pending[0].set()
