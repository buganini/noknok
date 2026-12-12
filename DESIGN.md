# noknok — Local Network Service Scanner: Design

Status: draft (phase 1 in progress)　Date: 2026-12-12

## 1. Goals

Find devices on the local network and the services they announce, and present them in a GUI:

- Left: a table of discovered devices
- Right: details of the selected device (addresses, names, services and attributes reported by each protocol)
- ONVIF devices: enter a username and password to obtain the RTSP stream URLs

Non-goals (v1): port scanning, vulnerability scanning, packet capture, scanning across subnets.

## 2. Technology

| Item | Choice | Notes |
|---|---|---|
| GUI | PUI (`QPUIQ` 1.12) + PySide6 | `from PUI.PySide6 import *` |
| DNS-SD / mDNS | `zeroconf` | Mature, cross-platform; bundles `ifaddr` for interface enumeration |
| WS-Discovery | Hand-written (stdlib `socket` + `xml.etree`) | Small protocol, no dependency |
| SSDP / UPnP | Hand-written | Same |
| CoAP | Hand-written (stdlib `socket`) | Only GET, option encoding and Block2 are needed |
| ONVIF SOAP | Hand-written (`urllib` + `hashlib`) | Four calls only; zeep is not worth pulling in |
| Environment | `uv` venv, `requirements.txt` | |

## 3. Discovery protocols

### 3.1 Implemented in v1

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

**Auxiliary: ARP table**
- Parse the system's `arp -an` to fill in MAC addresses (reads the cache only; sends no ARP)

### 3.2 Other standard / common discovery protocols (candidates, not in v1)

| Protocol | Transport | Purpose | Assessment |
|---|---|---|---|
| NetBIOS Name Service (NBNS) | UDP 137 broadcast / node status | Windows / Samba host names, workgroups | Obsolete; current Windows and NAS devices are covered by WS-Discovery and mDNS. Not planned |
| LLMNR (RFC 4795) | 224.0.0.252:5355 | Windows name resolution | Resolves names only, cannot enumerate; low value |
| SLP (RFC 2608) | 239.255.255.253:427 | Old printers, VMware ESXi | Easy, few devices |
| NAT-PMP / PCP (RFC 6886 / 6887) | UDP 5351 → gateway | Find the gateway and its external IP | Easy, gateway only |
| ICMPv6 all-nodes ping | ff02::1 | List all IPv6 neighbours | Needs a raw socket or shelling out to `ping6` |
| ARP sweep / ICMP ping sweep | L2 / L3 | Find hosts that announce nothing | Active scan, needs privileges; could be an option |
| LLDP / CDP | L2 | Switches, APs, IP phones | Needs pcap / root; expensive |
| DHCP (passive) | UDP 67/68 | Host names, vendor class | Needs root to bind port 68 |
| BACnet Who-Is | UDP 47808 broadcast | Building automation | Only relevant on industrial sites |
| KNXnet/IP Search | 224.0.23.12:3671 | Building automation | Same |
| EtherNet/IP ListIdentity | UDP 44818 broadcast | PLCs | Same |
| PROFINET DCP | L2 | PLCs | Needs a raw socket |

Vendor-specific (non-standard but common in practice): MikroTik MNDP (UDP 5678), Ubiquiti (UDP 10001), TP-Link Kasa (UDP 9999), Yeelight (239.255.255.250:1982), Hikvision SADP, Dahua DHDiscover (UDP 37810).

Each protocol is an independent discovery module (see §5), so adding one later does not affect the rest.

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
- Result: one row per profile — name, encoding / resolution, RTSP URL (selectable), "Copy", "Copy with credentials"
- Errors (authentication failure, timeout, SOAP fault) are shown in the block itself

Credential handling:
- Kept in memory only by default, per device (endpoint UUID); gone when the program exits
- The RTSP URL returned by the device contains no credentials; only "Copy with credentials" builds `rtsp://user:pass@host/...`, with the credentials URL-encoded
- Never written to logs
- Persistence (system keychain): see §8

## 5. Architecture

```
noknok/
  main.py            entry point
  gui.py             PUI Application / views
  store.py           device data model and merge logic
  discovery/
    base.py          Discovery interface: start() / rescan() / stop()
    dnssd.py
    wsd.py
    ssdp.py
    coap.py
    arp.py
  onvif.py           SOAP client (§4)
  requirements.txt
```

### Data model

```
Device
  keys        merge keys: every IP, host name and endpoint UUID
  addresses   IPv4 / IPv6
  hostnames
  mac
  names       names reported by each source, with a priority; the best one is displayed
  services    {(source, id): Service}
  first_seen / last_seen

Service
  source      "DNS-SD" | "WS-Discovery" | "SSDP" | "CoAP"
  name, type, port, url
  details     ordered key/value pairs (TXT attributes, scopes, UPnP description, CoAP resources, …)
```

Device merging: a new record joins an existing device when any of its keys (IP / host name / UUID) matches; if it matches several devices, they are merged into one. This puts the IPv4 address, the IPv6 addresses and the reports of several protocols for one machine on a single row.

### Threading

- Each discovery module runs in the background (zeroconf has its own threads; WSD / SSDP / CoAP get one send/receive thread each; HTTP fetches use a small thread pool)
- All of them write into a shared, locked `Store`
- A notifier thread coalesces `Store` changes and bumps `state.rev` at most about every 300 ms, which triggers a PUI redraw. This avoids redraw storms during the initial burst of responses
- ONVIF queries also run in the background and write their results back into state

## 6. GUI

```
┌──────────────────────────────────────────────────────────────────────┐
│ [Rescan]  [Filter: ____________]                          12 devices │
├───────────────────────────────────┬──────────────────────────────────┤
│ IP            Name     MAC  Proto  #│ Living-Room-Cam                  │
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

- `Window` > `VBox`: a toolbar `HBox` (`Button`, `TextField`, `Label`) and a `Splitter`
- Left: `Table` with a custom `BaseTableAdapter`; `clicked(row, col)` sets `state.selected`
  - PUI's `Table` has no whole-row selection option, and an adapter refresh resets the model and drops the selection. The app subclasses `Table`, sets `SelectRows` in `update()` and restores the selected row from `state.selected`. This could move into PUI itself later
  - Sorted numerically by IP; the filter matches IP / name / MAC / service type
- Right: `Scroll` > `VBox`
  - The header and each protocol block are `Html(selectable=True)` key/value tables with clickable links
  - The ONVIF block uses real widgets (`TextField`, `MaskedField`, `Button`)

"Rescan": re-send the WSD / SSDP / CoAP probes and re-read the ARP table. DNS-SD listens continuously and needs no restart. The existing list is not cleared (`last_seen` tells old from new).

## 7. Phases

1. **Skeleton**: Store, merge logic, GUI layout, DNS-SD
2. **WS-Discovery + SSDP + CoAP + ARP**
3. **ONVIF**: credential input, RTSP URLs
4. (Later) candidates from §3.2, export, persistence

## 8. Open questions

1. Persist ONVIF credentials in the system keychain? Currently planned as memory-only
2. Add active host discovery (ping / ARP sweep) to find devices that announce nothing? Currently not planned
3. Whole-row selection in `Table`: keep the subclass in the app, or add it to PUI?
