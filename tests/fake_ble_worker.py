"""Stands in for discovery/ble_worker.py: same protocol, no Bluetooth.

argv[1]: "normal" (default), "once" (advertise once, then stay silent) or
"abort" (die the way macOS kills a process without Bluetooth permission).
"""
import json
import os
import signal
import sys
import threading
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "normal"
if mode == "abort":
    os.kill(os.getpid(), signal.SIGABRT)

TREE = [
    ["Generic Access Profile (1800)  handle 1", [
        ["Device Name (2a00)  [read]  handle 2", []],
    ]],
    ["Battery Service (180f)  handle 10", [
        ["Battery Level (2a19)  [read, notify]  handle 11", [
            ["Client Characteristic Configuration (2902)  handle 13", []],
        ]],
    ]],
]


def emit(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def advertise():
    while True:
        emit({"adv": "AA:BB:CC:00:00:01", "name": "Fake Band",
              "details": [["Address", "AA:BB:CC:00:00:01"], ["Local name", "Fake Band"], ["RSSI", "-60 dBm"],
                          ["Service", "Battery Service (180f)"]]})
        emit({"adv": "AA:BB:CC:00:00:02", "name": "", "kind": "iBeacon", "details": [["Address", "AA:BB:CC:00:00:02"]]})
        emit({"adv": "AA:BB:CC:00:00:03", "name": "", "kind": "", "details": [["Address", "AA:BB:CC:00:00:03"]]})
        if mode == "once":
            return
        time.sleep(0.3)


threading.Thread(target=advertise, daemon=True).start()
for line in sys.stdin:
    command = json.loads(line)
    if command["cmd"] == "gatt":
        if command["address"].endswith("01"):
            emit({"gatt": command["id"], "tree": TREE})
        else:
            emit({"gatt": command["id"], "error": "Device refused the connection"})
