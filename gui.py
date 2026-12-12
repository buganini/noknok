"""PUI views: device table on the left, details of the selected device on the right."""
from __future__ import annotations

import threading
import time

from PUI.PySide6 import *

import discovery
from store import Device, Store

COLUMNS = ["IP", "Name", "Protocols", "Services"]
REDRAW_INTERVAL = 0.3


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


class Fields(PUIView):
    """Two-column key / value list; values can be selected and copied."""

    def __init__(self, rows):
        super().__init__()
        self.rows = rows

    def content(self):
        with Grid(gap=4):
            for r, (key, value) in enumerate(self.rows):
                Label(key).grid(row=r, column=0)
                Label(value, selectable=True).grid(row=r, column=1)


class DeviceDetails(PUIView):
    """Everything known about one device, grouped by discovery protocol."""

    def __init__(self, dev: Device):
        super().__init__()
        self.dev = dev

    def open(self, e, url):
        OpenURL(url)

    def content(self):
        dev = self.dev
        with VBox():
            Label(dev.name or dev.ip, selectable=True).style(fontSize=20, fontWeight=FontWeight.Bold)
            rows = _multi("Addresses", dev.sorted_addresses) + _multi("Host names", sorted(dev.hostnames))
            if dev.mac:
                rows.append(("MAC", dev.mac))
            rows.append(("First seen", _clock(dev.first_seen)))
            rows.append(("Last seen", _clock(dev.last_seen)))
            Fields(rows)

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
                Fields(rows)
                if svc.url:
                    with HBox():
                        Button("Open in browser").click(self.open, svc.url)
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

    # -- lifecycle ---------------------------------------------------------

    def run(self, **kwargs):
        for d in self.discoveries:
            d.start()
        threading.Thread(target=self._notifier, daemon=True).start()
        try:
            super().run(**kwargs)
        finally:
            self._quit_event.set()
            self._dirty.set()
            for d in self.discoveries:
                d.stop()

    def _notifier(self):
        """Coalesce store changes into at most one redraw per interval."""
        while True:
            self._dirty.wait()
            if self._quit_event.is_set():
                return
            self._dirty.clear()
            self.state.rev += 1
            time.sleep(REDRAW_INTERVAL)

    # -- actions -----------------------------------------------------------

    def rescan(self, e):
        for d in self.discoveries:
            d.rescan()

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
                    Button("Rescan").click(self.rescan)
                    TextField(self.state("filter"), self.state("filter_live"),
                              placeholder="Filter by address, name or service")
                    Label(count)
                with Splitter().layout(weight=1):
                    Table(self.adapter, selection=self.state("selected"))
                    with Scroll():
                        if selected:
                            DeviceDetails(selected)
                        else:
                            with VBox():
                                Label("Select a device to see its details.")
                                Spacer()
