"""PUI views: device table on the left, details of the selected device on the right."""
from __future__ import annotations

import html
import threading
import time

from PUI.PySide6 import *
from PySide6 import QtWidgets

import discovery
from store import Device, Store

COLUMNS = ["IP", "Name", "Protocols", "Services"]
REDRAW_INTERVAL = 0.3


class DeviceAdapter(BaseTableAdapter):
    """Feeds the visible device list to the table and reports selection."""

    rowHeader = None

    def __init__(self, on_select):
        self.devices: list[Device] = []
        self.on_select = on_select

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

    def clicked(self, row, col):
        if 0 <= row < len(self.devices):
            self.on_select(self.devices[row].id)


class DeviceTable(Table):
    """Table with whole-row selection that survives model refreshes."""

    def __init__(self, model, selected_row=None):
        super().__init__(model)
        self.selected_row = selected_row

    def update(self, prev):
        creating = not (prev and prev.ui)
        super().update(prev)
        ui = self.ui
        if creating:
            ui._restoring = False
            ui.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            ui.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
            ui.horizontalHeader().setStretchLastSection(True)
            ui.verticalHeader().setDefaultSectionSize(22)
            # Follow keyboard navigation as well as clicks.
            ui.selectionModel().currentRowChanged.connect(
                lambda cur, _prev, ui=ui: self._row_changed(ui, cur.row()))
        # The adapter refresh reset the model, which dropped the selection.
        ui._restoring = True
        try:
            if self.selected_row is None:
                ui.clearSelection()
            else:
                ui.selectRow(self.selected_row)
        finally:
            ui._restoring = False

    def _row_changed(self, ui, row):
        if not ui._restoring and row >= 0:
            self.get_node().model.clicked(row, 0)


def _matches(dev: Device, needle: str) -> bool:
    if not needle:
        return True
    hay = [dev.name, dev.mac, *dev.addresses, *dev.hostnames]
    for svc in dev.services.values():
        hay += [svc.name, svc.type, svc.source]
    return any(needle in h.lower() for h in hay if h)


def _kv_table(rows) -> str:
    out = ['<table cellspacing="0" cellpadding="2">']
    for key, value in rows:
        out.append(
            f'<tr><td style="color:#888; padding-right:12px;">{html.escape(key)}</td>'
            f'<td>{value}</td></tr>')
    out.append("</table>")
    return "".join(out)


def _link(url: str) -> str:
    u = html.escape(url, quote=True)
    return f'<a href="{u}">{u}</a>'


def device_html(dev: Device) -> str:
    esc = html.escape
    rows = [("Addresses", "<br>".join(esc(a) for a in dev.sorted_addresses))]
    if dev.hostnames:
        rows.append(("Host names", "<br>".join(esc(h) for h in sorted(dev.hostnames))))
    if dev.mac:
        rows.append(("MAC", esc(dev.mac)))
    seen = lambda t: time.strftime("%H:%M:%S", time.localtime(t))
    rows.append(("First seen", seen(dev.first_seen)))
    rows.append(("Last seen", seen(dev.last_seen)))
    out = [f"<h2>{esc(dev.name or dev.ip)}</h2>", _kv_table(rows)]

    services = sorted(dev.services.values(), key=lambda s: (s.source, s.type, s.name))
    source = None
    for svc in services:
        if svc.source != source:
            source = svc.source
            out.append(f"<h3>{esc(source)}</h3>")
        title = esc(svc.type or svc.name)
        if svc.port:
            title += f" :{svc.port}"
        out.append(f"<p><b>{title}</b></p>")
        rows = [(k, esc(v)) for k, v in svc.details]
        if svc.url:
            rows.append(("URL", _link(svc.url)))
        out.append(_kv_table(rows))
    return "".join(out)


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
        self.adapter = DeviceAdapter(self.select)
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

    def select(self, dev_id):
        if self.state.selected != dev_id:
            self.state.selected = dev_id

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
        selected_row = next((i for i, d in enumerate(visible) if d.id == selected_id), None)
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
                    DeviceTable(self.adapter, selected_row)
                    with Scroll():
                        with VBox():
                            if selected:
                                Html(device_html(selected), selectable=True)
                            else:
                                Label("Select a device to see its details.")
                            Spacer()
