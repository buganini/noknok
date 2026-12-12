"""BLE worker process: the only code that touches Bluetooth.

Run as `python -m discovery.ble_worker`. On macOS a process without Bluetooth
permission is killed by the system as soon as it uses CoreBluetooth, so this
runs apart from the GUI.

Protocol, one JSON object per line.
  stdin:   {"cmd": "rescan"}
           {"cmd": "connect", "id": n, "address": a}        connect and stay connected
           {"cmd": "read", "address": a, "handle": h}       read one characteristic
           {"cmd": "notify", "address": a, "handle": h, "on": bool}
           {"cmd": "disconnect", "address": a}
           EOF ends the worker
  stdout:  {"adv": address, "name": s, "kind": "" | "iBeacon" | "Mesh" | "Find My", "details": [[k, v], …]}
           {"gatt": n, "services": […]} | {"gatt": n, "error": s}     answer to connect, see describe()
           {"update": address, "values": {handle: text}, "notifying": [handle, …]}
           {"update": address, "ended": s}      disconnected; s says why, "" when asked for
           {"error": s}     scanning cannot work; with "unavailable": true when this machine has no usable Bluetooth
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import time

REPORT_INTERVAL = 2.0  # at most one RSSI-only update per device in this time
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 3.0     # per characteristic
NOTIFY_INTERVAL = 0.3  # at most one update per connection in this time

# The few company identifiers worth naming; the rest are shown as numbers.
COMPANIES = {
    0x0006: "Microsoft", 0x004C: "Apple", 0x0059: "Nordic Semiconductor", 0x0075: "Samsung",
    0x0087: "Garmin", 0x00E0: "Google", 0x0157: "Huami", 0x02E5: "Espressif", 0x038F: "Xiaomi",
}
BASE_UUID_TAIL = "-0000-1000-8000-00805f9b34fb"

_out_lock = threading.Lock()


def emit(message: dict):
    with _out_lock:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


def uuid_label(uuid: str, names=None) -> str:
    """'0000180f-…' -> 'Battery Service (180f)'; unknown UUIDs are returned as they are."""
    if names is None:
        from bleak.uuids import uuidstr_to_str as names
    uuid = uuid.lower()
    short = uuid[4:8] if uuid.startswith("0000") and uuid.endswith(BASE_UUID_TAIL) else uuid
    name = names(uuid)
    if not name or name in ("Unknown", "Vendor specific"):
        return short
    return f"{name} ({short})"


MESH_PROVISIONING = "00001827" + BASE_UUID_TAIL
MESH_PROXY = "00001828" + BASE_UUID_TAIL
MESH_PROXY_KINDS = {0: "Network ID", 1: "Node identity", 2: "Private network identity", 3: "Private node identity"}


def ibeacon(adv) -> list[tuple[str, str]]:
    """Proximity UUID, major, minor and measured power of an iBeacon frame, or []."""
    data = bytes(adv.manufacturer_data.get(0x004C, b""))
    if len(data) < 23 or data[0] != 0x02 or data[1] != 0x15:
        return []
    u = data[2:18].hex()
    power = int.from_bytes(data[22:23], "big", signed=True)
    return [("iBeacon UUID", f"{u[:8]}-{u[8:12]}-{u[12:16]}-{u[16:20]}-{u[20:]}"),
            ("iBeacon major", str(int.from_bytes(data[18:20], "big"))),
            ("iBeacon minor", str(int.from_bytes(data[20:22], "big"))),
            ("iBeacon power", f"{power} dBm at 1 m")]


# Apple manufacturer data is a sequence of (type, length, payload) messages.
APPLE_MESSAGES = {
    0x02: "iBeacon", 0x03: "AirPrint", 0x05: "AirDrop", 0x06: "HomeKit", 0x07: "Proximity Pairing",
    0x08: "Hey Siri", 0x09: "AirPlay target", 0x0A: "AirPlay source", 0x0B: "Magic Switch", 0x0C: "Handoff",
    0x0D: "Tethering target", 0x0E: "Tethering source", 0x0F: "Nearby Action", 0x10: "Nearby Info",
    0x12: "Find My",
}


def apple_messages(adv) -> list[tuple[int, bytes]]:
    data = bytes(adv.manufacturer_data.get(0x004C, b""))
    out, pos = [], 0
    while pos + 2 <= len(data):
        kind, length = data[pos], data[pos + 1]
        out.append((kind, data[pos + 2:pos + 2 + length]))
        pos += 2 + length
    return out


def find_my(adv) -> list[tuple[str, str]]:
    """The Find My network frame of an AirTag or another Find My accessory, or [].

    A short frame is sent while the owner's device is around; the long one,
    carrying a rotating public key, once the item has been away from it.
    """
    for kind, payload in apple_messages(adv):
        if kind == 0x12:
            return [("Find My", "Separated from its owner" if len(payload) >= 25 else "Near its owner")]
    return []


def apple(adv) -> list[tuple[str, str]]:
    """Which other Apple messages the advertisement carries."""
    names = [APPLE_MESSAGES.get(kind, f"0x{kind:02x}") for kind, _ in apple_messages(adv) if kind not in (0x02, 0x12)]
    return [("Apple", ", ".join(names))] if names else []


def mesh(adv) -> list[tuple[str, str]]:
    """What a Bluetooth Mesh node says about itself over the GATT bearer, or [].

    Only nodes advertising the Mesh Provisioning (unprovisioned) or Mesh Proxy
    (provisioned) service can be seen; the mesh's own advertising bearer is
    not passed on by the operating systems' scan APIs.
    """
    uuids = {u.lower() for u in adv.service_uuids} | {u.lower() for u in adv.service_data}
    data = {u.lower(): bytes(d) for u, d in adv.service_data.items()}
    if MESH_PROVISIONING in uuids:
        out = [("Mesh", "Unprovisioned device")]
        payload = data.get(MESH_PROVISIONING, b"")
        if len(payload) >= 16:
            out.append(("Mesh device UUID", payload[:16].hex()))
        if len(payload) >= 18:
            out.append(("Mesh OOB info", f"0x{int.from_bytes(payload[16:18], 'big'):04x}"))
        return out
    if MESH_PROXY in uuids:
        out = [("Mesh", "Provisioned node (proxy)")]
        payload = data.get(MESH_PROXY, b"")
        if payload:
            kind = MESH_PROXY_KINDS.get(payload[0], f"type {payload[0]}")
            out.append((f"Mesh {kind.lower()}", payload[1:].hex()))
        return out
    return []


def kind_of(adv) -> str:
    return "iBeacon" if ibeacon(adv) else "Find My" if find_my(adv) else "Mesh" if mesh(adv) else ""


def advertisement_details(address: str, adv, names=None) -> list[tuple[str, str]]:
    details = [("Address", address)]
    if adv.local_name:
        details.append(("Local name", adv.local_name))
    if adv.rssi is not None:
        details.append(("RSSI", f"{adv.rssi} dBm"))
    if adv.tx_power is not None:
        details.append(("Tx power", f"{adv.tx_power} dBm"))
    details += ibeacon(adv) + find_my(adv) + mesh(adv)
    for company, data in adv.manufacturer_data.items():
        name = COMPANIES.get(company)
        label = f"{name} (0x{company:04x})" if name else f"0x{company:04x}"
        details.append(("Manufacturer", f"{label}: {bytes(data).hex()}"))
    details += apple(adv)
    for uuid in adv.service_uuids:
        details.append(("Service", uuid_label(uuid, names)))
    for uuid, data in adv.service_data.items():
        details.append(("Service data", f"{uuid_label(uuid, names)}: {bytes(data).hex()}"))
    return details


def format_value(data: bytes) -> str:
    """Hex, plus the text when the bytes are printable UTF-8."""
    if not data:
        return "(empty)"
    text = data.hex(" ")
    try:
        decoded = data.rstrip(b"\x00").decode("utf-8")
    except UnicodeDecodeError:
        return text
    return f'{text}  "{decoded}"' if decoded and decoded.isprintable() else text


def describe(services, names=None) -> list:
    """Services with their characteristics and descriptors, as plain data.

    [{"label", "handle", "characteristics": [{"label", "handle", "properties": […], "descriptors": [label, …]}]}]
    """
    out = []
    for service in services:
        characteristics = [{
            "label": uuid_label(ch.uuid, names), "handle": ch.handle, "properties": list(ch.properties),
            "descriptors": [f"{uuid_label(d.uuid, names)}  handle {d.handle}" for d in ch.descriptors],
        } for ch in service.characteristics]
        out.append({"label": uuid_label(service.uuid, names), "handle": service.handle,
                    "characteristics": characteristics})
    return out


def problem(error) -> str:
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return "timed out"
    return str(error) or type(error).__name__


class Worker:
    def __init__(self):
        self.devices = {}    # address -> BLEDevice, needed to connect
        self.reported = {}   # address -> (time, details without RSSI)
        self.sessions = {}   # address of a connected device -> queue of commands for it

    def detected(self, device, adv):
        address = device.address
        now = time.monotonic()
        self.devices[address] = device
        details = advertisement_details(address, adv)
        stable = [d for d in details if d[0] != "RSSI"]
        last = self.reported.get(address)
        if last and last[1] == stable and now - last[0] < REPORT_INTERVAL:
            return
        self.reported[address] = (now, stable)
        emit({"adv": address, "name": adv.local_name or device.name or "", "kind": kind_of(adv), "details": details})

    async def session(self, request_id, address, commands):
        """One connection: answer with the services, then serve read / notify commands until told to stop."""
        from bleak import BleakClient
        device = self.devices.get(address)
        if device is None:
            emit({"gatt": request_id, "error": "The device is no longer in range"})
            return
        answered, reason = False, ""
        gone, dirty = asyncio.Event(), asyncio.Event()
        values, counts, notifying = {}, {}, set()

        def received(ch, data):
            counts[ch.handle] = counts.get(ch.handle, 0) + 1
            values[ch.handle] = f"{format_value(bytes(data))}  (#{counts[ch.handle]})"
            dirty.set()

        def publish():
            emit({"update": address, "values": {str(h): v for h, v in values.items()}, "notifying": sorted(notifying)})

        try:
            async with BleakClient(device, timeout=CONNECT_TIMEOUT, disconnected_callback=lambda c: gone.set()) as client:
                emit({"gatt": request_id, "services": describe(client.services)})
                answered = True
                command = asyncio.ensure_future(commands.get())
                while not gone.is_set():
                    waiters = [asyncio.ensure_future(e.wait()) for e in (gone, dirty)]
                    await asyncio.wait([command, *waiters], return_when=asyncio.FIRST_COMPLETED)
                    for w in waiters:
                        w.cancel()
                    if command.done():
                        request = command.result()
                        command = asyncio.ensure_future(commands.get())
                        if request.get("cmd") == "disconnect":
                            break
                        handle = request.get("handle")
                        ch = client.services.get_characteristic(handle) if isinstance(handle, int) else None
                        if ch is None:
                            continue
                        try:
                            if request["cmd"] == "read":
                                data = await asyncio.wait_for(client.read_gatt_char(ch), READ_TIMEOUT)
                                values[handle] = format_value(bytes(data))
                            elif request.get("on"):
                                await asyncio.wait_for(client.start_notify(ch, received), READ_TIMEOUT)
                                notifying.add(handle)
                            else:
                                await asyncio.wait_for(client.stop_notify(ch), READ_TIMEOUT)
                                notifying.discard(handle)
                        except Exception as error:
                            values[handle] = f"({problem(error)})"
                        dirty.set()
                    if dirty.is_set() and not gone.is_set():
                        dirty.clear()
                        publish()
                        await asyncio.sleep(NOTIFY_INTERVAL)
                else:
                    reason = "The device disconnected"
                command.cancel()
        except asyncio.CancelledError:
            raise
        except (TimeoutError, asyncio.TimeoutError):
            reason = "Timed out connecting to the device"
        except Exception as error:
            reason = problem(error)
        finally:
            self.sessions.pop(address, None)
            if answered:
                emit({"update": address, "ended": reason})
            elif reason:
                emit({"gatt": request_id, "error": reason})

    async def main(self):
        try:
            from bleak import BleakScanner
        except ImportError:
            emit({"error": "the bleak package is not installed", "unavailable": True})
            return
        loop = asyncio.get_running_loop()
        commands: asyncio.Queue = asyncio.Queue()

        def read_stdin():
            for line in sys.stdin:
                try:
                    loop.call_soon_threadsafe(commands.put_nowait, json.loads(line))
                except (ValueError, RuntimeError):
                    pass
            try:
                loop.call_soon_threadsafe(commands.put_nowait, None)
            except RuntimeError:
                pass

        threading.Thread(target=read_stdin, daemon=True).start()
        tasks = set()
        while True:
            scanner = BleakScanner(detection_callback=self.detected)
            try:
                await scanner.start()
            except Exception as error:
                emit({"error": f"Bluetooth is not available: {error}", "unavailable": True})
                return
            try:
                while True:
                    command = await commands.get()
                    if command is None:
                        return
                    if command.get("cmd") == "rescan":
                        self.reported.clear()
                        break
                    address = command.get("address")
                    if command.get("cmd") == "connect":
                        if address in self.sessions:
                            emit({"gatt": command.get("id"), "error": "Already connected"})
                            continue
                        queue = self.sessions[address] = asyncio.Queue()
                        task = asyncio.ensure_future(self.session(command.get("id"), address, queue))
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
                    elif command.get("cmd") in ("read", "notify", "disconnect") and address in self.sessions:
                        self.sessions[address].put_nowait(command)
            finally:
                try:
                    await scanner.stop()
                except Exception:
                    pass


def run():
    # A windowed (no console) build starts without standard streams of its own.
    if sys.stdin is None:
        sys.stdin = open(0, encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = open(1, "w", encoding="utf-8")
    asyncio.run(Worker().main())


if __name__ == "__main__":
    run()
