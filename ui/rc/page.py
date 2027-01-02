"""The Path page (verdict, paths, detail and inspector, in three views) and the Outages page."""

from __future__ import annotations

from typing import List, Optional, Set

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
                               QMenu, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from core.alerts import AlertRule, AlertStats
from core.rc.actions import (HOP, ROW, SEGMENT, PathObject, find_object, hop_key, row_key, verb, verbs_for)
from core.rc.conns import same_program
from core.rc.crosspath import far_state
from core.rc.describe import telling_hop, trace_of
from core.rc.ipclass import lookup_allowed
from core.rc.model import (ORIGIN_MAIN, ROW_MAIN, SEG_DISH, SEG_GATEWAY, SEG_INTERNET, HopView, PathSnapshot, Verdict,
                           compute_stats)
from core.rc.names import clean_host, program_title
from core.rc.outages import fmt_duration, fmt_time, segment_label
from core.rc.rowgroups import stale
from core.rc.simple_text import simple_verdict
from core.rc.tracetext import format_trace, trace_from_row
from core.rc.verdict import STATE_MEASURING, STATE_SILENT
from ui.rc import theme
from ui.rc.alerts import RuleDialog
from ui.rc.city_view import SimpleView, simple_label
from ui.rc.compact_view import CompactView
from ui.rc.detail import DetailPanel
from ui.rc.dialogs import AddProgramDialog, ConnectionsDialog, LookupDialog, PcDialog, TraceDialog
from ui.rc.inspector import Inspector
from ui.rc.path_view import PathView
from ui.rc.verdict_panel import VerdictPanel

MAX_RECENT = 15


