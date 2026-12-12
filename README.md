# noknok

A local network service scanner with a GUI. Devices found on the network are
listed in a table on the left; clicking one shows everything known about it on
the right.

Built with [PUI](https://github.com/buganini/PUI) on PySide6.

## Supported discovery protocols

Each protocol has a checkbox at the top of the window. Only checked protocols
scan; toggling one rescans, and unchecking one removes its results.

| Protocol | Finds | How | Shown |
|---|---|---|---|
| **DNS-SD / mDNS** | AirPlay, printers, Chromecast, HomeKit, SSH/SMB hosts, … | Browses `_services._dns-sd._udp.local.`, then every service type found | Instance, type, host, port, TXT records |
| **WS-Discovery** | ONVIF cameras, Windows hosts, WSD printers and scanners | SOAP `Probe` to 239.255.255.250:3702, `Resolve` when no address is given | Endpoint, types, scopes, XAddrs |
| **SSDP / UPnP** | Routers, TVs, media renderers, DIAL devices | `M-SEARCH ssdp:all` to 239.255.255.250:1900 | Server, search targets, description URL |
| **CoAP** | IoT devices | `GET /.well-known/core` to 224.0.1.187:5683 | One row per resource with its attributes |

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

Python 3.10 or newer.

```bash
pip install -r requirements.txt
```

```bash
python main.py
```

## Limitations

- WS-Discovery, SSDP and CoAP probe over IPv4 only
- Only devices that answer a discovery protocol are listed; there is no ping
  sweep or port scan
- URLs announced by a device are followed only when they point back at the
  device that announced them
- ONVIF and CoAP have been tested against simulated devices, not yet against
  real hardware

## Planned

- Bluetooth LE scanning, with on-demand listing of GATT services and
  characteristics

See [DESIGN.md](DESIGN.md) for the design and the roadmap.

## Tests

```bash
python tests/test_discovery.py
```

```bash
python tests/test_onvif.py
```

The discovery tests start fake devices on this machine and talk to them over
real multicast sockets, so they need a network interface with an IPv4 address.
