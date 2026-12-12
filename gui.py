"""PUI views: device table on the left, details of the selected device on the right."""
from __future__ import annotations

import logging
import queue
import threading
import time

from PUI.PySide6 import *

import discovery
import onvif
from discovery.arp import read_arp
from store import Device, Store

log = logging.getLogger(__name__)

COLUMNS = ["Address", "Name", "MAC", "Protocols", "Services"]
REDRAW_INTERVAL = 0.3
ARP_INTERVAL = 5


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
            return ", ".join(dev.sources)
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
        hay += [svc.name, svc.type, svc.source]
    return any(needle in h.lower() for h in hay if h)


def _clock(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


def _multi(key: str, values) -> list[tuple[str, str]]:
    """One row per value, the key shown on the first only."""
    return [(key if i == 0 else "", value) for i, value in enumerate(values)]


# The details pane is built by plain functions inside the application view.
# PUI keeps a nested PUIView instance alive across redraws, constructor
# arguments included, so a view per device would keep showing the first one.

def fields(rows):
    """Two-column key / value list; values can be selected and copied."""
    with Grid(gap=4):
        for r, (key, value) in enumerate(rows):
            Label(key).grid(row=r, column=0)
            Label(value, selectable=True).grid(row=r, column=1)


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


def device_details(dev: Device, onvif_sessions: dict):
    """Everything known about one device, grouped by discovery protocol."""
    with VBox():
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
            rows = list(svc.details)
            if svc.url:
                rows.append(("URL", svc.url))
            fields(rows)
            session = onvif_sessions.get(svc.id)
            if svc.extra.get("onvif") and session:
                onvif_panel(session, svc.id, svc.extra["onvif"])
            if svc.url:
                with HBox():
                    Button("Open in browser").click(lambda e, url=svc.url: OpenURL(url))
                    Spacer()
        Spacer()


class NoknokApp(Application):
    def __init__(self):
        super().__init__(title="noknok")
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
        self._tasks: queue.Queue = queue.Queue()
        self._running: list = []
        self._arp_wake = threading.Event()
        for i, d in enumerate(self.discoveries):
            setattr(self.state, f"enabled{i}", d.default_enabled)
            self.state(f"enabled{i}").change(lambda on, d=d: self._tasks.put((self._set_enabled, d, on)))

    # -- lifecycle ---------------------------------------------------------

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
            self.state.rev += 1
            time.sleep(REDRAW_INTERVAL)

    # -- actions -----------------------------------------------------------

    def rescan(self, e):
        self._tasks.put((self._rescan,))

    # -- view --------------------------------------------------------------

    def content(self):
        self.state.rev  # redraw whenever the store changes
        devices = self.store.snapshot()
        needle = (self.state.filter_live or "").strip().lower()
        visible = [d for d in devices if _matches(d, needle)]
        self.adapter.devices = visible

        selected_id = self.store.resolve(self.state.selected)
        self.adapter.alias = (self.state.selected, selected_id) if selected_id else None
        selected = next((d for d in devices if d.id == selected_id), None)

        count = f"{len(devices)} devices"
        if len(visible) != len(devices):
            count = f"{len(visible)} of {count}"

        with Window(title="noknok", size=(1100, 700)):
            with VBox():
                with HBox():
                    for i, d in enumerate(self.discoveries):
                        Checkbox(d.name, self.state(f"enabled{i}"))
                    Spacer()
                with HBox():
                    Button("Rescan").click(self.rescan)
                    TextField(self.state("filter"), self.state("filter_live"),
                              placeholder="Filter by address, name or service")
                    Label(count)
                with Splitter().layout(weight=1):
                    Table(self.adapter, selection=self.state("selected"))
                    with Scroll():
                        if selected:
                            device_details(selected, self._onvif)
                        else:
                            with VBox():
                                Label("Select a device to see its details.")
                                Spacer()
