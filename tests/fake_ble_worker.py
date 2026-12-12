"""Stands in for discovery/ble_worker.py: same protocol, no Bluetooth.

argv[1]: "normal" (default), "once" (advertise once, then stay silent) or
"missing" (no Bluetooth adapter) or
"abort" (die the way macOS kills a process without Bluetooth permission).
"""
import json
import os
import signal
import sys
import threading
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "normal"
if mode == "missing":
    print(json.dumps({"error": "Bluetooth is not available: no adapter", "unavailable": True}), flush=True)
    sys.exit(0)
if mode == "abort":
    os.kill(os.getpid(), signal.SIGABRT)

SERVICES = [
    {"label": "Generic Access Profile (1800)", "handle": 1, "characteristics": [
        {"label": "Device Name (2a00)", "handle": 2, "properties": ["read"], "descriptors": []}]},
    {"label": "Battery Service (180f)", "handle": 10, "characteristics": [
        {"label": "Battery Level (2a19)", "handle": 11, "properties": ["read", "notify"],
         "descriptors": ["Client Characteristic Configuration (2902)  handle 13"]},
        {"label": "6e400002-b5a3-f393-e0a9-e50e24dcca9e", "handle": 20, "properties": ["write"], "descriptors": []}]},
]
BAND = "AA:BB:CC:00:00:01"
values, notifying, count = {}, set(), [0]


def publish():
    emit({"update": BAND, "values": {str(h): v for h, v in values.items()}, "notifying": sorted(notifying)})


def emit(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def advertise():
    while True:
        emit({"adv": "AA:BB:CC:00:00:01", "name": "Fake Band",
              "details": [["Address", "AA:BB:CC:00:00:01"], ["Local name", "Fake Band"], ["RSSI", "-60 dBm"],
                          ["Service", "Battery Service (180f)"]]})
        emit({"adv": "AA:BB:CC:00:00:02", "name": "", "kind": "iBeacon", "details": [["Address", "AA:BB:CC:00:00:02"]]})
        emit({"adv": "AA:BB:CC:00:00:03", "name": "", "kind": "Find My", "details": [["Address", "AA:BB:CC:00:00:03"]]})
        if mode == "once":
            return
        time.sleep(0.3)


def notify():
    while True:
        time.sleep(0.2)
        if 11 in notifying:
            count[0] += 1
            values[11] = f"{90 - count[0]:02x}  (#{count[0]})"
            publish()


threading.Thread(target=advertise, daemon=True).start()
threading.Thread(target=notify, daemon=True).start()
connected = False
for line in sys.stdin:
    command = json.loads(line)
    name, address = command["cmd"], command.get("address")
    if name == "connect":
        if address == BAND:
            connected = True
            values.clear()
            emit({"gatt": command["id"], "services": SERVICES})
        else:
            emit({"gatt": command["id"], "error": "Device refused the connection"})
    elif not connected or address != BAND:
        continue
    elif name == "read":
        values[command["handle"]] = {2: '42 61 6e 64  "Band"', 11: "5a"}.get(command["handle"], "(not permitted)")
        publish()
    elif name == "notify":
        (notifying.add if command["on"] else notifying.discard)(command["handle"])
        publish()
    elif name == "disconnect":
        connected = False
        notifying.clear()
        emit({"update": BAND, "ended": ""})
