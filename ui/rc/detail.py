"""Readouts and history graph of the selected thing."""

from __future__ import annotations

from typing import List, Optional, Tuple

from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout

from core.rc.describe import Trace
from core.rc.model import PathSnapshot, compute_stats
from ui.rc import theme
from ui.rc.inspector import Panel
from ui.rc.path_view import cell_model, fmt_ms
from ui.rc.widgets import PhosphorGraph, ReadoutCell

OVERLAY_COLORS = ("#c08cff", "#5aa9ff", "#ff8fb1", "#9be15d", "#ffe066", "#7fd6c2")


def _points(samples, t0: float) -> List[Tuple[float, Optional[float]]]:
    return [(s.ts, s.rtt_ms if s.ok else None) for s in samples if s.ts >= t0]


def _span(seconds: float) -> str:
    return f"{seconds / 60:.0f} MIN" if seconds >= 120 else f"{seconds:.0f} S"


class DetailPanel(Panel):
    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(11, 10, 11, 8)
        root.setSpacing(6)
        self.title = QLabel("SELECT A HOP OR A ROW")
        theme.style(self.title, theme.mono(8.5, True), theme.CYAN)
        root.addWidget(self.title)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.cells = {}
        for k in ("LAST", "AVERAGE", "BEST", "WORST", "JITTER", "LOSS"):
            c = ReadoutCell(k)
            self.cells[k] = c
            row.addWidget(c)
        root.addLayout(row)
        self.graph = PhosphorGraph(window_s=300.0)
        self.graph.setMinimumHeight(96)
        root.addWidget(self.graph, 1)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setStyleSheet(f"color: {theme.DIM}; font-size: 9pt;")
        root.addWidget(self.note)

    def show_trace(self, t: Optional[Trace], snap: PathSnapshot, interval_s: float, window_s: float) -> None:
        self.graph.window_s = window_s
        if t is None or t.hop is None:
            self.title.setText(t.title if t else "SELECT A HOP OR A ROW")
            for c in self.cells.values():
                c.set_value("--", theme.DIMMER)
            self.graph.set_series([], snap.ts, interval_s=interval_s)
            self.note.setText("Probes start here. Click a hop or a row to see its history.")
            return
        t0 = snap.ts - window_s
        recent = [s for s in t.hop.samples if s.ts >= t0]
        st = compute_stats(recent)
        m = cell_model(t.hop)
        self.title.setText(f"{t.title}   LAST {_span(window_s)}")
        quiet = not t.hop.ever_ok
        if t.cut:
            self.cells["LAST"].set_value("CUT OFF", theme.DIM)
        elif t.hop.closed:
            self.cells["LAST"].set_value("CLOSED", theme.DIMMER)
        elif t.hop.paused:
            self.cells["LAST"].set_value("PAUSED", theme.DIMMER)
        elif quiet:
            self.cells["LAST"].set_value("NO INFO", theme.DIMMER)
        elif st.consec_fail >= 2:
            self.cells["LAST"].set_value("NO REPLY", theme.FAIL)
        else:
            self.cells["LAST"].set_value(fmt_ms(st.last_rtt).replace("-- ms", "--"), m.color)
        for k, v in (("AVERAGE", st.avg_rtt), ("BEST", st.min_rtt), ("WORST", st.max_rtt), ("JITTER", st.jitter)):
            self.cells[k].set_value("--" if v is None else fmt_ms(v), theme.TEXT if v is not None else theme.DIMMER)
        lc = theme.FAIL if st.loss_pct >= 50 else (theme.WARN if st.loss_pct >= 10 else theme.OK)
        known = st.sent and not quiet
        self.cells["LOSS"].set_value(f"{st.loss_pct:.0f}%" if known else "--", lc if known and not t.cut else theme.DIMMER)
        color = m.color if m.color in (theme.WARN,) else theme.SEG_COLORS.get(t.segment, theme.OK)
        series, notes = [], [f"Solid: {t.label}."]
        if t.other:
            for i, (name, samples) in enumerate(t.other):
                series.append((OVERLAY_COLORS[i % len(OVERLAY_COLORS)], _points(samples, t0), False))
            names = ", ".join(f'<span style="color:{OVERLAY_COLORS[i % len(OVERLAY_COLORS)]};">{n}</span>'
                              for i, (n, _s) in enumerate(t.other))
            notes = [f'<span style="color:{color};">{t.label}</span>, {names}.']
        elif t.compare is not None:
            cc = theme.SEG_COLORS.get(t.compare.segment, theme.OK)
            if cc == color:
                cc = theme.CYAN
            series.append((cc, [p for p in _points(t.compare.samples, t0) if p[1] is not None], True))
            who = t.compare_label if "gateway" in t.compare_label else f"{t.compare_label}, for comparison"
            notes.append(f"Dashed: {who}.")
        series.append((color, _points(recent, t0), False))
        self.graph.set_series(series, snap.ts, interval_s=interval_s)
        if t.cut:
            notes.append("Cut off by the break on the shared trunk, not faulty itself.")
        elif t.hop.closed:
            notes.append("Not being pinged: the program closed its connection.")
        elif quiet and t.hop.total_sent >= 8:
            notes.append("It does not answer pings. That is not a fault.")
        elif t.hop.paused:
            notes.append("Paused: not being pinged.")
        notes.append("Red ticks along the bottom are lost probes.")
        self.note.setText(" ".join(notes))
