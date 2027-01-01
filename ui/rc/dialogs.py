"""Windows that open from the path: traceroute text, lookups, connections and ports, this PC's addresses, a new program."""

from __future__ import annotations

import html
import threading
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QTextBrowser,
                               QVBoxLayout, QWidget)

from core.location import attribution_for, source_label
from core.rc.conns import Look, Server, same_program, squash
from core.rc.ipclass import parse_ip, skip_reason
from core.rc.names import program_title
from core.rc.tracetext import Trace, format_trace, run_trace
from ui.rc import theme
from ui.rc.widgets import harden_text

NOTICE = ("Lookups send the address to Team Cymru (DNS), the registry's RDAP server, your DNS resolver, the domain's WHOIS "
          "server and the location source picked in Settings. Addresses on your own network are never sent.")


class _Relay(QObject):
    """Brings a worker thread's result back to the window's thread."""
    got = Signal(object)


def _caption(text: str, color: str = theme.CYAN) -> QLabel:
    w = QLabel(text)
    theme.style(w, theme.mono(9, True), color)
    return w


def _dim(text: str = "") -> QLabel:
    w = QLabel(text)
    w.setWordWrap(True)
    w.setStyleSheet(f"color: {theme.DIM};")
    return w


def age_text(seconds: float) -> str:
    if seconds < 60:
        return f"{max(0, int(seconds))} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


class TraceDialog(QDialog):
    """A path as the text a support desk asks for, and the one-shot trace."""

    def __init__(self, prober, name: str, host: str, ip: str, parent=None):
        super().__init__(parent)
        self.prober, self.host, self.ip = prober, host, ip
        self._stop: Optional[threading.Event] = None
        self.copy_when_done = False
        self._relay = _Relay()
        self._relay.got.connect(self._got)
        self.setWindowTitle(f"Traceroute: {name}")
        self.resize(560, 400)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(_caption("TRACEROUTE TEXT"))
        head.addStretch()
        self.status = QLabel("")
        self.status.setStyleSheet(f"color: {theme.OK};")
        head.addWidget(self.status)
        lay.addLayout(head)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text.setStyleSheet(f"background: {theme.BG}; font-family: '{theme.mono_family()}'; font-size: 9pt;")
        lay.addWidget(self.text, 1)
        row = QHBoxLayout()
        self.again = QPushButton("Trace again")
        self.again.clicked.connect(self.run)
        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setObjectName("primary")
        self.copy_btn.clicked.connect(self.copy)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row.addWidget(self.again)
        row.addWidget(self.copy_btn)
        row.addStretch()
        row.addWidget(close)
        lay.addLayout(row)

    def show_trace(self, t: Trace) -> None:
        self.text.setPlainText(format_trace(t))

    def copy(self) -> None:
        QGuiApplication.clipboard().setText(self.text.toPlainText())
        self.status.setText("Copied to clipboard")

    def run(self) -> None:
        if self.prober is None:
            self.status.setText("Probing is not available on this PC.")
            return
        if self._stop is not None:              # the button reads Stop while a trace runs
            self._stop.set()
            return
        self.status.setText("Tracing...")
        self.again.setText("Stop")
        self.text.setPlainText("")
        self._stop = stop = threading.Event()

        def work():
            t = run_trace(self.prober, self.host, self.ip, on_hop=lambda p: self._relay.got.emit((p, False)), stop=stop)
            try:
                self._relay.got.emit((t, True))
            except RuntimeError:                # the window is gone
                pass
        threading.Thread(target=work, name="np-trace", daemon=True).start()

    def _got(self, r) -> None:
        t, done = r
        text = format_trace(t)
        if not done:
            text = "\n".join(x for x in text.splitlines() if x != "Trace complete.")
        self.text.setPlainText(text)
        if done:
            self._stop = None
            self.again.setText("Trace again")
            self.status.setText("Done")
            if self.copy_when_done:
                self.copy_when_done = False
                self.copy()

    def done(self, r) -> None:
        if self._stop is not None:
            self._stop.set()
        super().done(r)

    @classmethod
    def for_row(cls, prober, row, name: str = "", parent=None) -> "TraceDialog":
        host = name or row.host
        return cls(prober, row.name, host, row.ip or row.host, parent)


