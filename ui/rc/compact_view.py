"""Every destination as one line of a table. Ticked lines are drawn together on the graph below."""

from __future__ import annotations

from typing import Dict, List, Optional, Set

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QScrollArea, QSizePolicy, QWidget

from core.rc.actions import row_key, trunk_key
from core.rc.model import (KIND_DEGRADED, KIND_OUTAGE, ORIGIN_DNS, ROW_MAIN, HopView, PathSnapshot, RowView, Verdict)
from core.rc.rowgroups import FOLD, GROUP, arrange, closed_text, short_name
from core.rc.verdict import STATE_DOWN, STATE_LOSSY, STATE_MEASURING, STATE_SILENT
from ui.rc import theme
from ui.rc.path_view import AL, CellModel, cell_model, fmt_ms
from ui.rc.widgets import ascii_elide, paint_spark, paint_vfd

HEAD_H, LINE_H, FOOT_H = 31, 51, 30
LEFT = 42
# column, width when there is room, width in the smallest window (texts that must be readable keep their space)
COLS = (("DESTINATION", 250, 126), ("ADDRESS", 170, 125), ("MODE", 150, 138), ("LAST", 90, 66), ("AVG", 80, 62),
        ("JITTER", 80, 62), ("LOSS", 150, 108), ("LAST 60 S", 240, 80), ("STATE", 154, 125))
WIDE_W, MIN_W = LEFT + sum(c[1] for c in COLS), LEFT + sum(c[2] for c in COLS)


def column_widths(total: float) -> Dict[str, float]:
    if total >= WIDE_W:
        return {n: wide * (total - LEFT) / (WIDE_W - LEFT) for n, wide, _ in COLS}
    k = max(0.0, (total - MIN_W) / (WIDE_W - MIN_W))
    return {n: small + (wide - small) * k for n, wide, small in COLS}


