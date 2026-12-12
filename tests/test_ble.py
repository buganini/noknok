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
            ("Manufacturer", "Apple (0x004c): 1005"), ("Manufacturer", "0x1234: 01"), ("Apple", "Nearby Info"),
            ("Service", "Battery Service (180f)"), ("Service data", "fe95: ab")])

    def adv(self, **kwargs):
        fields = dict(local_name=None, rssi=None, tx_power=None, manufacturer_data={}, service_uuids=[], service_data={})
        return types.SimpleNamespace(**{**fields, **kwargs})

    def test_ibeacon(self):
        frame = bytes.fromhex("0215" "e2c56db5dffb48d2b060d0f5a71096e0" "0001" "ff02" "c5")
        adv = self.adv(manufacturer_data={0x004C: frame})
        self.assertEqual(ble_worker.kind_of(adv), "iBeacon")
        self.assertEqual(ble_worker.ibeacon(adv), [
            ("iBeacon UUID", "e2c56db5-dffb-48d2-b060-d0f5a71096e0"), ("iBeacon major", "1"),
            ("iBeacon minor", "65282"), ("iBeacon power", "-59 dBm at 1 m")])
        # Other Apple frames (Continuity) and short ones are not iBeacons.
        self.assertEqual(ble_worker.ibeacon(self.adv(manufacturer_data={0x004C: b"\x10\x05\x01"})), [])
        self.assertEqual(ble_worker.ibeacon(self.adv(manufacturer_data={0x004C: frame[:10]})), [])
        self.assertEqual(ble_worker.ibeacon(self.adv(manufacturer_data={0x0059: frame})), [])

    def test_find_my_and_other_apple_messages(self):
        # The frame an AirTag sends while its owner is around.
        near = self.adv(manufacturer_data={0x004C: bytes.fromhex("12021401")})
        self.assertEqual(ble_worker.kind_of(near), "Find My")
        self.assertEqual(ble_worker.find_my(near), [("Find My", "Near its owner")])
        away = self.adv(manufacturer_data={0x004C: bytes.fromhex("1219") + bytes(25)})
        self.assertEqual(ble_worker.find_my(away), [("Find My", "Separated from its owner")])
        phone = self.adv(manufacturer_data={0x004C: bytes.fromhex("0c0e00112233445566778899aabbccdd" "1005011c112233" "ee00")})
        self.assertEqual(ble_worker.kind_of(phone), "")
        self.assertEqual(ble_worker.apple(phone), [("Apple", "Handoff, Nearby Info, 0xee")])
        self.assertEqual(ble_worker.apple(self.adv(manufacturer_data={0x0059: b"\x12\x02"})), [])
        self.assertEqual(ble_worker.advertisement_details("A", near, names),
                         [("Address", "A"), ("Find My", "Near its owner"), ("Manufacturer", "Apple (0x004c): 12021401")])

    def test_mesh(self):
        provisioning = "00001827-0000-1000-8000-00805f9b34fb"
        proxy = "00001828-0000-1000-8000-00805F9B34FB"
        adv = self.adv(service_uuids=[provisioning], service_data={provisioning: bytes(range(16)) + b"\x00\x20"})
        self.assertEqual(ble_worker.kind_of(adv), "Mesh")
        self.assertEqual(ble_worker.mesh(adv), [("Mesh", "Unprovisioned device"),
                                                ("Mesh device UUID", bytes(range(16)).hex()), ("Mesh OOB info", "0x0020")])
        adv = self.adv(service_data={proxy: b"\x00" + bytes(range(8))})
        self.assertEqual(ble_worker.mesh(adv), [("Mesh", "Provisioned node (proxy)"),
                                                ("Mesh network id", bytes(range(8)).hex())])
        self.assertEqual(ble_worker.mesh(self.adv(service_uuids=[proxy])), [("Mesh", "Provisioned node (proxy)")])
        self.assertEqual(ble_worker.kind_of(self.adv(service_uuids=["0000180f-0000-1000-8000-00805f9b34fb"])), "")

    def test_format_value(self):
        self.assertEqual(ble_worker.format_value(b"Band\x00"), '42 61 6e 64 00  "Band"')
        self.assertEqual(ble_worker.format_value(b"\x5a"), '5a  "Z"')
        self.assertEqual(ble_worker.format_value(b"\xff\x01"), "ff 01")
        self.assertEqual(ble_worker.format_value(b"\x01\x02"), "01 02")
        self.assertEqual(ble_worker.format_value(b""), "(empty)")

    def test_describe(self):
        descriptor = types.SimpleNamespace(uuid="00002902-0000-1000-8000-00805f9b34fb", handle=13)
        characteristic = types.SimpleNamespace(uuid="00002a19-0000-1000-8000-00805f9b34fb", handle=11,
                                               properties=["read", "notify"], descriptors=[descriptor])
        service = types.SimpleNamespace(uuid="0000180f-0000-1000-8000-00805f9b34fb", handle=10,
                                        characteristics=[characteristic])
        self.assertEqual(ble_worker.describe([service], names), [
            {"label": "Battery Service (180f)", "handle": 10, "characteristics": [
                {"label": "Battery Level (2a19)", "handle": 11, "properties": ["read", "notify"],
                 "descriptors": ["2902  handle 13"]}]}])


