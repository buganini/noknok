"""PUI views: device table on the left, details of the selected device on the right."""
from __future__ import annotations

import logging
import os
import sys
import queue
import subprocess
import threading
import time

from PUI.PySide6 import *

import discovery
import hostenv
import onvif
from discovery.arp import read_arp
from store import Device, Store

log = logging.getLogger(__name__)

COLUMNS = ["Address", "Name", "MAC", "Protocols", "Services"]
REDRAW_INTERVAL = 0.3
ARP_INTERVAL = 5
ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "icon.png")


class DeviceAdapter(BaseTableAdapter):
    """Feeds the visible device list to the table; rows are keyed by device id."""

    rowHeader = None

    def __init__(self):
        self.devices: list[Device] = []
        # A selected device that was merged into another keeps its old id as
        # the row key, so the selection binding still finds it.
        self.alias: tuple[int, int] | None = None

    def rowKey(self, row):
        dev_id = self.devices[row].id
        if self.alias and self.alias[1] == dev_id:
            return self.alias[0]
        return dev_id

    def data(self, row, col):
        dev = self.devices[row]
        if col == 0:
            return dev.ip
        if col == 1:
            return dev.name
        if col == 2:
            return dev.mac
        if col == 3:
            return dev.protocols
        return len(dev.services)

    def columnHeader(self, col):
        return COLUMNS[col]

    def rowCount(self):
        return len(self.devices)

    def columnCount(self):
        return len(COLUMNS)


def _matches(dev: Device, needle: str) -> bool:
    if not needle:
        return True
    hay = [dev.name, dev.mac, *dev.addresses, *dev.hostnames]
    for svc in dev.services.values():
        hay += [svc.name, svc.type, svc.source, *svc.apps]
    return any(needle in h.lower() for h in hay if h)