class LookupDialog(QDialog):
    """Everything public about a host or an address: owner, registration, DNS records, location, WHOIS."""

    def __init__(self, ctl, settings, dossier, target: str, parent=None):
        super().__init__(parent)
        self.ctl, self.settings, self.dossier, self.target = ctl, settings, dossier, target
        self.sections: Dict[str, List[Tuple[str, str]]] = {}
        self.notes: List[str] = []
        self._attr = ""
        self._req = None
        self._pending = 0
        self._relay = _Relay()
        self._relay.got.connect(self._got_ip)
        self.setWindowTitle(f"Look up {target}")
        self.resize(640, 560)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(_caption(f"LOOK UP   {target}"))
        head.addStretch()
        self.status = _dim()
        self.status.setWordWrap(False)
        head.addWidget(self.status)
        lay.addLayout(head)
        self.notice = QLabel(NOTICE)
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet(f"color: {theme.WARN};")
        self.allow = QPushButton("Allow lookups")
        self.allow.setObjectName("primary")
        self.allow.clicked.connect(self._allow)
        lay.addWidget(self.notice)
        lay.addWidget(self.allow, 0, Qt.AlignmentFlag.AlignLeft)
        self.body = QTextBrowser()
        self.body.setOpenExternalLinks(True)
        self.body.setStyleSheet(f"background: {theme.BG};")
        lay.addWidget(self.body, 1)
        lay.addWidget(_dim("A registry country is where a block of addresses was registered, not where a device is."))
        row = QHBoxLayout()
        row.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row.addWidget(close)
        lay.addLayout(row)
        d = dossier
        if d is not None:
            d.ip_resolved.connect(self._on_ip)
            d.dns_records_ready.connect(self._on_dns)
            d.geo_ready.connect(self._on_geo)
            d.geo_unavailable.connect(self._on_geo_off)
            d.whois_ready.connect(self._on_whois)
            d.error_occurred.connect(self._on_error)       # methods, not lambdas: Qt drops them with the window
            d.finished.connect(self._on_done)
        self.start()

    def _allow(self) -> None:
        self.settings.value.lookups_allowed = True
        self.settings.value.lookups_notice_seen = True
        self.settings.save()
        self.start()

    def start(self) -> None:
        allowed = self.settings.value.lookups_allowed or self.ctl.facts is not None
        reason = skip_reason(self.target) if parse_ip(self.target) and self.ctl.facts is None else ""
        self.notice.setVisible(not allowed and not reason)
        self.allow.setVisible(not allowed and not reason)
        if reason:
            self.status.setText("Nothing was sent")
            self.sections = {"ADDRESS": [("Address", self.target), ("", reason)]}
            self._render()
            return
        if not allowed:
            self.status.setText("Nothing has been sent yet")
            return
        self.status.setText("Looking up...")
        if parse_ip(self.target):
            self._look_ip(self.target)
        if self.ctl.simulate:
            if not parse_ip(self.target):
                ip = self.ctl.paths.resolve_fn(self.target)
                if ip:
                    self._look_ip(ip)
                else:
                    self.status.setText("No address found for this name")
            self.notes.append("Simulated run: nothing was sent.")
        elif self.dossier is not None:
            self._pending += 1
            self._req = self.dossier.lookup(self.target)
        self._render()

    def _look_ip(self, ip: str) -> None:
        self._pending += 1

        def work():
            try:
                rep = self.ctl.lookup_ip(ip)
            except Exception as exc:
                rep = exc
            try:
                self._relay.got.emit(rep)
            except RuntimeError:
                pass
        threading.Thread(target=work, name="np-lookup", daemon=True).start()

    # ------------------------------------------------------------------ results
    def _finish_one(self) -> None:
        self._pending = max(0, self._pending - 1)
        if not self._pending:
            self.status.setText("Done")
        self._render()

    def _got_ip(self, rep) -> None:
        if isinstance(rep, Exception):
            self.notes.append(f"Lookup failed ({rep.__class__.__name__}).")
            self._finish_one()
            return
        r, rows = rep.rdap or {}, [("Address", rep.ip)]
        if rep.skipped:
            rows.append(("", rep.skipped))
        rows.append(("Owner", " ".join(x for x in (f"AS{rep.asn} " if rep.asn else "", rep.asn_name) if x)))
        rows.append(("Prefix", rep.prefix))
        rows.append(("Registry", " / ".join(x.upper() for x in (rep.country, rep.registry) if x)))
        rows.append(("Reverse DNS", rep.rdns or ("(none)" if rep.rdns_checked else "")))
        rows.append(("RDAP name", str(r.get("name", ""))))
        rows.append(("RDAP organization", str(r.get("org", ""))))
        rows.append(("RDAP range", f"{r['startAddress']} - {r.get('endAddress', '')}" if r.get("startAddress")
                     else str(r.get("cidr", ""))))
        ev = r.get("events", {}) or {}
        rows.append(("Registered", str(ev.get("registration", ""))))
        rows.append(("Last changed", str(ev.get("last changed", ""))))
        self.sections["ADDRESS"] = rows
        self.notes += list(rep.errors.values())
        self._finish_one()

    def _mine(self, req: int) -> bool:
        return req == self._req

    def _note(self, req: int, text: str) -> None:
        if self._mine(req):
            self.notes.append(text if text.endswith(".") else text + ".")
            self._render()

    def _on_geo_off(self, req: int, _t: str, text: str) -> None:
        self._note(req, text)

    def _on_error(self, req: int, source: str, text: str) -> None:
        self._note(req, f"{source.upper() if source == 'whois' else source}: {text}")

    def _on_ip(self, req: int, _t: str, ip: str) -> None:
        if self._mine(req) and ip != self.target:
            self._look_ip(ip)

    def _on_dns(self, req: int, _t: str, records: list) -> None:
        if self._mine(req):
            order = ["A", "AAAA", "MX", "NS", "TXT", "CNAME", "SOA"]
            recs = sorted(records, key=lambda x: (order.index(x.rtype) if x.rtype in order else 99, x.value))
            self.sections["DNS RECORDS"] = [(x.rtype, f"{x.value}   (kept {x.ttl} s)") for x in recs]
            self._render()

    def _on_geo(self, req: int, _t: str, g) -> None:
        if not self._mine(req):
            return
        tz = f"UTC{g.timezone} (offset)" if g.timezone and g.timezone_is_offset else g.timezone
        self.sections["LOCATION"] = [
            ("Country", g.country + (f" ({g.country_code})" if g.country_code else "")), ("Region", g.region),
            ("City", g.city), ("Time zone", tz), ("Provider", g.isp),
            ("Network", " ".join(x for x in (g.asn, g.as_name) if x)),
            ("Coordinates", f"{g.lat:.4f}, {g.lon:.4f}" if g.lat is not None and g.lon is not None else ""),
            ("Source", source_label(g.source)), ("", g.note)]
        attr = attribution_for(g.source)        # the location providers' terms require this line
        self._attr = (f'{html.escape(attr[0])} <a href="{attr[1]}" style="color:{theme.CYAN};">{html.escape(attr[1])}</a>.'
                      if attr else "")
        self._render()

    def _on_whois(self, req: int, _t: str, w) -> None:
        if self._mine(req):
            self.sections["WHOIS"] = [
                ("Domain", w.domain), ("Registrar", w.registrar), ("Created", w.creation_date),
                ("Expires", w.expiration_date), ("Updated", w.updated_date),
                ("Name servers", ", ".join(w.name_servers[:6])), ("Status", ", ".join(w.status[:3])),
                ("Registrant", w.registrant_name), ("Organization", w.registrant_org),
                ("Country", w.registrant_country), ("Contact", ", ".join(w.emails[:3]))]
            self._render()

    def _on_done(self, req: int, _result) -> None:
        if self._mine(req):
            self._finish_one()

    def _render(self) -> None:
        out = []
        for name in ("ADDRESS", "DNS RECORDS", "LOCATION", "WHOIS"):
            rows = [(k, v) for k, v in self.sections.get(name, []) if v and v != "None"]
            if not rows:
                continue
            out.append(f'<p style="color:{theme.CYAN}; margin:10px 0 3px 0;"><b>{name}</b></p><table cellpadding="2">')
            out += [f'<tr><td width="130" style="color:{theme.DIM};">{html.escape(k)}</td><td>{html.escape(v)}</td></tr>'
                    for k, v in rows]
            out.append("</table>")
            if name == "LOCATION" and self._attr:
                out.append(f'<p style="color:{theme.DIM}; margin:3px 0;">{self._attr}</p>')
        for n in dict.fromkeys(self.notes):
            out.append(f'<p style="color:{theme.WARN}; margin:6px 0 0 0;">{html.escape(n)}</p>')
        pos = self.body.verticalScrollBar().value()
        self.body.setHtml("".join(out))
        self.body.verticalScrollBar().setValue(pos)