class ModuleTests(unittest.TestCase):
    def module(self, mode="normal", expiry=60.0, anonymous=True):
        store = Store()
        module = ble.Ble(store)
        module.anonymous = anonymous
        module.command = FAKE + [mode]
        module.expiry = expiry
        module.start()
        self.addCleanup(module.stop)
        return store, module

    def connected(self):
        store, module = self.module()
        updates = []
        module.on_update = lambda address, update, ended: updates.append((address, update, ended))
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 3))
        return store, module, updates

    def test_scan(self):
        store, module = self.module()
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 3))
        band = next(d for d in store.snapshot() if d.ip == BAND)
        service, = band.services.values()
        self.assertEqual((band.name, service.source, service.type, service.extra), ("Fake Band", "BLE", "BLE", {"ble": BAND}))
        other = next(d for d in store.snapshot() if d.ip == OTHER)
        self.assertEqual([s.type for s in other.services.values()], ["iBeacon"])
        self.assertEqual((band.protocols, other.protocols), ("BLE", "BLE (iBeacon)"))
        self.assertIn(("Service", "Battery Service (180f)"), service.details)
        self.assertEqual(module.error, "")

    def test_connect_and_read_one_characteristic(self):
        store, module, updates = self.connected()
        with self.assertRaises(ble.GattError) as raised:
            module.connect(OTHER)
        self.assertEqual(str(raised.exception), "Device refused the connection")
        services = module.connect(BAND)
        self.assertEqual([s["label"] for s in services], ["Generic Access Profile (1800)", "Battery Service (180f)"])
        self.assertEqual(services[1]["characteristics"][0]["properties"], ["read", "notify"])
        self.assertEqual(updates, [])   # nothing is read until asked
        module.read(BAND, 2)
        self.assertTrue(wait_for(lambda: updates))
        self.assertEqual(updates[-1], (BAND, {"values": {2: '42 61 6e 64  "Band"'}, "notifying": set()}, None))
        module.read(BAND, 11)
        self.assertTrue(wait_for(lambda: len(updates) == 2))
        self.assertEqual(updates[-1][1]["values"], {2: '42 61 6e 64  "Band"', 11: "5a"})
        module.disconnect(BAND)
        self.assertTrue(wait_for(lambda: updates[-1] == (BAND, None, "")))
        module.read(BAND, 2)
        time.sleep(0.4)
        self.assertEqual(updates[-1], (BAND, None, ""))

    def test_notifications_for_one_characteristic(self):
        store, module, updates = self.connected()
        module.connect(BAND)
        module.set_notify(BAND, 11, True)
        self.assertTrue(wait_for(lambda: any(u[1] and "(#2)" in u[1]["values"].get(11, "") for u in updates)))
        self.assertEqual(updates[-1][1]["notifying"], {11})
        module.set_notify(BAND, 11, False)
        self.assertTrue(wait_for(lambda: updates[-1][1]["notifying"] == set()))
        count = len(updates)
        time.sleep(0.6)
        self.assertEqual(len(updates), count)

    def test_stopping_the_module_ends_connections(self):
        store, module, updates = self.connected()
        module.connect(BAND)
        module.stop()
        self.assertEqual(updates[-1], (BAND, None, "BLE scanning was switched off"))

    def test_expiry_spares_devices_that_were_connected(self):
        store, module = self.module("once", expiry=0.6)
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 3))
        module.connect(BAND)
        self.assertTrue(wait_for(lambda: [d.ip for d in store.snapshot()] == [BAND]))
        time.sleep(0.5)
        self.assertEqual([d.ip for d in store.snapshot()], [BAND])

    def test_nameless_devices_are_ignored_unless_asked_for(self):
        store, module = self.module(anonymous=False)
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 2))
        time.sleep(0.5)
        # The nameless iBeacon is listed, the nameless Find My item is not.
        self.assertEqual([d.ip for d in store.snapshot()], [BAND, OTHER])
        module.set_anonymous(True)
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 3))
        module.set_anonymous(False)
        self.assertEqual([d.ip for d in store.snapshot()], [BAND, OTHER])
        time.sleep(0.5)
        self.assertEqual([d.ip for d in store.snapshot()], [BAND, OTHER])

    def test_stop_and_restart(self):
        store, module = self.module()
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 3))
        module.stop()
        store.remove_source("BLE")
        time.sleep(0.5)
        self.assertEqual(store.snapshot(), [])
        with self.assertRaises(ble.GattError):
            module.connect(BAND)
        module.start()
        self.assertTrue(wait_for(lambda: len(store.snapshot()) == 3))

    @unittest.skipUnless(sys.platform == "darwin", "macOS permission failure")
    def test_worker_killed_for_missing_permission(self):
        store, module = self.module("abort")
        self.assertTrue(wait_for(lambda: module.error))
        self.assertIn("allow Bluetooth", module.error)
        self.assertEqual(store.snapshot(), [])
        with self.assertRaises(ble.GattError):
            module.connect(BAND)


if __name__ == "__main__":
    unittest.main()