class _Table(QWidget):
    def __init__(self, view: "CompactView"):
        super().__init__()
        self.view = view
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Destinations")

    def paintEvent(self, _e):
        self.view.paint(self)

    def mousePressEvent(self, e):
        i = self.view.line_at(e.position().y())
        if i is None or e.button() != Qt.MouseButton.LeftButton:
            return
        key = self.view.lines[i][0]
        if key.startswith(FOLD):
            self.view.fold_toggled.emit(key)
        elif key.startswith(GROUP):
            return
        elif e.position().x() < 36:
            self.view.toggle(key)
        else:
            self.view.selected.emit(key)

    def contextMenuEvent(self, e):
        i = self.view.line_at(e.pos().y())
        if i is not None and self.view.lines[i][5] is not None:
            key = self.view.lines[i][0]
            self.view.selected.emit(key)
            self.view.context.emit(key, e.globalPos())

    def keyPressEvent(self, e):
        keys = [k for k, *_ in self.view.lines if not k.startswith(GROUP)]
        if self.view.current not in keys:
            return super().keyPressEvent(e)
        i = keys.index(self.view.current)
        if e.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            i = max(0, min(len(keys) - 1, i + (1 if e.key() == Qt.Key.Key_Down else -1)))
            self.view.selected.emit(keys[i])
            i = next(n for n, ln in enumerate(self.view.lines) if ln[0] == keys[i])
            self.view.ensureVisible(10, HEAD_H + i * LINE_H + LINE_H // 2, 0, LINE_H)
        elif e.key() == Qt.Key.Key_Space:
            (self.view.fold_toggled.emit if keys[i].startswith(FOLD) else self.view.toggle)(keys[i])
        elif keys[i].startswith(FOLD):
            super().keyPressEvent(e)
        elif e.key() == Qt.Key.Key_Menu:
            i, key = next((n, ln[0]) for n, ln in enumerate(self.view.lines) if ln[0] == keys[i])
            self.view.context.emit(key, self.mapToGlobal(QPointF(60, HEAD_H + i * LINE_H + 30).toPoint()))
        else:
            super().keyPressEvent(e)


class CompactView(QScrollArea):
    selected = Signal(str)
    context = Signal(str, object)
    ticks_changed = Signal()
    fold_toggled = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setWidgetResizable(False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(HEAD_H + 3 * LINE_H)
        self.table = _Table(self)
        self.setWidget(self.table)
        self.lines: List[tuple] = []             # key, name, address, mode, model, hop, state text, colour
        self.ticked: Set[str] = {row_key(ROW_MAIN)}
        self.opened: Set[str] = set()
        self.hide_stale = False
        self.current = ""
        self._snap: Optional[PathSnapshot] = None
        self._interval = 1.0

    def toggle(self, key: str) -> None:
        (self.ticked.discard if key in self.ticked else self.ticked.add)(key)
        self.table.update()
        self.ticks_changed.emit()

    def line_at(self, y: float) -> Optional[int]:
        i = int((y - HEAD_H) // LINE_H)
        return i if y >= HEAD_H and 0 <= i < len(self.lines) else None

    def hop_of(self, key: str) -> Optional[HopView]:
        return next((ln[5] for ln in self.lines if ln[0] == key), None)

    # ------------------------------------------------------------------ data
    def _state(self, r: RowView, m: CellModel) -> tuple:
        if r.closed:
            return "NOT RUNNING" if r.exited else "CLOSED", theme.DIMMER
        if r.cut_ttl is not None and not r.local:
            return "CUT OFF", theme.DIM
        if r.paused:
            return "PAUSED", theme.DIMMER
        if r.error and not r.ip:
            return "NO ADDRESS", theme.WARN
        where = f" from hop {r.fault_ttl}" if r.fault_ttl and r.mapped else ""
        if m.state == STATE_SILENT:
            return "No ping reply", theme.DIM
        if m.state == STATE_DOWN:
            return "DOWN" + where, theme.FAIL
        if m.state == STATE_LOSSY:
            return "LOSS" + where, theme.WARN
        if m.slow:
            return "SLOW" + where, theme.WARN
        if m.state == STATE_MEASURING:
            return "WAIT", theme.INFO
        return "UP", theme.OK

    def update_data(self, snap: PathSnapshot, v: Verdict, selected: str, interval_s: float = 1.0) -> None:
        self._snap, self.current, self._interval = snap, selected, interval_s
        self.lines = []
        if snap.trunk:
            hops = [h for h in snap.hops if 1 <= h.ttl <= snap.trunk]
            bad = v.kind in (KIND_OUTAGE, KIND_DEGRADED) and v.row_id is None and v.ttl is not None and v.ttl <= snap.trunk
            ms = [cell_model(h) for h in hops]
            m = next((x for x in ms if bad and x.hop.ttl == v.ttl), None) or \
                next((x for x in reversed(ms) if x.state not in (STATE_SILENT, STATE_MEASURING)), ms[-1] if ms else None)
            if m is not None:
                text, col = ("CLEAN", theme.OK)
                if bad:
                    text, col = (f"DOWN at hop {v.ttl}", theme.FAIL) if v.kind == KIND_OUTAGE else \
                        (f"TROUBLE from hop {v.ttl}", theme.WARN)
                elif v.is_cant_tell:
                    text, col = "UNKNOWN", theme.DIM
                n = snap.trunk
                self.lines.append((trunk_key(), "Shared trunk", f"hops 1 to {n}" if n > 1 else "hop 1",
                                   "Shared by all traced", m, m.hop, text, col))
        for ln in arrange(snap.rows, snap.ts, self.opened, self.hide_stale):
            r = ln.row
            if ln.kind == GROUP:
                self.lines.append((f"{GROUP}|{ln.text}", ln.text, ln.note, "", None, None, "", theme.CYAN))
                continue
            if ln.kind == FOLD:
                self.lines.append((ln.key, ln.text, "", "Click to hide" if ln.opened else "Click to show", None, None, "",
                                   theme.DIM))
                continue
            if r.target is None:
                continue
            m = cell_model(r.target)
            text, col = self._state(r, m)
            mode = closed_text(r, snap.ts).capitalize() if r.closed else f"Traced, {len(r.hops)} hops" if r.mapped else "Traced" if r.traced else \
                "Watched by default" if r.origin == ORIGIN_DNS else "Ping only"
            name, addr = short_name(r, ln.grouped), r.ip or r.host
            if ln.grouped and name == addr:
                addr = r.what or "server"
            self.lines.append((row_key(r.id), name, addr, mode, m, r.target, text, col))
        self.ticked &= {ln[0] for ln in self.lines}
        h = HEAD_H + len(self.lines) * LINE_H + FOOT_H
        self.table.resize(max(MIN_W, self.viewport().width()), h)
        self.setMaximumHeight(h + 2)
        self.table.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.table.resize(max(MIN_W, self.viewport().width()), self.table.height())

    # ------------------------------------------------------------------ painting
    def paint(self, w: QWidget) -> None:
        p = QPainter(w)
        W = w.width()
        full = column_widths(W)
        xs: Dict[str, float] = {}
        x = float(LEFT)
        for n, w_ in full.items():
            xs[n] = x
            x += w_
        names = list(full)
        width = {n: w_ - 12 for n, w_ in full.items()}
        p.fillRect(w.rect(), QColor(theme.PANEL))
        p.fillRect(QRectF(0, 0, W, HEAD_H), QColor(theme.PANEL_HI))
        cap = theme.ui_font(8.2)
        cap.setLetterSpacing(cap.SpacingType.AbsoluteSpacing, 1.0)
        p.setFont(cap)
        p.setPen(QColor(theme.DIM))
        for n in names:
            p.drawText(QRectF(xs[n], 0, width[n] + 12, HEAD_H), AL, n)

        def text(n, y, s, font, col, h=LINE_H, span=0.0):
            p.setFont(font)
            p.setPen(QColor(col))
            w_ = width[n] + span
            p.drawText(QRectF(xs[n], y, w_, h), AL, ascii_elide(s, QFontMetrics(font), int(w_)))
        for i, (key, name, addr, mode, m, hop, state, col) in enumerate(self.lines):
            y = HEAD_H + i * LINE_H
            bg = "#0f3a44" if key == self.current else theme.PANEL_HI if i % 2 else theme.PANEL
            p.fillRect(QRectF(0, y, W, LINE_H), QColor(bg))
            p.setPen(QPen(QColor(theme.GRID), 1))
            p.drawLine(QPointF(0, y + 0.5), QPointF(W, y + 0.5))
            dead = col in (theme.DIM, theme.DIMMER)
            if m is None:                       # a program's heading, or its folded closed rows
                if not addr:                    # nothing beside it: "Ember Reach isn't running" may run on
                    text("DESTINATION", y, name, theme.ui_font(10.2, not key.startswith(FOLD)), col, span=width["ADDRESS"])
                else:
                    text("DESTINATION", y, name, theme.ui_font(10.2, True), col)
                text("ADDRESS", y, addr, theme.mono(8.8), theme.DIM, span=width["MODE"])
                text("MODE", y, mode, theme.ui_font(9.6), theme.CYAN)
                continue
            box = QRectF(8.5, y + 18.5, 13, 13)
            p.setPen(QPen(QColor(theme.CYAN if key in self.ticked else "#2c4150"), 1))
            p.setBrush(QColor(theme.CYAN if key in self.ticked else theme.BG))
            p.drawRect(box)
            p.setBrush(Qt.BrushStyle.NoBrush)
            if key in self.ticked:
                p.setPen(QPen(QColor(theme.BG), 2))
                p.drawPolyline([QPointF(11, y + 25), QPointF(14, y + 28), QPointF(19.5, y + 21.5)])
            mono, small = theme.mono(9.4), theme.mono(8.8)
            text("DESTINATION", y, name, theme.ui_font(10.2, True), theme.DIM if dead else theme.TEXT)
            text("ADDRESS", y, addr, small, theme.TEXT)
            text("MODE", y, mode, theme.ui_font(9.6), theme.DIM)
            quiet = m.state in (STATE_SILENT, STATE_MEASURING) or dead
            vcol = theme.DIM if quiet else m.color
            text("LAST", y, "--" if quiet or m.state == STATE_DOWN else fmt_ms(m.last_rtt), theme.mono(9.4, True), vcol)
            known = m.avg_rtt is not None and not quiet
            text("AVG", y, fmt_ms(m.avg_rtt) if known else "--", mono, theme.TEXT if known else theme.DIM)
            text("JITTER", y, f"{m.jitter:.1f}" if known and m.jitter is not None else "--", mono,
                 theme.TEXT if known else theme.DIM)
            loss = 100.0 if m.state == STATE_DOWN and not dead else m.loss
            text("LOSS", y, "--" if quiet else f"{loss:.0f}%", theme.mono(9, True), vcol)
            paint_vfd(p, xs["LOSS"] + 42, y + 21, max(20, width["LOSS"] - 52), 9,
                      None if quiet else min(1.0, loss / 50.0), vcol)
            r = QRectF(xs["LAST 60 S"], y + 10, width["LAST 60 S"] - 4, LINE_H - 20)
            pts = [(s.ts, s.rtt_ms if s.ok else None) for s in hop.samples[-90:]]
            if any(v is not None for _t, v in pts):
                paint_spark(p, r, theme.DIM if dead else m.color, pts, self._snap.ts, self._interval,
                            lost=theme.DIM if dead else theme.FAIL)
            else:
                text("LAST 60 S", y, "no data", theme.ui_font(9.2), theme.DIM)
            text("STATE", y, state, theme.ui_font(9.4, True), col)
        y = HEAD_H + len(self.lines) * LINE_H
        p.setPen(QPen(QColor(theme.GRID), 1))
        p.drawLine(QPointF(0, y + 0.5), QPointF(W, y + 0.5))
        p.setFont(theme.ui_font(9.4))
        p.setPen(QColor(theme.DIM))
        p.drawText(QRectF(13, y, W, FOOT_H), AL,
                   "Ticked rows are drawn on the graph below. Right-click a row for the same actions as in the full view.")
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawRect(0, 0, W - 1, w.height() - 1)