def _table(cols: List[str], widths: List[int]) -> QTableWidget:
    t = QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.verticalHeader().hide()
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    hh = t.horizontalHeader()
    hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    for i, w in enumerate(widths):
        t.setColumnWidth(i, w)
    hh.setStretchLastSection(True)
    return t


class ConnectionsDialog(QDialog):
    """The connections behind a program's row, with their ports."""

    def __init__(self, ctl, settings, row, on_ports=None, parent=None):
        super().__init__(parent)
        self.ctl, self.row = ctl, row
        self.setWindowTitle(f"Connections: {row.name}")
        self.resize(560, 360)
        lay = QVBoxLayout(self)
        lay.addWidget(_caption(f"{row.program}   {row.ip or row.host}"))
        self.table = _table(["REMOTE PORT", "LOCAL PORT", "WHAT", "OPEN FOR"], [130, 110, 200, 80])
        lay.addWidget(self.table, 1)
        self.note = _dim()
        lay.addWidget(self.note)
        self.ports = QCheckBox("Show ports on program rows")
        self.ports.setChecked(settings.value.show_ports)
        self.ports.toggled.connect(lambda on: on_ports and on_ports(on))
        row_ = QHBoxLayout()
        row_.addWidget(self.ports)
        row_.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row_.addWidget(close)
        lay.addLayout(row_)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(2000)
        self.refresh()
        harden_text(self)

    def refresh(self) -> None:
        srv = self.ctl.programs.server(self.row.program, self.row.host)
        conns = sorted(srv.conns, key=lambda c: (c.proto, c.port, c.local_port)) if srv else []
        now = self.ctl.clock()
        self.table.setRowCount(len(conns))
        for i, c in enumerate(conns):
            vals = [f"{c.port} {c.proto}", str(c.local_port or "--"), Server(c.ip, [c]).what,
                    age_text(now - c.opened_ts) if c.opened_ts else "--"]
            for j, v in enumerate(vals):
                self.table.setItem(i, j, QTableWidgetItem(v))
        self.note.setText("NetPulse pings the server itself. Its ports are only listed, never contacted." if conns else
                          "No open connection right now. The row goes away by itself after ten minutes without one.")


