# noknok

<img src="resources/icon.png" width="128" alt="noknok icon">

A local network service scanner with a GUI. Devices found on the network are
listed in a table on the left; clicking one shows everything known about it on
the right.

## Supported discovery protocols

Each protocol has a checkbox at the top of the window. Only checked protocols
scan; toggling one rescans, and unchecking one removes its results. "Rescan"
queries again and keeps the list; "Clear" empties it and scans afresh.

| Protocol | Finds | How | Shown |
|---|---|---|---|
| **DNS-SD / mDNS** | AirPlay, printers, Chromecast, HomeKit, SSH/SMB hosts, … | Browses `_services._dns-sd._udp.local.`, then every service type found | Instance, type, host, port, TXT records |
| **WS-Discovery** | ONVIF cameras, Windows hosts, WSD printers and scanners | SOAP `Probe` to 239.255.255.250:3702, `Resolve` when no address is given | Endpoint, types, scopes, XAddrs |
| **SSDP / UPnP** | Routers, TVs, media renderers, DIAL devices | `M-SEARCH ssdp:all` to 239.255.255.250:1900 | Server, search targets, description URL |
| **CoAP** | IoT devices | `GET /.well-known/core` to 224.0.1.187:5683 | One row per resource with its attributes |
| **Bluetooth LE** | Wearables, sensors, beacons, anything advertising. Devices that advertise no name are shown only with "Anonymous BLE" checked (off by default; a display filter, they are scanned either way); iBeacons are always shown | Passive advertisement scan through [bleak](https://github.com/hbldh/bleak) | Address, local name, RSSI, manufacturer data, service UUIDs and service data |

The Protocols column shows how a device was found and, in parentheses, the
application protocols it announced, for example
`DNS-SD, WS-Discovery (IPP, ONVIF)`. Only what the device itself announced is
listed (a DNS-SD service type, a WS-Discovery type, a UPnP device or service
type, an iBeacon or Mesh advertisement); nothing is guessed from ports.

Results from different protocols are merged into one device when they share an
address, host name or UUID.

MAC addresses are read from the operating system's ARP cache (`arp -an`). This
is not a discovery protocol and sends nothing: it only annotates devices that
were already found.

## Protocol-specific handling

Beyond listing what a protocol announces, noknok does extra work for these:

| Protocol | Extra handling |
|---|---|
| **ONVIF** (found through WS-Discovery) | Name and hardware model are taken from the `onvif://` scopes. Enter a user name and password in the details pane to get the **RTSP URL of every media profile**, with encoding and resolution. |
| **WS-Discovery (DPWS)** | For non-ONVIF devices the metadata is fetched (WS-Transfer `Get`) to show friendly name, manufacturer, model and serial number. |
| **UPnP** | The device description XML is fetched to show friendly name, manufacturer, model, serial number, device and service types, and the presentation URL (with an "Open in browser" button). |
| **CoAP** | Large resource lists are fetched block by block (Block2), and the CoRE link format is parsed. |
| **DNS-SD** | `_http` / `_https` services get an "Open in browser" button. |
| **Bluetooth LE** | **iBeacon** frames are recognised and decoded: proximity UUID, major, minor and measured power. **Find My** frames (AirTags and other Find My accessories) are recognised, with whether the item is near its owner or separated from it; other Apple messages in an advertisement (Handoff, Nearby Info, AirDrop, …) are named. **Bluetooth Mesh** nodes are recognised through the Mesh Provisioning (unprovisioned device: device UUID, OOB info) and Mesh Proxy (provisioned node: network ID or node identity) services. "Connect" opens a GATT connection and lists the device's **services, characteristics and descriptors** with standard names, handles and properties. Each characteristic then has its own buttons: "Read" for a readable one, "Enable notifications" / "Disable notifications" for one that notifies or indicates. Values are shown as hex, with the text when printable; nothing is read or subscribed to until its button is pressed. |

### ONVIF details

- WS-Security `PasswordDigest` authentication, with HTTP Digest as a fallback
- The device clock is read first so that authentication works on cameras whose
  clock is wrong
- Works with devices that only offer `GetServices` instead of `GetCapabilities`
- Credentials are kept in memory only, per device, and are gone when the
  program exits
- URLs are shown without credentials unless "Show credentials in the URLs" is
  checked, which gives `rtsp://user:password@host/...`
- Requests are only ever sent to the address the camera was discovered at,
  whatever address the camera reports for itself

## Install and run

Python 3.11 to 3.15. The lower bound comes from zeroconf (and from pyobjc,
which bleak needs on macOS), the upper bound from PySide6.

```bash
pip install -r requirements.txt
```

```bash
python main.py
```

## Packaging

```bash
pip install pyinstaller
```

```bash
python build-tools/build-package.py
```

Builds for the platform it runs on, with PyInstaller:

| Platform | Result |
|---|---|
| macOS | `dist/noknok.app` and `noknok-v<version>-macos-<arch>.dmg` (needs `brew install create-dmg`). Asks for a codesign identity; with one, the app is signed, and the dmg signed and notarized |
| Windows | `dist/noknok/` and `noknok-v<version>-windows-<arch>.zip` |
| Linux | `dist/noknok/` and `dist/noknok-v<version>-x86_64.AppImage` (x86_64 only; needs `file`, `readelf`, `patchelf` and `ldd`: `sudo apt install file binutils patchelf`; downloads sharun, uruntime and DwarFS once, pinned by checksum). sharun bundles glibc, so the AppImage does not depend on the build machine's glibc version |

`--no-sign` skips signing without asking, `--sign IDENTITY` signs without
asking, `--no-archive` stops after PyInstaller. The version comes from
`VERSION` in `main.py`. Only the macOS build has been run so far.

The icon is drawn by `build-tools/make-icon.py`, which writes
`resources/icon.png`, `icon.ico` and `icon.icns`; the results are committed, so
it only needs running after the drawing changes. `build-tools/preview-icon.py`
lays the icon out at the sizes it is used at.

## Limitations

- WS-Discovery, SSDP and CoAP probe over IPv4 only
- Only devices that answer a discovery protocol are listed; there is no ping
  sweep or port scan
- URLs announced by a device are followed only when they point back at the
  device that announced them
- ONVIF and CoAP have been tested against simulated devices, not yet against
  real hardware
- BLE devices are not merged with IP devices, and are dropped when they have
  not advertised for 60 seconds (many rotate their address)
- Mesh nodes are only seen when they advertise the Provisioning or Proxy
  service; relay-only nodes use an advertising type that scan APIs do not
  pass on
- On macOS, BLE addresses are per-host UUIDs rather than MAC addresses, and
  the application noknok is started from (the terminal, for example) needs
  Bluetooth permission
- No further discovery protocols are planned: they could not be tested
  against real devices
- Nothing is saved or exported; every launch starts empty

See [DESIGN.md](DESIGN.md) for the design.

## Tests

```bash
python tests/test_discovery.py
```

```bash
python tests/test_onvif.py
```

```bash
python tests/test_ble.py
```

The discovery tests start fake devices on this machine and talk to them over
real multicast sockets, so they need a network interface with an IPv4 address.
