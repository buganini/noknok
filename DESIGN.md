# noknok — Local Network Service Scanner: Design

Status: phases 1 to 4 done　Date: 2026-12-12

## 1. Goals

Find devices on the local network and the services they announce, and present them in a GUI:

- Left: a table of discovered devices
- Right: details of the selected device (addresses, names, services and attributes reported by each protocol)
- ONVIF devices: enter a username and password to obtain the RTSP stream URLs
- A row of checkboxes chooses which protocols are scanned

Non-goals (v1): port scanning, vulnerability scanning, packet capture, scanning across subnets.

## 2. Technology

| Item | Choice | Notes |
|---|---|---|
| GUI | PUI (`QPUIQ` 1.13) + PySide6 | `from PUI.PySide6 import *`; 1.13 adds `Table(selection=...)` |
| DNS-SD / mDNS | `zeroconf` | Mature, cross-platform; bundles `ifaddr` for interface enumeration |
| WS-Discovery | Hand-written (stdlib `socket` + `xml.etree`) | Small protocol, no dependency |
| SSDP / UPnP | Hand-written | Same |
| CoAP | Hand-written (stdlib `socket`) | Only GET, option encoding and Block2 are needed |
| BLE | `bleak` | Cross-platform BLE scanning; asyncio, run on its own thread |
| ONVIF SOAP | Hand-written (`urllib` + `hashlib`) | Four calls only; zeep is not worth pulling in |
| Environment | `uv` venv, `requirements.txt` | |

## 3. Discovery protocols

### 3.1 Implemented

**DNS-SD over mDNS** (RFC 6762 / 6763, 224.0.0.251:5353, ff02::fb)
- Browse `_services._dns-sd._udp.local.` to enumerate every service type on the link, then browse each type
- Resolve each instance: host name, IPv4/IPv6 addresses, port, TXT attributes
- Listens continuously; services appearing and disappearing are reflected live
- Covers AirPlay, Chromecast, HomeKit (`_hap._tcp`), Matter (`_matter._tcp` / `_matterc._udp`), IPP printers, SMB, SSH, Home Assistant, … These are all built on DNS-SD and need no individual support

**WS-Discovery** (OASIS, 239.255.255.250:3702, ff02::c)
- Send a multicast `Probe` on every interface and collect the unicast `ProbeMatches`
- Yields: endpoint UUID, Types, Scopes, XAddrs, MetadataVersion
- Send `Resolve` for matches that carry no XAddrs
- Best-effort WS-Transfer `Get` on the XAddrs for FriendlyName / Manufacturer / Model (Windows hosts and WSD printers answer; ONVIF cameras usually do not, so their name and hardware come from the `onvif://www.onvif.org/name/…` and `hardware/…` scopes)
- Types containing `NetworkVideoTransmitter`, or scopes containing `onvif://`, mark the device as ONVIF

**SSDP / UPnP** (239.255.255.250:1900)
- Send `M-SEARCH ssdp:all`; collect `ST` / `USN` / `SERVER` / `LOCATION` from the responses
- Fetch the device description XML at `LOCATION`: friendlyName, manufacturer, modelName, serviceList
- Covers routers (IGD), DLNA, Sonos, smart TVs, DIAL

**CoAP resource discovery** (RFC 7252 / 6690, 224.0.1.187:5683, ff02::fd)
- Send a NON `GET /.well-known/core` to the All CoAP Nodes group
- The response is CoRE Link Format: each resource's path and attributes (`rt`, `if`, `ct`, `title`, `obs`)
- Large responses are continued over unicast with Block2 (RFC 7959)
- Multicast responses are randomly delayed by the spec (default leisure about 5 s), so the listen window is longer than for WSD / SSDP
- Plain CoAP on 5683 only; CoAPS (DTLS, 5684) is out of scope

