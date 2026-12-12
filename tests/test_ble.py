"""BLE module against a fake worker process; no Bluetooth is used."""
import os
import sys
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from discovery import ble, ble_worker
from store import Store

FAKE = [sys.executable, os.path.join(HERE, "fake_ble_worker.py")]
BAND, OTHER = "AA:BB:CC:00:00:01", "AA:BB:CC:00:00:02"


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def names(uuid):
    return {"0000180f-0000-1000-8000-00805f9b34fb": "Battery Service",
            "00002a19-0000-1000-8000-00805f9b34fb": "Battery Level"}.get(uuid, "Unknown")


class FormatTests(unittest.TestCase):
    def test_uuid_label(self):
        self.assertEqual(ble_worker.uuid_label("0000180F-0000-1000-8000-00805F9B34FB", names), "Battery Service (180f)")
        self.assertEqual(ble_worker.uuid_label("0000fe95-0000-1000-8000-00805f9b34fb", names), "fe95")
        custom = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
        self.assertEqual(ble_worker.uuid_label(custom, names), custom)

    def test_advertisement_details(self):
        adv = types.SimpleNamespace(local_name="Band", rssi=-70, tx_power=None,
                                    manufacturer_data={0x004C: b"\x10\x05", 0x1234: b"\x01"},
                                    service_uuids=["0000180f-0000-1000-8000-00805f9b34fb"],
                                    service_data={"0000fe95-0000-1000-8000-00805f9b34fb": b"\xab"})
        self.assertEqual(ble_worker.advertisement_details("ADDR", adv, names), [
            ("Address", "ADDR"), ("Local name", "Band"), ("RSSI", "-70 dBm"),
            ("Manufacturer", "Apple (0x004c): 1005"), ("Manufacturer", "0x1234: 01"),
            ("Service", "Battery Service (180f)"), ("Service data", "fe95: ab")])

    def test_gatt_tree(self):
        descriptor = types.SimpleNamespace(uuid="00002902-0000-1000-8000-00805f9b34fb", handle=13)
        characteristic = types.SimpleNamespace(uuid="00002a19-0000-1000-8000-00805f9b34fb", handle=11,
                                               properties=["read", "notify"], descriptors=[descriptor])
        service = types.SimpleNamespace(uuid="0000180f-0000-1000-8000-00805f9b34fb", handle=10,
                                        characteristics=[characteristic])
        self.assertEqual(ble_worker.gatt_tree([service], names), [
            ["Battery Service (180f)  handle 10", [
                ["Battery Level (2a19)  [read, notify]  handle 11", [["2902  handle 13", []]]]]]])


class ModuleTests(unittest.TestCase):
    def module(self, mode="normal", expiry=60.0):
        store = Store()
        module = ble.Ble(store)
        module.command = FAKE + [mode]
        module.expiry = expiry
        module.start()
        self.addCleanup(module.stop)
        return store, module

    def test_scan_and_gatt(self):
        store, module = self.module()
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 2))
        band = next(d for d in store.snapshot() if d.ip == BAND)
        service, = band.services.values()
        self.assertEqual((band.name, service.source, service.extra), ("Fake Band", "BLE", {"ble": BAND}))
        self.assertIn(("Service", "Battery Service (180f)"), service.details)
        tree = module.read_gatt(BAND)
        self.assertEqual(tree[1][0], "Battery Service (180f)  handle 10")
        self.assertEqual(tree[1][1][0][1][0][0], "Client Characteristic Configuration (2902)  handle 13")
        with self.assertRaises(ble.GattError) as raised:
            module.read_gatt(OTHER)
        self.assertEqual(str(raised.exception), "Device refused the connection")
        self.assertEqual(module.error, "")

    def test_expiry_spares_devices_with_a_gatt_read(self):
        store, module = self.module("once", expiry=0.6)
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 2))
        module.read_gatt(BAND)
        self.assertTrue(wait_for(lambda: [d.ip for d in store.snapshot()] == [BAND]))
        time.sleep(0.5)
        self.assertEqual([d.ip for d in store.snapshot()], [BAND])

    def test_stop_and_restart(self):
        store, module = self.module()
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 2))
        module.stop()
        store.remove_source("BLE")
        time.sleep(0.5)
        self.assertEqual(store.snapshot(), [])
        with self.assertRaises(ble.GattError):
            module.read_gatt(BAND)
        module.start()
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 2))

    @unittest.skipUnless(sys.platform == "darwin", "macOS permission failure")
    def test_worker_killed_for_missing_permission(self):
        store, module = self.module("abort")
        self.assertTrue(wait_for(lambda: module.error))
        self.assertIn("allow Bluetooth", module.error)
        self.assertEqual(store.snapshot(), [])
        with self.assertRaises(ble.GattError):
            module.read_gatt(BAND)


if __name__ == "__main__":
    unittest.main()