class PathPage(QWidget):
    copy_report = Signal()
    open_settings = Signal()
    export_rows = Signal(list)                  # row ids
    headline = Signal()                         # the view changed, and with it the wording of the verdict
    said = Signal(str)                          # a line for the status bar
    notify = Signal(str, str)
    rules_changed = Signal()

    def __init__(self, controller, settings_store, alerts=None, dossier=None, udp=None, parent=None):
        super().__init__(parent)
        self.ctl, self.settings = controller, settings_store
        self.alerts, self.dossier, self.udp = alerts, dossier, udp
        if udp is not None:
            udp.changed.connect(self._udp_changed)
        self._snap: Optional[PathSnapshot] = None
        self._verdict: Optional[Verdict] = None
        self._clear_watch: Set[str] = set()     # rows the user wants to hear about when they are clear again
        self._windows: List[QDialog] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.verdict = VerdictPanel()
        self.path = PathView()
        self.compact = CompactView()
        self.simple = SimpleView()
        self.detail = DetailPanel()
        self.inspector = Inspector(controller)
        root.addWidget(self.verdict)
        root.addWidget(self.path, 100)          # as tall as its rows need; the panels below take what is left
        root.addWidget(self.compact, 100)
        root.addWidget(self.simple, 1)
        self.bottom = QWidget()
        bl = QHBoxLayout(self.bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(12)
        bl.addWidget(self.detail, 860)
        bl.addWidget(self.inspector, 544)
        self.bottom.setMinimumHeight(216)
        root.addWidget(self.bottom, 1)

        self.verdict.copy_report.connect(self.copy_report)
        self.verdict.open_settings.connect(self.open_settings)
        self.verdict.add_requested.connect(self.add)
        self.verdict.lookup_requested.connect(self.look_up)
        self.verdict.view_changed.connect(self.set_view)
        self.verdict.stale_toggled.connect(self._hide_stale)
        self.verdict.set_recent(self.settings.value.recent)
        for w in (self.path, self.compact, self.simple):
            w.selected.connect(self.select)
            w.context.connect(self._menu)
        self.path.toggle_paused.connect(lambda k: self.run("pause_hop", k))
        self.path.show_hops.connect(lambda rid: self.run("toggle_hops", row_key(rid)))
        self.compact.ticks_changed.connect(self._show_detail)
        self.compact.opened = self.path.expanded        # closed rows opened in one view are open in the other
        self.compact.fold_toggled.connect(self._toggle_fold)
        self.inspector.action.connect(self.run)
        self.simple.action.connect(self._simple_action)
        self.set_view(self.settings.value.view, save=False)

    # ------------------------------------------------------------------ data
    def set_view(self, view: str, save: bool = True) -> None:
        self.view = view
        self.verdict.set_view(view)
        self.path.setVisible(view == "technical")
        self.compact.setVisible(view == "compact")
        self.bottom.setVisible(view != "simple")
        self.simple.setVisible(view == "simple")
        if save and self.settings.value.view != view:
            self.settings.value.view = view
            self.settings.save()
        self._paint()
        self.headline.emit()

    def update_data(self, snap: PathSnapshot, verdict: Verdict) -> None:
        self._snap, self._verdict = snap, verdict
        self._check_alerts(snap, verdict)
        self._check_clear(snap)
        self._paint()

    def redraw(self) -> None:
        """Show a change at once instead of at the next probe."""
        r = self.ctl.rebuild()
        if r is not None:
            self._snap, self._verdict = r
            self._paint()

    def _paint(self) -> None:
        snap, v = self._snap, self._verdict
        if snap is None or v is None:
            return
        interval = self.ctl.engine.cfg.interval_s
        self.verdict.show_verdict(v, snap.ts, simple_verdict(v, snap) if self.view == "simple" else None)
        self.path.badges = self._badges(snap)
        self.path.show_ports = self.settings.value.show_ports
        hide = self.settings.value.hide_stale
        self.path.hide_stale = self.compact.hide_stale = self.simple.canvas.hide_stale = hide
        self.verdict.set_stale(hide or any(r.program for r in snap.rows), hide, sum(1 for r in snap.rows if stale(r)))
        self.path.update_data(snap, v, interval)       # also decides what is selected until the user picks something
        key = self.path.selected_key()
        if self.view == "compact":
            self.compact.update_data(snap, v, key, interval)
        elif self.view == "simple":
            self.simple.update_data(snap, v, key)
        if self.view != "simple":
            self._show_detail()
            self.inspector.show_object(find_object(key, snap), snap, v)

    def _interval_of(self, obj: Optional[PathObject]) -> float:
        if obj is not None and obj.kind == ROW and obj.row.origin != ORIGIN_MAIN:
            return self.settings.value.ping_interval_ms / 1000.0
        return self.ctl.engine.cfg.interval_s

    def _show_detail(self) -> None:
        snap, v = self._snap, self._verdict
        if snap is None:
            return
        key = self.path.selected_key()
        obj = find_object(key, snap)
        trace = trace_of(obj, snap, v) if obj is not None else None
        if trace is not None and self.view == "compact" and trace.hop is not None:
            names = {ln[0]: ln[1] for ln in self.compact.lines}
            others = [(names[ln[0]], ln[5].samples) for ln in self.compact.lines
                      if ln[0] in self.compact.ticked and ln[0] != key]
            if len(others) > 1:
                trace.other = others
            elif others:
                hop = self.compact.hop_of(next(k for k in names if k in self.compact.ticked and k != key))
                trace.compare, trace.compare_label = hop, others[0][0]
            else:
                trace.compare = None
        interval = self._interval_of(obj)
        self.detail.show_trace(trace, snap, interval, max(30.0, self.settings.value.graph_points * interval))

    def select(self, key: str) -> None:
        self.path.select(key)
        self._paint()

    # ------------------------------------------------------------------ add and look up
    def add(self, text: str) -> None:
        text = text.strip()
        self.verdict.set_hint("")
        src = self.ctl.programs.source
        host = clean_host(text)
        is_program = text.lower().endswith(".exe") or host is None or (
            "." not in text and ":" not in text and any(same_program(text, p) for p in src.programs()))
        if is_program:
            if "/" in text or "@" in text:
                self.verdict.set_hint("That is not a host name, an address or a program.")
                return
            self.add_program(text)
            return
        if host == self.settings.value.target:
            rid = ROW_MAIN
        else:
            known = {s.host: s.id for s in self.ctl.paths.specs()}
            rid = known.get(host)
            if rid is None:
                spec = self.ctl.paths.add(host)
                if spec is None:
                    self.verdict.set_hint("NetPulse watches 40 destinations at most. Remove one first.")
                    return
                rid = spec.id
                self.ctl.save_rows()
        self._remember(text)
        self.verdict.add_edit.clear()
        self.redraw()
        self.select(row_key(rid))

    def _remember(self, text: str) -> None:
        r = [text] + [x for x in self.settings.value.recent if x.lower() != text.lower()]
        self.settings.value.recent = r[:MAX_RECENT]
        self.settings.save()
        self.verdict.set_recent(self.settings.value.recent)

    def add_program(self, program: str = "") -> None:
        d = AddProgramDialog(self.ctl, self.settings, self.udp, program, self)
        if d.exec() == QDialog.DialogCode.Accepted:
            self._remember(d.edit.text().strip())
            self.verdict.add_edit.clear()
            self.redraw()
            first = next((s.id for s in self.ctl.paths.specs() if s.program
                          and same_program(s.program, d.edit.text())), None)
            if first:
                self.select(row_key(first))
            else:
                self.verdict.set_hint(f"Watching {program_title(d.edit.text().strip())}. Its servers get a row as soon as "
                                      "it connects.")
        d.deleteLater()

    def _udp_changed(self, state: str, text: str) -> None:
        """The helper can stop long after the window that started it was closed: never let that pass silently."""
        src = self.ctl.programs.source
        if state == "failed":
            if src.udp is self.udp:
                src.udp = None
            self.verdict.set_hint(text)

    def look_up(self, text: str) -> None:
        host = clean_host(text)
        if host is None:
            self.verdict.set_hint("That is not a host name or an address.")
            return
        self.verdict.set_hint("")
        self._remember(text)
        self._lookup(host)

    def _open(self, d: QDialog) -> QDialog:
        """Windows that only show something stay open beside the path."""
        d.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._windows.append(d)
        d.destroyed.connect(lambda *_: self._windows.remove(d) if d in self._windows else None)
        d.show()
        return d

    def _lookup(self, target: str) -> QDialog:
        return self._open(LookupDialog(self.ctl, self.settings, self.dossier, target, self))

    # ------------------------------------------------------------------ actions
    def _menu(self, key: str, pos) -> None:
        m = self.build_menu(key)
        if m is not None:
            m.exec(pos)
            m.deleteLater()

    def build_menu(self, key: str) -> Optional[QMenu]:
        """Every verb of the object, from the one registry, in the words of the current view."""
        obj = find_object(key, self._snap) if self._snap is not None else None
        if obj is None:
            return None
        obj.expanded = obj.kind == SEGMENT and self.path.is_expanded(key)
        simple = self.view == "simple"
        m = QMenu(self)
        group = None
        for v in verbs_for(obj):
            if simple and v.id in ("label", "expand", "rename_segment", "watch_hop", "explain_trunk"):
                continue
            if group is not None and v.group != group:
                m.addSeparator()
            group = v.group
            if v.id == "label":
                self._label_menu(m, obj)
                continue
            text = simple_label(v.id, obj) if simple else v.label(obj)
            a = QAction(text + (f"\t{v.hint}" if v.hint and not simple else ""), m)
            a.setEnabled(v.enabled(obj))
            a.triggered.connect(lambda _=False, x=v.id: self._simple_action(x, key) if simple else self.run(x, key))
            m.addAction(a)
        if obj.kind == HOP and not simple and self.path.is_expanded(key):
            m.addSeparator()
            m.addAction("Collapse this stretch").triggered.connect(lambda: self.path.toggle_group(key))
        return m

    def _label_menu(self, m: QMenu, obj: PathObject) -> None:
        sub = m.addMenu("Label this hop as")
        for seg in (SEG_GATEWAY, SEG_DISH, SEG_INTERNET):
            a = sub.addAction(self._snap.segment_name(seg).title())
            a.setCheckable(True)
            a.setChecked(obj.hop.segment == seg)
            a.triggered.connect(lambda _=False, s=seg: self._set_label(obj.hop, s))
        if obj.hop.label_source == "override":
            sub.addSeparator()
            sub.addAction("Clear my label").triggered.connect(lambda: self._set_label(obj.hop, None))

    def _set_label(self, hop: HopView, seg: Optional[str]) -> None:
        self.settings.set_override(f"ip:{hop.ip}" if hop.ip else f"ttl:{hop.ttl}", seg or "")

    def _hide_stale(self, on: bool) -> None:
        self.settings.value.hide_stale = on
        self.settings.save()
        row = self._snap.row(self.path.selected_key().split("|")[1]) if self._snap and "|" in self.path.selected_key() else None
        if on and row is not None and stale(row):       # do not keep describing something that is out of sight
            self.path.select("", picked=False)
            self.path.follow_verdict()
        self._paint()

    def _toggle_fold(self, key: str) -> None:
        self.path.toggle_fold(key)
        self._paint()

    def _simple_action(self, vid: str, key: str) -> None:
        obj = find_object(key, self._snap) if self._snap is not None else None
        if vid == "alert" and obj is not None and obj.kind == ROW and simple_label(vid, obj).endswith("clears"):
            self._clear_watch.add(obj.row.id)
            self.said.emit(f"You will get a message when the road to {obj.row.name} is clear again")
            return
        self.run(vid, key)

    def run(self, vid: str, key: str) -> None:
        """Carry out one verb on one object."""
        obj = find_object(key, self._snap) if self._snap is not None else None
        if obj is None or not verb(vid).enabled(obj):
            return
        getattr(self, "do_" + vid)(obj)

    def do_local(self, _o) -> None:
        self._open(PcDialog(self.ctl, self.settings, self._snap, self))

    def do_public(self, _o) -> None:
        self._open(PcDialog(self.ctl, self.settings, self._snap, self, find=True))

    def do_toggle_hops(self, o: PathObject) -> None:
        if o.row.traced:
            self.ctl.paths.hide_hops(o.row.id)
        else:
            why = self.ctl.paths.show_hops(o.row.id)
            self.verdict.set_hint(why)
            if why:
                return
        self.ctl.save_rows()
        self.redraw()

    def do_lookup_host(self, o: PathObject) -> None:
        self._lookup(o.row.host)

    def do_lookup_hop(self, o: PathObject) -> None:
        self._lookup(o.hop.ip)

    def do_who_runs(self, o: PathObject) -> None:
        ips = [h.ip for h in o.hops if h.ip and lookup_allowed(h.ip)] or [h.ip for h in o.hops if h.ip and (
            self.ctl.owner_name(h.ip) if self.ctl.facts is not None else False)]
        if ips:
            self._lookup(ips[-1])
        else:
            QMessageBox.information(self, "Who runs this stretch", "Every address on this stretch is private, so no "
                                    "public register lists it. It belongs to your own network or your provider.")

    def do_connections(self, o: PathObject) -> None:
        def ports(on: bool) -> None:
            self.settings.value.show_ports = on
            self.settings.save()
            self._paint()
        self._open(ConnectionsDialog(self.ctl, self.settings, o.row, ports, self))

    def _trace_name(self, o: PathObject) -> str:
        r = o.row
        return r.host if r.host != r.ip else (self.ctl.quick_facts(r.ip).rdns or r.host)

    def do_trace(self, o: PathObject) -> None:
        d = TraceDialog.for_row(self.ctl.engine.prober, o.row, self._trace_name(o), self)
        self._open(d)
        d.run()

    def do_copy_trace(self, o: PathObject) -> None:
        d = TraceDialog.for_row(self.ctl.engine.prober, o.row, self._trace_name(o), self)
        t = trace_from_row(o.row, self._trace_name(o))
        self._open(d)
        if t is None:                               # a ping-only row has no hops yet: find them once, then copy
            d.copy_when_done = True
            d.run()
        else:
            d.show_trace(t)
            d.copy()

    def trace_text(self, rid: str) -> str:
        row = self._snap.row(rid) if self._snap is not None else None
        t = trace_from_row(row) if row is not None else None
        return format_trace(t) if t else ""

    def do_export(self, o: PathObject) -> None:
        self.export_rows.emit([o.row.id])

    def do_pause_row(self, o: PathObject) -> None:
        self.ctl.paths.set_paused(o.row.id, not o.row.paused)
        self.ctl.save_rows()
        self.redraw()

    def do_keep_row(self, o: PathObject) -> None:
        self.ctl.paths.set_keep(o.row.id, not o.row.keep)
        self.redraw()

    def do_rename_row(self, o: PathObject) -> None:
        name, ok = QInputDialog.getText(self, "Rename", "Name for this row:", QLineEdit.EchoMode.Normal, o.row.name)
        if ok:
            self.ctl.paths.rename(o.row.id, name)
            self.ctl.save_rows()
            self.redraw()

    def do_remove_row(self, o: PathObject) -> None:
        self.ctl.remove_row(o.row.id)
        self._clear_watch.discard(o.row.id)
        self.path.select("", picked=False)
        self.path.follow_verdict()
        self.redraw()

    def do_copy_address(self, o: PathObject) -> None:
        QGuiApplication.clipboard().setText(o.ip or "")
        self.said.emit(f"{o.ip} copied to the clipboard")

    def do_pause_hop(self, o: PathObject) -> None:
        """Saved, so a router that never answers stays quiet across restarts."""
        o.hop.paused = self.settings.toggle_paused(o.hop.pause_key)
        self._paint()                               # show it at once; the engine skips it from its next round

    def do_watch_hop(self, o: PathObject) -> None:
        name = f"Hop {o.hop.ttl} ({self._snap.segment_name(o.hop.segment).title()})"
        spec = self.ctl.paths.add(o.hop.ip, name)
        if spec is None:
            self.verdict.set_hint("NetPulse watches 40 destinations at most. Remove one first.")
            return
        self.ctl.save_rows()
        self.redraw()
        self.select(row_key(spec.id))

    def do_expand(self, o: PathObject) -> None:
        self.path.toggle_group(o.key)
        self._paint()

    def do_rename_segment(self, _o) -> None:
        now = self._snap.segment_name(SEG_DISH).title()
        name, ok = QInputDialog.getText(self, "Rename", "Name for this stretch (empty = automatic):",
                                        QLineEdit.EchoMode.Normal, self.settings.value.dish_label or now)
        if ok:
            self.settings.value.dish_label = name.strip()[:20]
            self.settings.save()
            self.redraw()

    def do_explain_trunk(self, _o) -> None:
        QMessageBox.information(self, "Shared trunk", "Every path starts the same way: this PC, your router, your "
                                "provider. NetPulse draws those hops once and calls them the trunk.\n\nTrouble on the trunk "
                                "hits everything you do. Trouble in one row, past the trunk, belongs to that destination.")

    def do_alert(self, o: PathObject) -> None:
        if self.alerts is None:
            return
        if o.kind == ROW:
            target, name = row_key(o.row.id), o.row.name
        else:
            h = telling_hop(o, self._verdict)
            if h is None or not h.ip:
                return
            target, name = f"hop|ip:{h.ip}", f"Hop {h.ttl} ({h.ip})"
        rule = AlertRule(f"{name} is losing packets", "loss_pct", ">", 10.0, cooldown_sec=300, target=target,
                         target_name=name)
        d = RuleDialog(rule, self.alert_targets(), self)
        if d.exec() == QDialog.DialogCode.Accepted:
            self.alerts.add_rule(d.rule())
            self.rules_changed.emit()
            self.said.emit(f"Alert added for {name}")
        d.deleteLater()

    # ------------------------------------------------------------------ alerts
    def alert_targets(self) -> list:
        return [(row_key(r.id), r.name) for r in (self._snap.rows if self._snap is not None else [])]

    @staticmethod
    def _stats(h: HopView) -> AlertStats:
        st = compute_stats(h.samples[-60:])
        last = h.samples[-1].rtt_ms if h.samples and h.samples[-1].ok else None
        return AlertStats(last, st.avg_rtt, st.min_rtt, st.max_rtt, st.jitter, _stddev(h), st.loss_pct)

    def _check_alerts(self, snap: PathSnapshot, v: Verdict) -> None:
        if self.alerts is None or v.kind == "measuring":
            return
        for r in snap.rows:
            st = far_state(r)
            if r.target is None or r.idle or r.cut_ttl is not None or len(r.target.samples) < 10 \
                    or st.state in (STATE_SILENT, STATE_MEASURING):
                continue                            # no information, or the outage notice already covers it
            self.alerts.check(self._stats(r.target), r.name, row_key(r.id), general=r.origin != ORIGIN_MAIN)
        wanted = {x.target for x in self.alerts.rules if x.target.startswith("hop|ip:")}
        if not wanted:
            return
        seen = set()
        for h in [h for r in snap.rows for h in r.hops]:
            t = f"hop|ip:{h.ip}"
            if t in wanted and t not in seen and not h.paused and not h.closed and len(h.samples) >= 10:
                seen.add(t)
                self.alerts.check(self._stats(h), f"Hop {h.ttl} ({h.ip})", t, general=False)

    def _badges(self, snap: PathSnapshot) -> Set[str]:
        if self.alerts is None:
            return set()
        active = self.alerts.active_targets()
        out = {t for t in active if t.startswith("row|")}
        for r in snap.rows:
            for h in r.hops:
                if f"hop|ip:{h.ip}" in active:
                    out.add(hop_key(ROW_MAIN if h.ttl <= snap.trunk else r.id, h.ttl))
        return out

    def _check_clear(self, snap: PathSnapshot) -> None:
        for rid in list(self._clear_watch):
            r = snap.row(rid)
            if r is None:
                self._clear_watch.discard(rid)
            elif r.cut_ttl is None and far_state(r).good:
                self._clear_watch.discard(rid)
                self.notify.emit("NetPulse", f"{r.name} is clear again.")


def _stddev(h: HopView) -> Optional[float]:
    import statistics
    rtts = [s.rtt_ms for s in h.samples[-60:] if s.ok and s.rtt_ms is not None]
    return statistics.pstdev(rtts) if len(rtts) > 1 else None


class OutagePanel(QWidget):
    copy_report = Signal()
    open_settings = Signal()

    COLS = ["START", "DURATION", "FAILING SEGMENT", "WHAT HAPPENED", "STATE"]

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.ctl = controller
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)
        head = QHBoxLayout()
        t = QLabel("DISCONNECT LOG")
        theme.style(t, theme.mono(10, True), theme.CYAN)
        head.addWidget(t)
        self.count = QLabel("")
        self.count.setStyleSheet(f"color: {theme.DIM};")
        head.addWidget(self.count)
        head.addStretch()
        self.copy_btn = QPushButton("Copy report")
        self.copy_btn.setObjectName("primary")
        self.copy_btn.clicked.connect(self.copy_report)
        self.clear_btn = QPushButton("Clear log")
        self.clear_btn.clicked.connect(self._clear)
        head.addWidget(self.copy_btn)
        head.addWidget(self.clear_btn)
        self.settings_btn = QPushButton("Settings")
        self.settings_btn.clicked.connect(self.open_settings)
        head.addWidget(self.settings_btn)
        root.addLayout(head)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(True)
        self.table.setColumnWidth(0, 170)
        self.table.setColumnWidth(1, 120)
        self.table.setColumnWidth(2, 160)
        self.table.setColumnWidth(3, 480)
        root.addWidget(self.table, 1)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setMinimumHeight(40)
        self.detail.setStyleSheet(f"color: {theme.TEXT}; background: {theme.PANEL}; border: 1px solid {theme.BORDER}; "
                                  "padding: 6px 8px;")
        self.table.itemSelectionChanged.connect(self._show_detail)
        root.addWidget(self.detail)
        self.empty = QLabel("No outages recorded yet. Outages appear here while NetPulse is running and survive restarts.")
        self.empty.setStyleSheet(f"color: {theme.DIM};")
        root.addWidget(self.empty)
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._refresh_open)
        self._tick.start(1000)
        self.refresh()

    def _clear(self) -> None:
        r = QMessageBox.question(self, "Clear log", "Delete every recorded outage from this PC?",
                                 QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                 QMessageBox.StandardButton.No)
        if r == QMessageBox.StandardButton.Yes:
            self.ctl.store.clear()
            self.refresh()

    def refresh(self) -> None:
        rows = self.ctl.store.list(200)
        now = self.ctl.clock()
        cur = self.table.currentRow()
        keep_id = self.table.item(cur, 0).data(Qt.ItemDataRole.UserRole) if cur >= 0 and self.table.item(cur, 0) else None
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for i, o in enumerate(rows):
            seg_col = theme.SEG_COLORS.get(o.segment, theme.DIM)
            state = "ONGOING" if o.open else ("INTERRUPTED" if o.interrupted else "ENDED")
            vals = [fmt_time(o.start_ts), fmt_duration(o.duration(now)), segment_label(o.segment), o.headline, state]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if j == 2:
                    it.setForeground(QColor(seg_col))
                if j == 4:
                    it.setForeground(QColor(theme.FAIL if o.open else theme.DIM))
                if j in (0, 1):
                    it.setFont(theme.mono(9.5))
                it.setToolTip(o.explanation)
                it.setData(Qt.ItemDataRole.UserRole, o.id)
                self.table.setItem(i, j, it)
        if keep_id is not None:
            for i, o in enumerate(rows):
                if o.id == keep_id:
                    self.table.setCurrentCell(i, 0)
        self.table.blockSignals(False)
        self._show_detail()
        self.count.setText(f"{len(rows)} recorded")
        self.empty.setVisible(not rows)

    def _show_detail(self) -> None:
        it = self.table.currentItem()
        self.detail.setText(it.toolTip() if it is not None else "Select an outage to see what NetPulse concluded.")

    def _refresh_open(self) -> None:
        if not self.isVisible():
            return
        for i in range(self.table.rowCount()):
            it = self.table.item(i, 4)
            if it is not None and it.text() == "ONGOING":
                self.refresh()
                return