**BLE advertisements** (Bluetooth Low Energy, via `bleak`)
- Passive/active scan with `BleakScanner`; each advertisement updates the device it came from
- Yields: address, local name, RSSI, TX power, service UUIDs, service data, manufacturer data (company ID resolved to a name where known)
- Scanning itself never connects. GATT is read on demand, one device at a time (below)
- BLE devices have no IP, so they are keyed by their BLE address and do not merge with IP devices. On macOS CoreBluetooth hides the real MAC and gives a per-host UUID instead; that UUID is the key there
- Many devices rotate random addresses, so BLE entries expire when not seen for about 60 s; without this the list only grows
- RSSI changes on every advertisement; updates go through the same redraw throttle as everything else
- Runs continuously while enabled, like DNS-SD; "Rescan" restarts the scanner

When the machine has no usable Bluetooth (no adapter, Bluetooth switched off, or bleak missing) the BLE checkbox is shown unchecked and disabled, with no error line; a missing macOS permission is not treated this way, since it can be fixed, and keeps its message.

While BLE is on, an "Anonymous BLE" checkbox (off by default) appears after it. Unless it is checked, devices that have never advertised a name are hidden: they are most of what a scan sees and are rarely what one is looking for. It is a display filter: those devices are scanned and kept like any other, so checking the box shows them at once, with their real first-seen time, and they do not count towards the device total while hidden. iBeacons are shown regardless, named or not; Find My items and Mesh nodes follow the checkbox like any other device.

Recognised advertisement kinds (shown as the service type instead of "BLE"):
- iBeacon: Apple manufacturer data starting `02 15`; proximity UUID, major, minor, measured power
- Find My: an Apple manufacturer message of type 0x12, sent by AirTags and other Find My accessories. A short payload means the owner's device is around, the long one (with a rotating public key) that the item is separated from it. The frame does not say what kind of item it is, so it is not called an AirTag
- Other Apple messages (Handoff, Nearby Info, AirDrop, Proximity Pairing, …) are named in an "Apple" row but do not change the kind
- Bluetooth Mesh: service 0x1827 (unprovisioned device; device UUID and OOB info from the service data) or 0x1828 (provisioned node with a proxy; network ID or node identity). Mesh's own advertising bearer (AD types 0x29–0x2B) is not exposed by scan APIs, so relay-only nodes are not recognised

Bluetooth is used only by a worker process (`discovery/ble_worker.py`, JSON lines over stdin / stdout). On macOS a process without Bluetooth permission is killed by the system the moment it touches CoreBluetooth; in a separate process that ends the scan with a message instead of taking the GUI down.

