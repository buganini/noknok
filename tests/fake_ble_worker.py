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


subscribed = threading.Event()


def notify():
    count = 0
    while True:
        subscribed.wait()
        count += 1
        tree = json.loads(json.dumps(TREE))
        tree[1][1][0][0] += f"  = {90 - count:02x}  (#{count})"
        emit({"notify": "AA:BB:CC:00:00:01", "tree": tree})
        time.sleep(0.2)


threading.Thread(target=advertise, daemon=True).start()
threading.Thread(target=notify, daemon=True).start()
for line in sys.stdin:
    command = json.loads(line)
    if command["cmd"] == "notify":
        if command["address"].endswith("01"):
            tree = json.loads(json.dumps(TREE))
            tree[1][1][0][0] += "  = (waiting)"
            emit({"gatt": command["id"], "tree": tree})
            subscribed.set()
        else:
            emit({"gatt": command["id"], "error": "The device has no characteristic that notifies or indicates"})
    if command["cmd"] == "unnotify":
        subscribed.clear()
        time.sleep(0.3)
        emit({"notify": command["address"], "ended": ""})
    if command["cmd"] == "gatt":
        if command["address"].endswith("01"):
            tree = json.loads(json.dumps(TREE))
            if command.get("values"):
                tree[0][1][0][0] += '  = 42 61 6e 64  "Band"'
                tree[1][1][0][0] += "  = 5a"
            emit({"gatt": command["id"], "tree": tree})
        else:
            emit({"gatt": command["id"], "error": "Device refused the connection"})