class PcDialog(QDialog):
    """This PC's own addresses; the public one only when asked for."""

    def __init__(self, ctl, settings, snap, parent=None, find: bool = False):
        super().__init__(parent)
        self.ctl, self.settings = ctl, settings
        self._relay = _Relay()
        self._relay.got.connect(lambda t: self.public.setText(t))
        self.setWindowTitle("This PC")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.addWidget(_caption("THIS PC"))
        for cap, val in (("Address", snap.source_ip or "not known"), ("Gateway", snap.gateway_ip or "none"),
                         ("DNS servers", ", ".join(ctl.dns_list()) or "not known")):
            lay.addLayout(self._line(cap, QLabel(val)))
        self.public = QLabel(ctl.public_ip or "not looked up")
        lay.addLayout(self._line("Public address", self.public))
        lay.addWidget(_dim("The public address is what servers see. Finding it asks OpenDNS one DNS question."))
        row = QHBoxLayout()
        self.find_btn = QPushButton("Find public address")
        self.find_btn.clicked.connect(self.find)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row.addWidget(self.find_btn)
        row.addStretch()
        row.addWidget(close)
        lay.addLayout(row)
        if find:
            self.find()

    @staticmethod
    def _line(cap: str, val: QLabel) -> QHBoxLayout:
        h = QHBoxLayout()
        c = QLabel(cap)
        c.setFixedWidth(120)
        c.setStyleSheet(f"color: {theme.DIM};")
        val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        h.addWidget(c)
        h.addWidget(val, 1)
        return h

    def find(self) -> None:
        self.public.setText("Asking...")

        def work():
            try:
                t = self.ctl.find_public_ip()
            except Exception as exc:
                t = f"No answer ({exc.__class__.__name__})"
            try:
                self._relay.got.emit(t)
            except RuntimeError:
                pass
        threading.Thread(target=work, name="np-public", daemon=True).start()