GATT services and characteristics:
- On demand only: a "Connect" button in the details pane of a BLE device. Connecting to every advertiser automatically would be slow and intrusive, and many devices refuse connections or allow only one at a time
- Connect with `BleakClient` using the `BLEDevice` kept from the scan (required on macOS, where there is no address to connect to), with a timeout of about 10 s, and stay connected until "Disconnect" (or until the device drops the connection, or BLE is switched off)
- Lists every service, its characteristics and their descriptors: UUID, the standard name where the UUID is a known one (`bleak.uuids`), handle, and the characteristic properties
- Connecting only enumerates. Each characteristic has its own buttons, shown while connected: "Read" when it has the read property, "Enable notifications" / "Disable notifications" (nRF Connect's wording) when it has notify or indicate. Nothing is read or subscribed to until its button is pressed; a protected characteristic may make the system ask to pair
- Values are shown under the characteristic as hex, plus the text when it is printable UTF-8; a notified value replaces the previous one and carries a running count; a failed read shows the error in the value's place
- Subscribing writes the characteristic's CCCD, the only write noknok ever makes
- The listing is rows of PUI widgets rather than a `Tree`, because tree nodes cannot hold buttons
- A device usually stops advertising while connected, and may not resume at once. A device that has been connected is therefore exempt from the 60 s expiry

**Auxiliary: ARP table**
- Parse the system's `arp -an` to fill in MAC addresses (reads the cache only; sends no ARP)
- Not a protocol of its own: no checkbox, always on

Notes on the current implementation of the three probing protocols (WS-Discovery, SSDP, CoAP):
- IPv4 only: the probes go to the IPv4 groups from every non-loopback IPv4 interface. The IPv6 groups (ff02::c, ff02::fd) are not probed yet
- URLs taken from a response (WSD XAddrs, SSDP `LOCATION`, presentation URLs) are fetched or offered only when their host is the address the response came from, with no redirects, a timeout and a size cap. A device cannot make noknok send requests to another host
- XML with a DTD is refused

### 3.2 Out of scope

No further discovery protocols are planned. Anything else (SLP, NAT-PMP, LLMNR, NetBIOS, vendor protocols such as SADP or MNDP, building-automation and industrial protocols, LLDP, sweeps) would have to be written without a device to test it against, and untested discovery code is not worth shipping.

Nothing is persisted or exported either: credentials, the checkbox states and scan results all live in memory and are gone when the program exits.

## 4. ONVIF: credentials → RTSP URL

Precondition: WS-Discovery has produced the device service XAddr (e.g. `http://192.168.1.20/onvif/device_service`).

Flow:

1. `GetSystemDateAndTime` (unauthenticated) → compute the offset between the device clock and the local clock. Device clocks are often wrong, and authentication fails without this correction
2. `GetCapabilities` (falling back to `GetServices`) → the Media service XAddr; record Media2 as well when present
3. `GetProfiles` → each profile's token, name, encoding and resolution
4. `GetStreamUri` per profile (`RTP-Unicast` / `RTSP`) → the RTSP URL

Authentication:
- WS-Security UsernameToken by default, PasswordDigest = `Base64(SHA1(nonce + created + password))`, with `created` adjusted by the offset from step 1
- On HTTP 401, retry with HTTP Digest (some devices accept only that)

GUI (a block in the details pane, shown only for ONVIF devices):
- Username `TextField`, password `MaskedField`, a "Get streams" button
- Result: one row per profile — name, encoding / resolution, RTSP URL (selectable). A "Show credentials in the URLs" checkbox, off by default, switches every URL to the form with credentials (PUI has no clipboard API, so the URL is copied by selecting it)
- Errors (authentication failure, timeout, SOAP fault) are shown in the block itself

Credential handling:
- Kept in memory only, per device (endpoint UUID); gone when the program exits
- The RTSP URL returned by the device contains no credentials; only "Show credentials in the URLs" builds `rtsp://user:pass@host/...`, with the credentials URL-encoded
- Never written to logs

Implementation notes:
- Service and stream URLs reported by the device get their host replaced by the address the device was discovered at: requests carry credentials, so they never go anywhere else, and cameras that report a wrong or internal address still work
- The device clock is read first (`GetSystemDateAndTime`, unauthenticated) and its offset applied to the WS-Security timestamp
- On HTTP 401 the request is retried with HTTP Digest authentication
- A profile whose `GetStreamUri` fails is listed with the error; the others are still shown

## 5. Architecture

```
noknok/
  main.py            entry point
  gui.py             PUI Application / views
  store.py           device data model and merge logic
  discovery/
    base.py          Discovery interface: start() / rescan() / stop(); restartable; `default_enabled`
    prober.py        shared base for multicast probe / unicast answer protocols
    net.py           interface list, guarded HTTP fetch and XML parsing
    dnssd.py
    wsd.py
    ssdp.py
    coap.py
    ble.py
    arp.py
  onvif.py           SOAP client (§4)
  requirements.txt
  tests/             parsers, store, and end-to-end runs against fake devices on this host
```

### Data model

```
Device
  keys        merge keys: every IP, host name, endpoint UUID and BLE address
  addresses   IPv4 / IPv6
  hostnames
  mac
  names       names reported by each source, with a priority; the best one is displayed
  services    {(source, id): Service}
  first_seen / last_seen

Service
  source      "DNS-SD" | "WS-Discovery" | "SSDP" | "CoAP" | "BLE"
  name, type, port, url
  details     ordered key/value pairs (TXT attributes, scopes, UPnP description, CoAP resources, BLE advertisement fields, …)
```

Device merging: a new record joins an existing device when any of its keys (IP / host name / UUID) matches; if it matches several devices, they are merged into one. This puts the IPv4 address, the IPv6 addresses and the reports of several protocols for one machine on a single row.

### Threading

- Each discovery module runs in the background (zeroconf has its own threads; WSD / SSDP / CoAP get one send/receive thread each; BLE runs an asyncio loop on its own thread; HTTP fetches use a small thread pool)
- All of them write into a shared, locked `Store`
- A notifier thread coalesces `Store` changes and bumps `state.rev` at most about every 300 ms, which triggers a PUI redraw. This avoids redraw storms during the initial burst of responses
- ONVIF queries also run in the background and write their results back into state

## 6. GUI

```
┌──────────────────────────────────────────────────────────────────────┐
│ [x] DNS-SD  [x] WS-Discovery  [x] SSDP  [x] CoAP  [x] BLE            │
│ [Clear] [Rescan]  [Filter: ____________]                  12 devices │
├───────────────────────────────────┬──────────────────────────────────┤
│ Address       Name     MAC  Proto  #│ Living-Room-Cam                  │
│ 192.168.1.1   router   …   SSDP   3│ 192.168.1.20 · fe80::… · MAC     │
│ 192.168.1.20  Cam      …   WSD    1│                                  │
│ 192.168.1.31  printer  …   DNS-SD 4│ ── ONVIF ──                      │
│ …                                  │ User [____] Pass [____] [Get]    │
│                                    │ main  H.264 1920x1080  rtsp://…  │
│                                    │                                  │
│                                    │ ── WS-Discovery ──               │
│                                    │ Types / Scopes / XAddrs …        │
│                                    │ ── DNS-SD ──                     │
│                                    │ _http._tcp :80  TXT …            │
└───────────────────────────────────┴──────────────────────────────────┘
```

PUI mapping:

- `Window` > `VBox`: a protocol row, a toolbar `HBox` (`Button`, `TextField`, `Label`) and a `Splitter`
- Protocol row: one `Checkbox` per discovery module, generated from the module list, each bound to its own state flag
  - Initial value is the module's `default_enabled`: on for every module
  - Only enabled modules run. Turning one off stops it and removes its services from the list; a device left with no services disappears
  - Turning one on starts it. Any toggle then triggers a rescan of every enabled module, the same as pressing "Rescan"
  - Not persisted: every launch starts from the defaults
- Left: `Table(adapter, selection=state("selected"))` with a custom `BaseTableAdapter` whose `rowKey(row)` is the device id, so the selection follows a device as rows are added and re-sorted (PUI 1.13)
  - The first column is the device's best address: its IP, or the BLE address for BLE-only devices, which sort after the IP devices
  - Sorted numerically by IP; the filter matches address / name / MAC / service type
- Right: `Scroll` > `VBox`
  - Built from PUI widgets only, no hand-written HTML: bold `Label` headings, and a `Grid` of key / value `Label`s per block (values are selectable)
  - Service URLs get an "Open in browser" `Button`
  - The ONVIF block adds `TextField`, `MaskedField` and `Button`
  - The BLE block shows the advertisement fields and a "Connect" `Button`; once connected, services, characteristics (each with its own Read / notification buttons) and descriptors are listed as rows

The Protocols column is `sources (application protocols)`, e.g. `DNS-SD, WS-Discovery (IPP, ONVIF)`. Application protocols come from `discovery/apps.py`, which maps announced types (DNS-SD service types, WSD types, UPnP device / service types) to names; ONVIF, iBeacon and Mesh are set by their modules. Types without a mapping add nothing.

"Rescan": for every enabled module, re-send the WSD / SSDP / CoAP probes, restart the DNS-SD browsers and the BLE scanner, and re-read the ARP table. The existing list is not cleared (`last_seen` tells old from new).

"Clear": stop and start every enabled module, dropping its results in between. Restarting (rather than only emptying the store) also resets what each module remembers having reported, so devices that are still present show up again.

## 7. Phases

1. **Skeleton**: Store, merge logic, GUI layout, DNS-SD
2. **Protocol checkboxes + WS-Discovery + SSDP + CoAP + ARP**
3. **ONVIF**: credential input, RTSP URLs
4. **BLE**: advertisement scan, then on-demand GATT service / characteristic listing

## 8. Open questions

1. Turning a protocol off removes its results from the list. The alternative is to keep them and only stop scanning
