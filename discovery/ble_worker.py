"""BLE worker process: the only code that touches Bluetooth.

Run as `python -m discovery.ble_worker`. On macOS a process without Bluetooth
permission is killed by the system as soon as it uses CoreBluetooth, so this
runs apart from the GUI.

Protocol, one JSON object per line.
  stdin:   {"cmd": "rescan"} | {"cmd": "gatt", "id": n, "address": a, "values": bool}
           {"cmd": "notify", "id": n, "address": a}   stay connected, subscribe to everything that notifies
           {"cmd": "unnotify", "address": a}
           EOF ends the worker
  stdout:  {"adv": address, "name": s, "kind": "" | "iBeacon" | "Mesh", "details": [[k, v], …]}
           {"gatt": n, "tree": [[label, children], …]} | {"gatt": n, "error": s}
           {"notify": address, "tree": […]}           a subscribed value changed
           {"notify": address, "ended": s}            the subscription is over; s says why, "" when asked for
           {"error": s}     scanning cannot work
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
NOTIFY_INTERVAL = 0.3  # at most one tree update per subscription in this time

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
    return "iBeacon" if ibeacon(adv) else "Mesh" if mesh(adv) else ""


def advertisement_details(address: str, adv, names=None) -> list[tuple[str, str]]:
    details = [("Address", address)]
    if adv.local_name:
        details.append(("Local name", adv.local_name))
    if adv.rssi is not None:
        details.append(("RSSI", f"{adv.rssi} dBm"))
    if adv.tx_power is not None:
        details.append(("Tx power", f"{adv.tx_power} dBm"))
    details += ibeacon(adv) + mesh(adv)
    for company, data in adv.manufacturer_data.items():
        name = COMPANIES.get(company)
        label = f"{name} (0x{company:04x})" if name else f"0x{company:04x}"
        details.append(("Manufacturer", f"{label}: {bytes(data).hex()}"))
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


def gatt_tree(services, names=None, values=None) -> list:
    """[[label, children]] for service -> characteristic -> descriptor.

    values: {characteristic handle: text} to show after the characteristics that were read.
    """
    tree = []
    for service in services:
        characteristics = []
        for ch in service.characteristics:
            label = f"{uuid_label(ch.uuid, names)}  [{', '.join(ch.properties)}]  handle {ch.handle}"
            if values and ch.handle in values:
                label += f"  = {values[ch.handle]}"
            descriptors = [[f"{uuid_label(d.uuid, names)}  handle {d.handle}", []] for d in ch.descriptors]
            characteristics.append([label, descriptors])
        tree.append([f"{uuid_label(service.uuid, names)}  handle {service.handle}", characteristics])
    return tree


class Worker:
    def __init__(self):
        self.devices = {}    # address -> BLEDevice, needed to connect
        self.reported = {}   # address -> (time, details without RSSI)
        self.subscriptions = {}   # address -> task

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

    async def gatt(self, request_id, address, read_values=False):
        from bleak import BleakClient
        device = self.devices.get(address)
        if device is None:
            emit({"gatt": request_id, "error": "The device is no longer in range"})
            return
        try:
            async with BleakClient(device, timeout=CONNECT_TIMEOUT) as client:
                values = {}
                if read_values:
                    for service in client.services:
                        for ch in service.characteristics:
                            if "read" not in ch.properties:
                                continue
                            try:
                                data = await asyncio.wait_for(client.read_gatt_char(ch), READ_TIMEOUT)
                                values[ch.handle] = format_value(bytes(data))
                            except (TimeoutError, asyncio.TimeoutError):
                                values[ch.handle] = "(timed out)"
                            except Exception as error:
                                values[ch.handle] = f"(not readable: {str(error) or type(error).__name__})"
                tree = gatt_tree(client.services, values=values)
        except (TimeoutError, asyncio.TimeoutError):
            emit({"gatt": request_id, "error": "Timed out connecting to the device"})
        except Exception as error:
            emit({"gatt": request_id, "error": str(error) or type(error).__name__})
        else:
            emit({"gatt": request_id, "tree": tree})

    async def notify(self, request_id, address):
        """Connect, subscribe to every notifying / indicating characteristic, report until told to stop."""
        from bleak import BleakClient
        device = self.devices.get(address)
        if device is None:
            emit({"gatt": request_id, "error": "The device is no longer in range"})
            return
        answered, reason = False, ""
        gone, dirty = asyncio.Event(), asyncio.Event()
        values, counts = {}, {}

        def received(ch, data):
            counts[ch.handle] = counts.get(ch.handle, 0) + 1
            values[ch.handle] = f"{format_value(bytes(data))}  (#{counts[ch.handle]})"
            dirty.set()

        try:
            async with BleakClient(device, timeout=CONNECT_TIMEOUT, disconnected_callback=lambda c: gone.set()) as client:
                subscribed = 0
                for service in client.services:
                    for ch in service.characteristics:
                        if not {"notify", "indicate"} & set(ch.properties):
                            continue
                        try:
                            await client.start_notify(ch, received)
                            values.setdefault(ch.handle, "(waiting)")
                            subscribed += 1
                        except Exception as error:
                            values[ch.handle] = f"(cannot subscribe: {str(error) or type(error).__name__})"
                if not subscribed:
                    emit({"gatt": request_id, "error": "The device has no characteristic that notifies or indicates"
                          if not values else "Could not subscribe to any characteristic"})
                    return
                emit({"gatt": request_id, "tree": gatt_tree(client.services, values=values)})
                answered = True
                while not gone.is_set():
                    waiters = [asyncio.ensure_future(e.wait()) for e in (gone, dirty)]
                    await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                    for w in waiters:
                        w.cancel()
                    if dirty.is_set():
                        dirty.clear()
                        emit({"notify": address, "tree": gatt_tree(client.services, values=values)})
                        await asyncio.sleep(NOTIFY_INTERVAL)
                reason = "The device disconnected"
        except asyncio.CancelledError:
            raise
        except (TimeoutError, asyncio.TimeoutError):
            reason = "Timed out connecting to the device"
        except Exception as error:
            reason = str(error) or type(error).__name__
        finally:
            self.subscriptions.pop(address, None)
            if answered:
                emit({"notify": address, "ended": reason})
            elif reason:
                emit({"gatt": request_id, "error": reason})

    async def main(self):
        try:
            from bleak import BleakScanner
        except ImportError:
            emit({"error": "the bleak package is not installed"})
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
                emit({"error": f"Bluetooth is not available: {error}"})
                return
            try:
                while True:
                    command = await commands.get()
                    if command is None:
                        return
                    if command.get("cmd") == "rescan":
                        self.reported.clear()
                        break
                    if command.get("cmd") == "notify" and command.get("address") not in self.subscriptions:
                        task = asyncio.ensure_future(self.notify(command.get("id"), command.get("address")))
                        self.subscriptions[command.get("address")] = task
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
                    if command.get("cmd") == "unnotify" and command.get("address") in self.subscriptions:
                        self.subscriptions[command["address"]].cancel()
                    if command.get("cmd") == "gatt":
                        task = asyncio.ensure_future(self.gatt(command.get("id"), command.get("address"), bool(command.get("values"))))
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
            finally:
                try:
                    await scanner.stop()
                except Exception:
                    pass


if __name__ == "__main__":
    asyncio.run(Worker().main())