class AddProgramDialog(QDialog):
    """Pick a program, see the servers it talks to, and watch the ticked ones."""

    def __init__(self, ctl, settings, udp=None, program: str = "", parent=None):
        super().__init__(parent)
        self.ctl, self.settings, self.udp = ctl, settings, udp
        self.source = ctl.programs.source
        self.servers: List[Server] = []
        self._off = set()                       # addresses the user unticked
        self._names: Dict[str, str] = {}
        self._asked = set()
        self._relay = _Relay()
        self._relay.got.connect(self._named)
        self.setWindowTitle("Add a program")
        self.resize(860, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(8)
        top = QHBoxLayout()
        self.edit = QLineEdit(program)
        self.edit.setPlaceholderText("Type a few letters, or pick from the list")
        self.edit.setFixedHeight(32)
        self.edit.textChanged.connect(self._changed)
        self.edit.returnPressed.connect(self._enter)
        self.edit.installEventFilter(self)
        self.pick_btn = QPushButton("Show running programs")
        self.pick_btn.setFixedHeight(30)
        self.pick_btn.setAutoDefault(False)
        self.pick_btn.clicked.connect(self._pick)
        top.addWidget(self.edit, 1)
        top.addWidget(self.pick_btn)
        lay.addLayout(top)
        # two faces: the list of programs, or the servers of the chosen one; each gets the whole window
        self.browse = QWidget()
        self.browse.setObjectName("plain")
        b = QVBoxLayout(self.browse)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(8)
        self.picker = _table(["PROGRAM", "FILE", "SERVERS NOW"], [330, 330, 120])
        self.picker.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.picker.cellClicked.connect(lambda r, _c: self._picked(r))
        self.picker.cellActivated.connect(lambda r, _c: self._picked(r))
        b.addWidget(self.picker, 1)
        b.addWidget(_dim("Programs with a window come first. Type to narrow the list."))
        lay.addWidget(self.browse, 1)
        self._listed: List[Tuple[str, str, str]] = []
        self._show_all = False                  # the button: the whole list, whatever the box says
        self._as_typed = ""                     # the user chose to watch exactly this name
        self.chosen_box = QWidget()
        self.chosen_box.setObjectName("plain")
        outer, lay = lay, QVBoxLayout(self.chosen_box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        outer.addWidget(self.chosen_box, 1)
        self.head = QLabel("")
        theme.style(self.head, theme.ui_font(13, True))
        self.sub = _dim()
        self.sub.linkActivated.connect(self.edit.setText)
        lay.addWidget(self.head)
        lay.addWidget(self.sub)
        self.table = _table(["", "SERVER", "ADDRESS", "REMOTE PORT", "OPEN FOR", "COUNT"], [40, 260, 170, 170, 100, 70])
        self.table.itemChanged.connect(self._ticked)
        lay.addWidget(self.table, 2)
        self.keep = self._option(lay, "Keep watching for new connections",
                                 "Servers that appear later, such as the match server after the lobby, are added by "
                                 "themselves.", True)
        self.ports = self._option(lay, "Show ports", "Adds the remote port here and on the rows.",
                                  settings.value.show_ports)
        self.ports.toggled.connect(lambda on: self.table.setColumnHidden(3, not on))
        self.with_udp = self._option(lay, "Include game and call traffic (UDP)",
                                     "Windows only reveals this to an administrator, so NetPulse asks for permission.",
                                     self._udp_on())
        self.udp_note = self.with_udp.property("note")
        self.with_udp.toggled.connect(self._udp_toggled)
        if udp is not None:
            udp.changed.connect(self._udp_changed)
        lay = outer
        row = QHBoxLayout()
        self.sample = QLabel("SIMULATED DATA" if ctl.simulate else "")
        self.sample.setStyleSheet(f"color: {theme.WARN}; font-weight: bold;")
        row.addWidget(self.sample)
        row.addStretch()
        cancel = QPushButton("Cancel")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton("Monitor servers")
        self.ok.setObjectName("primary")
        self.ok.setAutoDefault(False)           # Enter in the box picks from the list, it does not close the window
        self.ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(self.ok)
        lay.addLayout(row)
        self.table.setColumnHidden(3, not self.ports.isChecked())
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(2000)
        self.refresh()
        harden_text(self)

    def _option(self, lay, text: str, note: str, on: bool) -> QCheckBox:
        c = QCheckBox(text)
        c.setChecked(on)
        n = _dim(note)
        n.setContentsMargins(20, 0, 0, 2)
        c.setProperty("note", n)
        lay.addWidget(c)
        lay.addWidget(n)
        return c

    # ------------------------------------------------------------------ program
    def _pick(self) -> None:
        self._show_all = not self._show_all
        self._as_typed = ""
        self.refresh()
        self.edit.setFocus()

    def _picked(self, row: int) -> None:
        if not 0 <= row < len(self._listed):
            return
        name = self._listed[row][0]
        self._show_all = False
        if name == self.edit.text().strip():
            self._as_typed = name
            self.refresh()
        else:
            self.edit.setText(name)

    def _enter(self) -> None:
        if self.browse.isVisibleTo(self):
            self._picked(max(0, self.picker.currentRow()))

    def eventFilter(self, o, e):
        """Up and down in the box move through the list."""
        if o is self.edit and e.type() == QEvent.Type.KeyPress and self.browse.isVisibleTo(self) \
                and e.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self._listed:
            step = 1 if e.key() == Qt.Key.Key_Down else -1
            self.picker.selectRow(max(0, min(len(self._listed) - 1, self.picker.currentRow() + step)))
            return True
        return super().eventFilter(o, e)

    def _changed(self) -> None:
        self._off.clear()
        self._show_all, self._as_typed = False, ""
        self.refresh()

    def _browse(self, name: str) -> bool:
        """Fill the list of programs. False when the box already names one, or nothing running resembles it."""
        if self._as_typed and not self._show_all:
            return False
        progs = self.source.overview()
        if not self._show_all:
            if any(same_program(p.name, name) for p in progs):
                return False
            if name:
                progs = [p for p in progs if squash(name) in squash(p.name)] if squash(name) else []
                if not progs:
                    return False
        listed = [(p.name, program_title(p.name), str(p.servers) if p.servers else "--") for p in progs]
        if name and not self._show_all:
            listed.append((name, f"Not running yet: wait for {program_title(name)}", ""))
        if listed != self._listed or not self.picker.rowCount():
            cur = self.picker.currentRow()
            keep = self._listed[cur][0] if 0 <= cur < len(self._listed) else ""
            pos = self.picker.verticalScrollBar().value()
            self._listed = listed
            self.picker.setRowCount(len(listed))
            for i, (file, title, n) in enumerate(listed):
                for j, v in enumerate((title, file, n)):
                    self.picker.setItem(i, j, QTableWidgetItem(v))
            self.picker.selectRow(next((i for i, x in enumerate(listed) if x[0] == keep), 0))
            self.picker.verticalScrollBar().setValue(pos)
        return True

    def _why_empty(self, look: Look) -> str:
        """Why no server is listed, as far as Windows tells, and what to do about it."""
        out = []
        udp = self.udp.state if self.udp is not None else ("on" if self._udp_on() else "off")
        if self.ctl.simulate:
            udp = "on" if self._udp_on() else "off"
        if udp == "on":
            heard = self.udp.table.programs_heard() if self.udp is not None and not self.ctl.simulate else 1
            if heard:
                ports = f"It has {look.udp_ports} UDP port{'s' if look.udp_ports != 1 else ''} open but nothing is moving" \
                    if look.udp_ports else "It has no UDP ports open"
                out.append(f"NetPulse is checking both TCP and UDP. {ports}, so it is not talking to a server. "
                           "A game you play alone often does not.")
            else:
                out.append("NetPulse is checking TCP and UDP, but has not seen UDP traffic of any program yet. If that "
                           "stays so, untick and tick the last option to ask Windows again.")
        elif udp == "asking":
            out.append("Waiting for your permission to look at its UDP traffic.")
        elif look.udp_ports:
            out.append(f"It has {look.udp_ports} UDP port{'s' if look.udp_ports != 1 else ''} open, so it may be talking that "
                       "way. Windows only shows those servers after you tick \"Include game and call traffic\" below.")
        else:
            out.append("It has no UDP ports open either, so right now it is not talking to any server. "
                       "A game you play alone often does not.")
        if look.local:
            out.append("It does talk to other programs on this PC.")
        for name, how, n in look.related[:2]:
            rel = "which started it" if how == "parent" else "which it started"
            out.append(f"{html.escape(program_title(name))}, {rel}, is talking to {n} server{'s' if n != 1 else ''}: "
                       f'<a href="{html.escape(name)}" style="color:{theme.CYAN};">show those</a>.')
        out.append("Servers show up here as soon as it connects.")
        return " ".join(out)

    def refresh(self) -> None:
        name = self.edit.text().strip()
        browsing = self._browse(name)
        self.browse.setVisible(browsing)
        self.chosen_box.setVisible(not browsing)
        self.pick_btn.setText("Back" if self._show_all and name else "Show running programs")
        self.pick_btn.setVisible(bool(name) and (self._show_all or not browsing))
        self.ok.setVisible(not browsing)
        look = self.source.look(name) if name and not browsing else Look()
        self.servers = look.servers
        n = len(self.servers)
        title = program_title(name) if name else ""
        if not name:
            self.head.setText("Which program?")
            self.sub.setText("Type its name.")
        elif not look.running:
            self.head.setText(f"{title} is not running")
            self.sub.setText("Start it, and its servers show up here.")
        elif n:
            self.head.setText(f"{title} is talking to {n} server{'s' if n != 1 else ''}")
            self.sub.setText("Untick any you do not want. Each ticked server becomes its own row in the Path view.")
        else:
            self.head.setText(f"{title} is not connected to a server right now")
            self.sub.setText(self._why_empty(look))
        if self.udp is not None and not self.ctl.simulate and self.udp.note():
            self.udp_note.setText(self.udp.note())
        now = self.ctl.clock()
        self.table.blockSignals(True)
        self.table.setRowCount(n)
        for i, s in enumerate(self.servers):
            tick = QTableWidgetItem("")
            tick.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            tick.setCheckState(Qt.CheckState.Unchecked if s.ip in self._off else Qt.CheckState.Checked)
            self.table.setItem(i, 0, tick)
            label = self._names.get(s.ip) or s.ip
            ports = s.ports
            vals = [f"{label}\n{s.what}", s.ip, ", ".join(ports[:2]) + (f" +{len(ports) - 2}" if len(ports) > 2 else ""),
                    age_text(now - s.opened_ts) if s.opened_ts else "--", str(s.count)]
            for j, v in enumerate(vals, 1):
                it = QTableWidgetItem(v)
                if j > 1:
                    it.setFont(theme.mono(9.4))
                self.table.setItem(i, j, it)
            self.table.setRowHeight(i, 50)
        self.table.blockSignals(False)
        self._update_ok()
        self._ask_names()

    def _ask_names(self) -> None:
        todo = [s.ip for s in self.servers if s.ip not in self._asked][:40]
        if not todo:
            return
        self._asked.update(todo)

        def work():
            for ip in todo:
                try:
                    self._relay.got.emit((ip, self.ctl.reverse_name(ip)))
                except RuntimeError:
                    return
        if self.ctl.facts is not None:
            work()
        else:
            threading.Thread(target=work, name="np-names", daemon=True).start()

    def _named(self, r) -> None:
        ip, name = r
        if name:
            self._names[ip] = name
            for i, s in enumerate(self.servers):
                if s.ip == ip and self.table.item(i, 1):
                    self.table.item(i, 1).setText(f"{name}\n{s.what}")

    def _ticked(self, item) -> None:
        if item.column() == 0 and item.row() < len(self.servers):
            ip = self.servers[item.row()].ip
            (self._off.discard if item.checkState() == Qt.CheckState.Checked else self._off.add)(ip)
            self._update_ok()

    def chosen(self) -> List[Server]:
        return [s for s in self.servers if s.ip not in self._off]

    def _update_ok(self) -> None:
        n = len(self.chosen())
        waiting = not n and bool(self.edit.text().strip()) and self.keep.isChecked() and \
            not self.browse.isVisibleTo(self)
        self.ok.setText(f"Monitor {n} server{'s' if n != 1 else ''}" if n or not waiting else "Watch this program")
        self.ok.setEnabled(bool(n) or waiting)

    # ------------------------------------------------------------------ udp
    def _udp_on(self) -> bool:
        return self.source.udp is not None and (self.ctl.simulate or self.udp is None or self.udp.live)

    def _udp_toggled(self, on: bool) -> None:
        if self.ctl.simulate:
            self.source.udp = self.source if on else None
            self.refresh()
            return
        if self.udp is None:
            return
        if on:
            self.source.udp = self.udp
            self.udp.start()
        else:
            self.source.udp = None
            self.udp.stop()
            self.refresh()

    def _udp_changed(self, state: str, text: str) -> None:
        if state == "failed":
            self.source.udp = None
            self.with_udp.blockSignals(True)
            self.with_udp.setChecked(False)
            self.with_udp.blockSignals(False)
        self.refresh()

    def accept(self) -> None:
        name = self.edit.text().strip()
        self.settings.value.show_ports = self.ports.isChecked()
        self.ctl.programs.watch(name, self.chosen(), sorted(self._off), self.keep.isChecked())
        super().accept()