def _clock(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


def _multi(key: str, values) -> list[tuple[str, str]]:
    """One row per value, the key shown on the first only."""
    return [(key if i == 0 else "", value) for i, value in enumerate(values)]


def open_url(url):
    if hostenv.in_appimage():
        # The host's xdg-open, with the host's environment rather than the bundled libraries.
        if url.startswith(("http://", "https://")):
            try:
                subprocess.Popen(["xdg-open", url], env=hostenv.external_process_environment(),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as error:
                log.warning("Could not open %s: %s", url, error)
        return
    OpenURL(url)


def fields(rows, url=""):
    """Two-column key / value list; values can be selected and copied.

    `url` adds a last row with the URL and a button that opens it.
    """
    with Grid(gap=4):
        for r, (key, value) in enumerate(rows):
            Label(key).grid(row=r, column=0)
            Label(value, selectable=True).grid(row=r, column=1)
        if url:
            Label("URL").grid(row=len(rows), column=0)
            with HBox().grid(row=len(rows), column=1):
                Label(url, selectable=True)
                Button("Open in browser").click(lambda e: open_url(url))
                Spacer()


class OnvifSession:
    """Credentials and results for one ONVIF device. Kept in memory only."""

    def __init__(self):
        self.state = State()
        self.state.user = ""
        self.state.user_live = ""
        self.state.password = ""
        self.state.password_live = ""
        self.state.busy = False
        self.state.error = ""
        self.state.show_credentials = False
        self.state.rev = 0
        self.profiles: list[onvif.Profile] = []
        self.used: tuple[str, str] = ("", "")   # credentials the profiles were fetched with

    def fetch(self, device_url: str):
        state = self.state
        if state.busy:
            return
        user, password = state.user_live, state.password_live
        state.busy, state.error = True, ""

        def work():
            try:
                self.profiles = onvif.get_streams(device_url, user, password)
                self.used = (user, password)
            except onvif.OnvifError as error:
                self.profiles = []
                state.error = str(error)
            except Exception:
                log.exception("ONVIF query failed")
                self.profiles = []
                state.error = "Unexpected error while talking to the device"
            finally:
                state.busy = False
                state.rev += 1

        threading.Thread(target=work, daemon=True).start()


def onvif_panel(session: OnvifSession, endpoint: str, device_url: str):
    """User name / password in, RTSP stream URLs out."""
    state = session.state
    state.rev  # redraw when a query finishes

    def fetch(e):
        session.fetch(device_url)

    Label("Streams").style(fontWeight=FontWeight.Bold)
    with HBox():
        TextField(state("user"), state("user_live"), placeholder="User name").id(endpoint).submit(fetch)
        MaskedField(state("password"), state("password_live"), placeholder="Password").id(endpoint).submit(fetch)
        Button("Get streams", disabled=state.busy).click(fetch)
    if state.busy:
        Label("Contacting the device…")
    elif state.error:
        Label(state.error, selectable=True)
    elif session.profiles:
        Checkbox("Show credentials in the URLs", state("show_credentials")).id(endpoint)
        for profile in session.profiles:
            Label(" · ".join(x for x in (profile.name, profile.summary) if x))
            if profile.uri:
                uri = profile.uri
                if state.show_credentials:
                    uri = onvif.with_credentials(uri, *session.used)
                Label(uri, selectable=True)
            else:
                Label(profile.error or "No stream URI", selectable=True)


class GattSession:
    """GATT connection to one BLE device, as shown in the details pane."""

    def __init__(self):
        self.state = State()
        self.state.busy = False
        self.state.error = ""
        self.state.rev = 0
        self.state.connected = False
        self.services: list | None = None   # see discovery.ble_worker.describe; None until connected once
        self.values: dict[int, str] = {}    # characteristic handle -> last value read or notified
        self.notifying: set[int] = set()

    def connect(self, ble, address: str):
        state = self.state
        if state.busy or state.connected:
            return
        state.busy, state.error = True, ""

        def work():
            try:
                self.services = ble.connect(address)
                self.values, self.notifying = {}, set()
                state.connected = True
            except discovery.ble.GattError as error:
                state.error = str(error)
            except Exception:
                log.exception("GATT connection failed")
                state.error = "Unexpected error while connecting"
            finally:
                state.busy = False
                state.rev += 1

        threading.Thread(target=work, daemon=True).start()

    def update(self, update, ended):
        """From the BLE module: values changed, or the connection ended."""
        if update is not None:
            self.values, self.notifying = update["values"], update["notifying"]
        if ended is not None:
            self.notifying = set()
            self.state.connected = False
            self.state.error = ended
        self.state.rev += 1


def gatt_panel(session: GattSession, ble, address: str):
    """Services, characteristics and descriptors; each characteristic is read or subscribed to on its own."""
    state = session.state
    state.rev  # redraw when something arrives
    connected = state.connected
    with HBox():
        if connected:
            Button("Disconnect").click(lambda e: ble.disconnect(address))
        else:
            Button("Connect", disabled=state.busy).click(lambda e: session.connect(ble, address))
        if state.busy:
            Label("Connecting to the device…")
        elif state.error:
            Label(state.error, selectable=True)
        elif connected:
            Label("Connected")
        Spacer()
    if session.services is None:
        return
    if not session.services:
        Label("The device has no GATT services.")
    for service in session.services:
        Label(f"{service['label']}  handle {service['handle']}", selectable=True).style(fontWeight=FontWeight.Bold)
        for ch in service["characteristics"]:
            handle, properties = ch["handle"], ch["properties"]
            with HBox():
                Label(f"    {ch['label']}  [{', '.join(properties)}]  handle {handle}", selectable=True)
                if connected and "read" in properties:
                    Button("Read").id(f"{address}/{handle}/read").click(lambda e, h=handle: ble.read(address, h))
                if connected and {"notify", "indicate"} & set(properties):
                    on = handle in session.notifying
                    (Button("Disable notifications" if on else "Enable notifications")
                     .id(f"{address}/{handle}/notify")
                     .click(lambda e, h=handle, on=on: ble.set_notify(address, h, not on)))
                Spacer()
            if handle in session.values:
                Label(f"        = {session.values[handle]}", selectable=True)
            for descriptor in ch["descriptors"]:
                Label(f"        {descriptor}", selectable=True)


class DeviceDetails(PUIView):
    """Everything known about the selected device, grouped by discovery protocol.

    PUI keeps a nested view's instance (and so its constructor arguments)
    across redraws, so the view is given the application and reads which
    device to show from its state.
    """

    def __init__(self, app):
        super().__init__()
        self.app = app

    def content(self):
        app = self.app
        app.state.rev  # redraw whenever the store changes
        dev = app.store.get(app.state.selected)
        with VBox():
            if dev is None:
                Label("Select a device to see its details.")
                Spacer()
            else:
                device_details(dev, app)


def device_details(dev: Device, app):
    Label(dev.name or dev.ip, selectable=True).style(fontSize=20, fontWeight=FontWeight.Bold)
    rows = _multi("Addresses", dev.sorted_addresses) + _multi("Host names", sorted(dev.hostnames))
    if dev.mac:
        rows.append(("MAC", dev.mac))
    rows.append(("First seen", _clock(dev.first_seen)))
    rows.append(("Last seen", _clock(dev.last_seen)))
    fields(rows)

    source = None
    for svc in sorted(dev.services.values(), key=lambda s: (s.source, s.type, s.name)):
        if svc.source != source:
            source = svc.source
            Divider()
            Label(source).style(fontSize=16, fontWeight=FontWeight.Bold)
        title = svc.type or svc.name
        if svc.port:
            title += f" :{svc.port}"
        Label(title, selectable=True).style(fontWeight=FontWeight.Bold)
        fields(list(svc.details), svc.url)
        session = app._onvif.get(svc.id)
        if svc.extra.get("onvif") and session:
            onvif_panel(session, svc.id, svc.extra["onvif"])
        session = app._gatt.get(svc.id)
        if svc.extra.get("ble") and session:
            gatt_panel(session, app.ble, svc.extra["ble"])
    Spacer()


def window_title(version=""):
    """noknok v1.0 (zeroconf 0.154.1, bleak 3.1.0, PUI 1.13 PySide6)"""
    import PUI
    from importlib import metadata
    parts = []
    for package in ("zeroconf", "bleak"):
        try:
            parts.append(f"{package} {metadata.version(package)}")
        except metadata.PackageNotFoundError:
            pass   # not installed, or a packaged build without its metadata
    parts.append(f"PUI {PUI.__version__} PySide6")
    return f"noknok v{version} ({', '.join(parts)})" if version else "noknok"


class NoknokApp(Application):
    def __init__(self, version=""):
        self.title_text = window_title(version)
        # The application icon is what the macOS Dock shows; a window icon is not.
        # No application title: Qt would append it to the window title on
        # Windows and Linux ("noknok 1.0 - noknok").
        super().__init__(icon=ICON if os.path.exists(ICON) else None)
        self.state = State()
        self.state.rev = 0
        self.state.selected = None
        self.state.filter = ""
        self.state.filter_live = ""

        self._dirty = threading.Event()
        self._quit_event = threading.Event()
        self.store = Store(on_change=self._dirty.set)
        self.adapter = DeviceAdapter()
        self.discoveries = [cls(self.store) for cls in discovery.ALL]

        # Starting and stopping a protocol can block, so it happens on one
        # worker thread, in the order the user asked for it.
        self._onvif: dict[str, OnvifSession] = {}
        self._gatt: dict[str, GattSession] = {}
        self.ble = next((d for d in self.discoveries if isinstance(d, discovery.Ble)), None)
        if self.ble:
            self.ble.on_update = self._gatt_update
        self._tasks: queue.Queue = queue.Queue()
        self._running: list = []
        self._arp_wake = threading.Event()
        self.state.never = False           # what the checkbox of an unavailable protocol shows
        self.state.ble_anonymous = False   # a display filter: nameless BLE devices are scanned either way
        for i, d in enumerate(self.discoveries):
            setattr(self.state, f"enabled{i}", d.default_enabled)
            self.state(f"enabled{i}").change(lambda on, d=d: self._tasks.put((self._set_enabled, d, on)))

    # -- lifecycle ---------------------------------------------------------

    def update(self, prev=None):
        if not self.ui and sys.platform.startswith("linux"):
            # Before any window exists: the identity a desktop matches the
            # window to its launcher (and so to its icon) by.
            from PySide6.QtGui import QGuiApplication, QIcon
            from PySide6.QtWidgets import QApplication
            from linux_desktop import DESKTOP_ID, register_linux_desktop
            QGuiApplication.setApplicationName(DESKTOP_ID)
            QGuiApplication.setDesktopFileName(DESKTOP_ID)
            if os.path.exists(ICON):
                try:
                    register_linux_desktop(ICON)
                except OSError as error:
                    log.warning("Could not register the desktop launcher: %s", error)
            # PUI would create QApplication([]), which PySide fills with a script
            # path; X11 takes the WM_CLASS instance from argv[0].
            self.ui = QApplication([DESKTOP_ID])
            if self.icon:
                self.ui.setWindowIcon(QIcon(self.icon))
        return super().update(prev)

    def run(self, **kwargs):
        for d in self.discoveries:
            if d.default_enabled:
                self._tasks.put((self._set_enabled, d, True))
        for target in (self._worker, self._notifier, self._arp):
            threading.Thread(target=target, daemon=True).start()
        try:
            super().run(**kwargs)
        finally:
            self._quit_event.set()
            self._dirty.set()
            self._arp_wake.set()
            self._tasks.put(None)
            for d in self.discoveries:
                d.stop()

    def _worker(self):
        while True:
            task = self._tasks.get()
            if task is None or self._quit_event.is_set():
                return
            fn, *args = task
            try:
                fn(*args)
            except Exception:
                log.exception("discovery control failed")

    def _set_enabled(self, d, on):
        if on == (d in self._running):
            return
        if on:
            d.start()
            self._rescan(skip=d)   # start() already scans
            self._running.append(d)
        else:
            self._running.remove(d)
            d.stop()
            self.store.remove_source(d.name)
            self._rescan()

    def _clear(self):
        """Forget every result and scan afresh.

        The protocols are restarted rather than just emptying the store: each
        keeps track of what it has already reported, and would otherwise not
        report a device that is still there a second time.
        """
        for d in self._running:
            d.stop()
            self.store.remove_source(d.name)
            d.start()
        self._arp_wake.set()

    def _rescan(self, skip=None):
        for d in self._running:
            if d is not skip:
                d.rescan()
        self._arp_wake.set()

    def _arp(self):
        """Keep MAC addresses of the listed devices up to date from the ARP cache."""
        while not self._quit_event.is_set():
            self.store.set_macs(read_arp())
            self._arp_wake.wait(ARP_INTERVAL)
            self._arp_wake.clear()

    def _notifier(self):
        """Coalesce store changes into at most one redraw per interval."""
        while True:
            self._dirty.wait()
            if self._quit_event.is_set():
                return
            self._dirty.clear()
            # State objects cannot be created while a view is being built,
            # so the per-camera sessions are prepared here.
            for dev in self.store.snapshot():
                for svc in dev.services.values():
                    if svc.extra.get("onvif") and svc.id not in self._onvif:
                        self._onvif[svc.id] = OnvifSession()
                    if svc.extra.get("ble") and svc.id not in self._gatt:
                        self._gatt[svc.id] = GattSession()
            self.state.rev += 1
            time.sleep(REDRAW_INTERVAL)

    # -- actions -----------------------------------------------------------

    def _gatt_update(self, address, tree, ended):
        session = self._gatt.get(address)
        if session:
            session.update(tree, ended)

    def clear(self, e):
        self._tasks.put((self._clear,))

    def rescan(self, e):
        self._tasks.put((self._rescan,))

    # -- view --------------------------------------------------------------

    def content(self):
        self.state.rev  # redraw whenever the store changes
        devices = self.store.snapshot()
        if not self.state.ble_anonymous:
            devices = [d for d in devices if not d.anonymous]
        needle = (self.state.filter_live or "").strip().lower()
        visible = [d for d in devices if _matches(d, needle)]
        self.adapter.devices = visible

        selected_id = self.store.resolve(self.state.selected)
        self.adapter.alias = (self.state.selected, selected_id) if selected_id else None

        count = f"{len(devices)} devices"
        if len(visible) != len(devices):
            count = f"{len(visible)} of {count}"

        with Window(title=self.title_text, icon=ICON if os.path.exists(ICON) else None, size=(1100, 700), maximize=True):
            with VBox():
                with HBox():
                    for i, d in enumerate(self.discoveries):
                        if d.unavailable:
                            # Nothing to switch on: shown unchecked and disabled.
                            Checkbox(d.name, self.state("never"), disabled=True)
                            continue
                        Checkbox(d.name, self.state(f"enabled{i}"))
                        if d is self.ble and getattr(self.state, f"enabled{i}"):
                            Checkbox("Anonymous BLE", self.state("ble_anonymous"))
                    Button("Clear").click(self.clear)
                    Button("Rescan").click(self.rescan)
                    TextField(self.state("filter"), self.state("filter_live"),
                              placeholder="Filter by address, name or service")
                    Label(count)
                for i, d in enumerate(self.discoveries):
                    if d.error and not d.unavailable and getattr(self.state, f"enabled{i}"):
                        Label(f"{d.name}: {d.error}", selectable=True)
                with Splitter().layout(weight=1):
                    Table(self.adapter, selection=self.state("selected"))
                    with Scroll():
                        DeviceDetails(self)
