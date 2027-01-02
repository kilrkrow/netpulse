"""The hero: every path from this PC. Hops that all traced paths share are drawn once (the trunk); each destination then
gets its own row. Everything past a confirmed break is greyed out, because nothing there can be checked.

The whole picture is painted on one canvas from a list of tiles, each with a rectangle and the key of the object it stands
for (core/rc/actions.py). Clicks, menus, tooltips and arrow keys all go through that list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Set, Tuple

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QScrollArea, QSizePolicy, QToolTip, QWidget

from core.rc.actions import hop_key, pc_key, row_key, segment_key, trunk_key
from core.rc.model import (KIND_DEGRADED, KIND_OUTAGE, ORIGIN_DNS, ORIGIN_PROGRAM, ROW_MAIN, SEG_INTERNET, SEG_PC,
                           SEGMENT_NAMES, HopView, PathSnapshot, RowView, Verdict)
from core.rc.rowgroups import FOLD, GROUP, ROW, Line, arrange, closed_text, not_running, short_name
from core.rc.verdict import (STATE_DOWN, STATE_LOSSY, STATE_MEASURING, STATE_OK, STATE_SILENT, VerdictConfig,
                             assess_hop)
from ui.rc import theme
from ui.rc.widgets import ascii_elide, log_fraction, paint_spark, paint_vfd

RIBBON_H = 22
TOP = RIBBON_H + 10
TILE_H, TILE_W, GAP = 196, 138, 12
ROW_H, LIGHT_H, ROW_GAP, MARK_GAP = 66, 44, 8, 22
HEAD_W, CELL_W, CELL_GAP = 206, 150, 10
GROUP_H, FOLD_H = 20, 28
PANEL_TOP = TOP + TILE_H + 28
PANEL_MIN_H = 160
MAX_COLS = 6

AL = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
AR = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
AC = Qt.AlignmentFlag.AlignCenter

STATE_TEXT = {STATE_OK: "UP", STATE_LOSSY: "LOSS", STATE_DOWN: "DOWN", STATE_SILENT: "NO INFO",
              STATE_MEASURING: "WAIT"}


@dataclass
class CellModel:
    hop: HopView
    state: str = STATE_MEASURING
    slow: bool = False
    last_rtt: Optional[float] = None
    avg_rtt: Optional[float] = None
    loss: float = 0.0
    jitter: Optional[float] = None

    @property
    def seg(self) -> str:
        """Segment shown for this cell: a hop that never gave an address cannot honestly be placed."""
        h = self.hop
        if h.ttl >= 1 and not h.ip and not h.is_target:
            return "unmapped"
        return h.segment

    @property
    def pausable(self) -> bool:
        """A probed router hop the user may stop pinging (never this PC or the target)."""
        return self.hop.ttl >= 1 and not self.hop.is_target

    @property
    def color(self) -> str:
        if self.hop.paused:
            return theme.DIMMER
        if self.state == STATE_DOWN:
            return theme.FAIL
        if self.state == STATE_LOSSY or self.slow:
            return theme.WARN
        if self.state == STATE_SILENT:
            return theme.DIMMER
        if self.state == STATE_MEASURING:
            return theme.INFO
        return theme.OK

    @property
    def badge(self) -> str:
        if self.hop.paused:
            return "PAUSED"
        if self.state == STATE_OK and self.slow:
            return "SLOW"
        return STATE_TEXT.get(self.state, "")


def cell_model(h: HopView, cfg: Optional[VerdictConfig] = None) -> CellModel:
    if h.ttl == 0 and not h.is_target:
        return CellModel(h, STATE_OK)
    a = assess_hop(h, cfg or VerdictConfig())
    state = a.state
    if state == STATE_DOWN and not h.ever_ok:
        state = STATE_SILENT                    # never answered once: no information, not "down"
    return CellModel(h, state, a.elevated and state == STATE_OK, a.stats.last_rtt, a.stats.avg_rtt, a.stats.loss_pct,
                     a.stats.jitter)


def build_models(snap: PathSnapshot, cfg: Optional[VerdictConfig] = None) -> List[CellModel]:
    return [cell_model(h, cfg) for h in snap.hops]


def usual_rtt(h: HopView) -> Optional[float]:
    """What this hop normally took, from its last answers: shown as "was 24 ms" while it is cut off."""
    ok = [s.rtt_ms for s in h.samples if s.ok and s.rtt_ms is not None][-20:]
    return sorted(ok)[len(ok) // 2] if ok else None


def fmt_ms(v: Optional[float]) -> str:
    return "-- ms" if v is None else (f"{v:.0f} ms" if v >= 10 else f"{v:.1f} ms")


@dataclass
class Tile:
    kind: str                                   # "big" | "small" | "head" | "button" | "ribbon" | "panel"
    key: str
    rect: QRectF = field(default_factory=QRectF)
    model: Optional[CellModel] = None           # the hop whose figures are shown
    hops: List[HopView] = field(default_factory=list)
    row: Optional[RowView] = None
    cut: bool = False
    fault: bool = False
    text: str = ""
    tip: str = ""

    @property
    def group(self) -> bool:
        return len(self.hops) > 1


def _group_model(hops: List[HopView], fault_ttl: Optional[int]) -> CellModel:
    """A collapsed stretch shows the hop in trouble, else its far end, which every packet through it has to reach."""
    models = [cell_model(h) for h in hops]
    for m in models:
        if m.hop.ttl == fault_ttl:
            return m
    telling = [m for m in models if m.state not in (STATE_SILENT, STATE_MEASURING)]
    return telling[-1] if telling else models[-1]


def stretch_runs(hops: List[HopView], handoff: Optional[int]) -> List[Tuple[str, List[HopView]]]:
    """Consecutive hops of one segment. A silent hop between two hops of one segment belongs to that segment; the
    hand-off to the internet always stands alone."""
    segs: List[str] = []
    for i, h in enumerate(hops):
        seg = h.segment if h.ip or h.is_target else "unmapped"
        if seg == "unmapped":
            prev = next((s for s in reversed(segs) if s != "unmapped"), None)
            nxt = next((x.segment for x in hops[i + 1:] if x.ip), None)
            if prev is not None and prev == nxt:
                seg = prev
        segs.append(seg)
    runs: List[Tuple[str, List[HopView]]] = []
    for h, seg in zip(hops, segs):
        alone = handoff is not None and (h.ttl == handoff or (runs and runs[-1][1][-1].ttl == handoff))
        if runs and runs[-1][0] == seg and not alone:
            runs[-1][1].append(h)
        else:
            runs.append((seg, [h]))
    return runs


def row_groups(hops: List[HopView], room: int, fault_ttl: Optional[int]) -> List[List[HopView]]:
    """Fit a row's routers into `room` tiles. The hop where trouble starts always keeps its own tile."""
    if len(hops) <= room:
        return [[h] for h in hops]
    at = next((i for i, h in enumerate(hops) if h.ttl == fault_ttl), None)
    if at is None or room < 2:
        keep = max(0, room - 1)
        return [[h] for h in hops[:keep]] + [hops[keep:]]
    before, after = hops[:at], hops[at + 1:]
    left = room - 1
    if not after or left < 2:
        if not before or (after and left < 2):
            return ([before] if before and not after else []) + [[hops[at]]] + ([after] if after else [])
        keep = max(0, left - 1)
        return [[h] for h in before[:keep]] + [before[keep:]] + [[hops[at]]]
    if not before:
        keep = max(0, left - 1)
        return [[hops[at]]] + [[h] for h in after[:keep]] + [after[keep:]]
    return [before, [hops[at]], after]


class _Canvas(QWidget):
    def __init__(self, view: "PathView"):
        super().__init__()
        self.view = view
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Paths")
        self.keyboard = False                   # the focus ring shows once the keyboard is used

    def paintEvent(self, _e):
        self.view.paint(self)

    def mouseMoveEvent(self, e):
        t = self.view.tile_at(e.position())
        self.setCursor(Qt.CursorShape.PointingHandCursor if t is not None and t.kind != "panel"
                       else Qt.CursorShape.ArrowCursor)
        self.view.set_hover(t)

    def leaveEvent(self, _e):
        self.view.set_hover(None)

    def mousePressEvent(self, e):
        t = self.view.tile_at(e.position())
        self.keyboard = False
        if e.button() == Qt.MouseButton.LeftButton:
            self.view.pressed = t.key if t else None
            if t is not None:
                self.view.click(t)

    def contextMenuEvent(self, e):
        t = self.view.tile_at(QPointF(e.pos()))
        if t is not None:
            self.view.select(t.key)
            self.view.selected.emit(t.key)
            self.view.context.emit(t.key, e.globalPos())

    def mouseDoubleClickEvent(self, e):
        t = self.view.tile_at(e.position())
        # the first click may have opened a stretch: only act when the same hop is still under the pointer
        if t is not None and t.key == self.view.pressed and t.model is not None and not t.group \
                and t.model.pausable and e.button() == Qt.MouseButton.LeftButton:
            self.view.toggle_paused.emit(t.key)

    def keyPressEvent(self, e):
        self.keyboard = True
        if not self.view.key(e):
            super().keyPressEvent(e)

    def event(self, e):
        if e.type() == QEvent.Type.ToolTip:
            t = self.view.tile_at(QPointF(e.pos()))
            if t is not None and t.tip:
                QToolTip.showText(e.globalPos(), t.tip, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(e)


class PathView(QScrollArea):
    selected = Signal(str)                      # object key
    toggle_paused = Signal(str)
    context = Signal(str, object)
    show_hops = Signal(str)                     # row id

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(200)
        self.canvas = _Canvas(self)
        self.setWidget(self.canvas)
        self.tiles: List[Tile] = []
        self.expanded: Set[str] = set()         # "segment:<name>" in the trunk, "row:<id>" for a whole row
        self.badges: Set[str] = set()           # keys with an alert that fired recently
        self.pressed: Optional[str] = None
        self._links: List[Tuple[float, float, float, float, str, bool]] = []
        self._texts: List[Tuple[QRectF, str, str]] = []
        self._marks: List[Tuple[QRectF, str, str]] = []
        self._heads: List[Tuple[QRectF, str, str]] = []     # program headings: text, note
        self._hover: Optional[str] = None
        self._snap: Optional[PathSnapshot] = None
        self._verdict: Optional[Verdict] = None
        self._selected = ""
        self._picked = False                    # the user chose something: stop following the verdict
        self._interval = 1.0
        self.show_ports = False
        self.hide_stale = False

    # ------------------------------------------------------------------ data
    def update_data(self, snap: PathSnapshot, verdict: Verdict, interval_s: float = 1.0) -> None:
        self._snap, self._verdict, self._interval = snap, verdict, interval_s
        self._layout()

    def selected_key(self) -> str:
        return self._selected

    def select(self, key: str, picked: bool = True) -> None:
        self._selected = key
        self._picked = self._picked or picked
        self.canvas.update()

    def follow_verdict(self) -> None:
        self._picked = False
        self._layout()

    def _auto_select(self) -> None:
        """Until the user picks something, show what the verdict is about."""
        if self._snap is None:
            return
        keys = {t.key for t in self.tiles}
        if self._picked:
            if self._selected in keys or self._snap.row(self._selected.split("|")[1] if "|" in self._selected else ""):
                return
            self._picked = False                # what was selected is gone
        v = self._verdict
        want = row_key(ROW_MAIN)
        if v is not None and v.row_id:
            want = row_key(v.row_id)
        elif v is not None and v.kind in (KIND_OUTAGE, KIND_DEGRADED):
            want = next((t.key for t in self.tiles if t.fault and t.kind in ("big", "small")), want)
        self._selected = want if want in keys else row_key(ROW_MAIN)

    def click(self, t: Tile) -> None:
        if t.kind == "button":
            self.show_hops.emit(t.row.id)
            return
        if t.kind == "fold":
            self.toggle_fold(t.key)
            return
        if t.kind == "ribbon":
            if t.text in self.expanded:
                self.expanded.discard(t.text)
            self.select(t.key)
            self._layout()
            self.selected.emit(t.key)
            return
        self.select(t.key)
        if t.group:
            self.toggle_group(t.key)
        self.selected.emit(t.key)

    def group_id(self, key: str) -> str:
        """What opening this stretch is remembered as: a segment of the trunk, or a whole row."""
        _, _, rest = key.partition("|")
        rid, _, span = rest.partition("|")
        lo = int(span.split("-")[0]) if span else 0
        if self._snap is not None and lo <= self._snap.trunk:
            hop = self._snap.hop_by_ttl(lo)
            return f"segment:{hop.segment if hop else ''}"
        return f"row:{rid}"

    def toggle_group(self, key: str) -> None:
        gid = self.group_id(key)
        if gid in self.expanded:
            self.expanded.discard(gid)
        else:
            self.expanded.add(gid)
        self._layout()

    def toggle_fold(self, key: str) -> None:
        (self.expanded.discard if key in self.expanded else self.expanded.add)(key)
        self._layout()

    def is_expanded(self, key: str) -> bool:
        return self.group_id(key) in self.expanded

    def set_hover(self, t: Optional[Tile]) -> None:
        k = None if t is None else t.kind + t.key
        if k != self._hover:
            self._hover = k
            self.canvas.update()

    def tile_at(self, pos: QPointF) -> Optional[Tile]:
        for t in self.tiles:
            if t.rect.contains(pos):
                return t
        return None

    def key(self, e) -> bool:
        """Arrow keys walk the tiles, Enter opens a stretch, the menu key opens the actions."""
        nav = [t for t in self.tiles if t.kind in ("big", "small", "head", "fold")]
        cur = next((t for t in nav if t.key == self._selected), None)
        k = e.key()
        if cur is None or not nav:
            return False
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if cur.kind == "fold":
                self.toggle_fold(cur.key)
            elif cur.group:
                self.toggle_group(cur.key)
            elif cur.kind == "head" and not cur.row.traced:
                self.show_hops.emit(cur.row.id)
            return True
        if k == Qt.Key.Key_Menu:
            if cur.kind != "fold":
                self.context.emit(cur.key, self.canvas.mapToGlobal(cur.rect.center().toPoint()))
            return True
        d = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}.get(k)
        if d is None:
            return False
        c = cur.rect.center()

        def cost(t):
            o = t.rect.center()
            along = (o.x() - c.x()) * d[0] + (o.y() - c.y()) * d[1]
            across = abs(o.x() - c.x()) * abs(d[1]) + abs(o.y() - c.y()) * abs(d[0])
            return along + 3 * across if along > 1 else None
        best = min((t for t in nav if cost(t) is not None), key=cost, default=None)
        if best is not None:
            self.select(best.key)
            r = best.rect
            self.ensureVisible(int(r.center().x()), int(r.center().y()), int(r.width() / 2) + 8, int(r.height() / 2) + 8)
            self.selected.emit(best.key)
        return True

    # ------------------------------------------------------------------ layout
    def sizeHint(self) -> QSize:
        return QSize(1416, max(self.canvas.height(), TOP + TILE_H + 24))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout()

    def _layout(self) -> None:
        snap, v = self._snap, self._verdict
        if snap is None or not snap.hops:
            return
        self.tiles, self._links, self._texts, self._marks, self._heads = [], [], [], [], []
        bad = v is not None and v.kind in (KIND_OUTAGE, KIND_DEGRADED)
        cut = v.cut_ttl if v is not None else None
        rows = arrange(snap.rows, snap.ts, self.expanded, self.hide_stale)
        trunk = snap.trunk
        hops = [h for h in snap.hops if h.ttl >= 1]
        single = not rows or not trunk
        # ---- trunk tiles
        x = 1.0
        ribbon: List[Tuple[str, float, float, str, bool, str]] = []    # segment, x1, x2, group id, cut, key
        pc = next((h for h in snap.hops if h.ttl == 0), None)
        trunk_fault = v.ttl if bad and v.ttl is not None and v.ttl <= max(trunk, 0) else None
        if pc is not None:
            self.tiles.append(Tile("big", pc_key(), QRectF(x, TOP, TILE_W, TILE_H), cell_model(pc), [pc],
                                   fault=bad and v.ttl == 0))
            ribbon.append((SEG_PC, x, x + TILE_W, "", False, pc_key()))
            x += TILE_W + GAP
        y_link = TOP + 33
        prev_end = x - GAP
        in_trunk = [h for h in hops if h.ttl <= trunk]
        for seg, run in stretch_runs(in_trunk, snap.handoff_ttl):
            gid = f"segment:{seg}"
            parts = [run] if len(run) > 1 and gid not in self.expanded else [[h] for h in run]
            x1 = x
            for part in parts:
                m = _group_model(part, trunk_fault)
                lo, hi = part[0].ttl, part[-1].ttl
                key = hop_key(ROW_MAIN, lo) if lo == hi else segment_key(ROW_MAIN, lo, hi)
                is_cut = cut is not None and lo > cut
                self._links.append((prev_end, y_link, x, y_link, self._link_color(m, is_cut),
                                    is_cut or m.state == STATE_DOWN))
                fault = trunk_fault is not None and lo <= trunk_fault <= hi
                t = Tile("big", key, QRectF(x, TOP, TILE_W, TILE_H), m, part, snap.rows[0] if snap.rows else None,
                         is_cut, fault, tip=self._tip(part))
                self.tiles.append(t)
                if fault:
                    self._mark(t.rect, v.kind)
                prev_end = x + TILE_W
                x += TILE_W + GAP
            opened = gid if len(run) > 1 and gid in self.expanded else ""
            rkey = segment_key(ROW_MAIN, run[0].ttl, run[-1].ttl) if len(run) > 1 else hop_key(ROW_MAIN, run[0].ttl)
            ribbon.append((seg, x1, prev_end, opened, cut is not None and run[0].ttl > cut, rkey))
        trunk_end = prev_end
        # ---- rows
        y = float(TOP)
        if single:
            self._texts.append((QRectF(trunk_end + 30, TOP, 420, TILE_H), "Mapping the path...", theme.DIM))
            right = trunk_end + 460
        else:
            right = self._layout_rows(rows, trunk, trunk_end, y_link, cut, v if bad else None)
            net_cut = cut is not None and trunk >= cut
            # the part past the trunk: one internet bar, joined to an internet tile at the end of the trunk
            x1 = trunk_end + 2 * GAP + 8
            if ribbon and ribbon[-1][0] == SEG_INTERNET and not ribbon[-1][3]:
                x1 = ribbon.pop()[1]
            ribbon.append((SEG_INTERNET, x1, right, "", net_cut, trunk_key()))
        for seg, x1, x2, opened, is_cut, key in ribbon:
            self.tiles.append(Tile("ribbon", key, QRectF(x1, 0, x2 - x1, RIBBON_H), text=opened or seg, cut=is_cut,
                                   tip="Click to close this stretch again" if opened else ""))
        bottom = max([t.rect.bottom() for t in self.tiles] + [r.bottom() for r, _t, _c in self._marks])
        h = max(bottom, PANEL_TOP + PANEL_MIN_H, self.viewport().height() - 1)
        if not single:
            pw = trunk_end - 1
            self.tiles.append(Tile("panel", trunk_key(), QRectF(1, PANEL_TOP, max(pw, 288), h - PANEL_TOP), cut=False))
        self.canvas.resize(int(max(right + 1, self.viewport().width())), int(h + 1))
        self.setMaximumHeight(int(max(bottom, PANEL_TOP + PANEL_MIN_H)) + 2 + 10 * self.horizontalScrollBar().isVisible())
        self._auto_select()
        self.canvas.update()

    def _mark(self, r: QRectF, kind: str) -> None:
        self._marks.append((QRectF(r.left(), r.bottom() + 3, r.width(), 18),
                            "FAULT STARTS HERE" if kind == KIND_OUTAGE else "TROUBLE STARTS HERE",
                            theme.FAIL if kind == KIND_OUTAGE else theme.WARN))

    @staticmethod
    def _link_color(m: CellModel, cut: bool) -> str:
        return theme.DIM if cut else m.color

    @staticmethod
    def _tip(hops: List[HopView]) -> str:
        out = []
        for h in hops[:12]:
            out.append(f"Hop {h.ttl}: {h.ip or 'does not answer pings'}" + (f" ({h.hostname})" if h.hostname else ""))
        return "\n".join(out)

    def _layout_rows(self, lines: List[Line], trunk: int, trunk_end: float, y_link: float, cut: Optional[int],
                     bad: Optional[Verdict]) -> float:
        bus = trunk_end + 16
        hx = bus + 16
        cx = hx + HEAD_W + GAP
        avail = self.viewport().width() - 1 - cx
        room = max(3, min(MAX_COLS, int((avail + CELL_GAP) // (CELL_W + CELL_GAP))))
        plans = []
        for ln in lines:
            r = ln.row
            if ln.kind != ROW:
                plans.append((ln, r, [], None))
                continue
            mids = [h for h in r.hops if h.ttl > trunk and not h.is_target] if r.mapped else []
            fault = r.fault_ttl if (bad is not None or r.fault_ttl) else None
            groups = [[h] for h in mids] if f"row:{r.id}" in self.expanded else row_groups(mids, room - 1, fault)
            plans.append((ln, r, groups, fault))
        cols = max([3] + [len(g) + 1 for _l, _r, g, _f in plans])
        cw = max(float(CELL_W), (avail - (cols - 1) * CELL_GAP) / cols)
        right = cx + cols * cw + (cols - 1) * CELL_GAP
        last_x = right - cw
        y = float(TOP)
        ys = []
        for ln, r, groups, fault in plans:
            if ln.kind == GROUP:
                self._heads.append((QRectF(hx, y, right - hx, GROUP_H), ln.text, ln.note))
                y += GROUP_H + 4
                continue
            if ln.kind == FOLD:
                hint = "click to hide them" if ln.opened else "click to show them"
                self.tiles.append(Tile("fold", ln.key, QRectF(hx, y, HEAD_W, FOLD_H), text=ln.text, cut=ln.opened,
                                       tip=f"{ln.text[0].upper()}{ln.text[1:]} connections, {hint}"))
                y += FOLD_H + ROW_GAP
                continue
            tall = r.traced
            h = ROW_H if tall else LIGHT_H
            yc = y_link if not ys else y + h / 2
            row_cut = r.cut_ttl if r.cut_ttl is not None else (cut if cut is not None and not r.local else None)
            broken_trunk = row_cut is not None and row_cut <= trunk
            tm = cell_model(r.target) if r.target is not None else None
            quiet = tm is None or tm.state == STATE_SILENT or r.idle
            line = theme.DIM if broken_trunk or quiet else theme.OK
            ys.append((yc, line, broken_trunk or quiet or not tall))
            head = Tile("head", row_key(r.id), QRectF(hx, y, HEAD_W, h), tm, [], r, broken_trunk,
                        text=short_name(r, ln.grouped),
                        tip=f"{r.name}\n{r.host}" + (f"\n{r.ip}" if r.ip and r.ip != r.host else ""))
            self.tiles.append(head)
            self._links.append((bus, yc, hx, yc, line, broken_trunk or quiet))
            marked = None
            if r.mapped:
                end = hx + HEAD_W
                x = cx
                for g in groups:
                    m = _group_model(g, fault)
                    lo, hi = g[0].ttl, g[-1].ttl
                    key = hop_key(r.id, lo) if lo == hi else segment_key(r.id, lo, hi)
                    is_cut = row_cut is not None and lo > row_cut
                    self._links.append((end, yc, x, yc, self._link_color(m, is_cut), is_cut or m.state == STATE_DOWN))
                    t = Tile("small", key, QRectF(x, y, cw, h), m, g, r, is_cut,
                             fault is not None and lo <= fault <= hi, tip=self._tip(g))
                    self.tiles.append(t)
                    if t.fault:
                        marked = t
                    end = x + cw
                    x += cw + CELL_GAP
                t = self._target_tile(r, tm, QRectF(last_x, y, cw, h), row_cut, fault)
                if tm is not None:
                    self._links.append((end, yc, last_x, yc, self._link_color(tm, t.cut), t.cut or tm.state == STATE_DOWN))
                if t.fault:
                    marked = t
                self.tiles.append(t)
            else:
                bx, bw = cx, 89.0
                note = self._light_note(r, tm, self._snap.ts, ln.grouped)
                if r.traced or r.closed:
                    half = QFontMetrics(theme.mono(8.5)).horizontalAdvance(note) / 2 + 14
                    mid = (hx + HEAD_W + last_x) / 2
                    self._texts.append((QRectF(mid - half, yc - 10, 2 * half, 20), note, theme.DIM))
                    self._links.append((hx + HEAD_W, yc, mid - half, yc, line, True))
                    self._links.append((mid + half, yc, last_x, yc, line, True))
                else:
                    self.tiles.append(Tile("button", row_key(r.id) + "|show", QRectF(bx, yc - 14, bw, 28), row=r,
                                           text="Show hops", cut=broken_trunk))
                    self._links.append((hx + HEAD_W, yc, bx, yc, line, True))
                    fm = QFontMetrics(theme.mono(8.5))
                    mid, half = (bx + bw + last_x) / 2, fm.horizontalAdvance(note) / 2 + 14
                    self._texts.append((QRectF(mid - half, yc - 10, 2 * half, 20), note, theme.DIM))
                    if mid - half > bx + bw + 4:
                        self._links.append((bx + bw, yc, mid - half, yc, line, True))
                        self._links.append((mid + half, yc, last_x, yc, line, True))
                self.tiles.append(self._target_tile(r, tm, QRectF(last_x, y, cw, h), row_cut, None))
            if marked is not None and bad is not None and (bad.row_id == r.id or (bad.row_id is None and not broken_trunk)):
                state = marked.model.state if marked.model else STATE_LOSSY
                self._mark(marked.rect, KIND_OUTAGE if state == STATE_DOWN else KIND_DEGRADED)
                y += h + MARK_GAP
            else:
                y += h + ROW_GAP
        # the bus: each stretch takes the color of what hangs on it
        first = ys[0]
        self._links.append((trunk_end, y_link, bus, y_link, first[1], first[2] and first[1] == theme.DIM))
        for (ya, _c, _d), (yb, c, _d2) in zip(ys, ys[1:]):
            alive = any(col == theme.OK for yy, col, _ in ys if yy >= yb)
            self._links.append((bus, ya, bus, yb, theme.OK if alive else theme.DIM, not alive))
        return right

    def _target_tile(self, r: RowView, m: Optional[CellModel], rect: QRectF, row_cut: Optional[int],
                     fault: Optional[int]) -> Tile:
        ttl = r.target.ttl if r.target is not None else 0
        is_cut = row_cut is not None and (not r.mapped or ttl > row_cut)
        key = hop_key(r.id, ttl) if r.mapped else row_key(r.id)
        return Tile("small", key, rect, m, [r.target] if r.target is not None else [], r, is_cut,
                    bool(fault is not None and r.mapped and ttl == fault), "target",
                    tip=f"{r.name}: {r.ip or r.error or r.host}")

    @staticmethod
    def _light_note(r: RowView, m: Optional[CellModel], now: float, grouped: bool) -> str:
        if r.closed:
            text = closed_text(r, now)
            return f"{not_running(r.program)}, {text}" if r.exited and not grouped else text
        if r.error and not r.ip:
            return r.error
        if r.paused:
            return "paused"
        if r.traced:
            return "Mapping the route..."
        if m is not None and m.state == STATE_SILENT:
            return "does not answer pings"
        return "end-to-end ping only"

    # ------------------------------------------------------------------ painting
    def _seg_name(self, seg: str) -> str:
        return self._snap.segment_name(seg) if seg in SEGMENT_NAMES else "UNMAPPED"

    def paint(self, w: QWidget) -> None:
        p = QPainter(w)
        p.fillRect(w.rect(), QColor(theme.BG))
        if not self.tiles:
            p.setPen(QColor(theme.DIM))
            p.setFont(theme.ui_font(11))
            p.drawText(w.rect(), AC, "Mapping the path...")
            return
        for x1, y1, x2, y2, col, dashed in self._links:
            pen = QPen(QColor(col), 1)
            if dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawLine(QPointF(round(x1) + 0.5 if x1 == x2 else x1, round(y1) + 0.5),
                       QPointF(round(x2) + 0.5 if x1 == x2 else x2, round(y2) + 0.5))
        for r, text, col in self._texts:
            p.setFont(theme.mono(8.5))
            p.setPen(QColor(col))
            p.drawText(r, AC, text)
        for r, text, note in self._heads:
            f = theme.ui_font(10.2, True)
            self._text(p, r, text, f, theme.CYAN)
            at = QFontMetrics(f).horizontalAdvance(text) + 14
            self._text(p, r.adjusted(at, 0, 0, 0), note, theme.mono(8.5), theme.DIM)
        for t in self.tiles:
            {"ribbon": self._paint_ribbon, "big": self._paint_big, "small": self._paint_small, "head": self._paint_head,
             "button": self._paint_button, "fold": self._paint_fold, "panel": self._paint_panel}[t.kind](p, t)
        for r, text, col in self._marks:
            p.fillRect(QRectF(r.left(), r.top(), r.width(), 3), QColor(col))
            p.setFont(theme.mono(8.5, True))
            p.setPen(QColor(col))
            p.drawText(QRectF(r.left(), r.top() + 4, max(r.width(), 150), 14), AL, text)

    def _paint_ribbon(self, p: QPainter, t: Tile) -> None:
        opened = t.text.startswith("segment:")
        seg = t.text.split(":", 1)[-1]
        col = QColor(theme.DIM if t.cut else theme.SEG_COLORS.get(seg, theme.DIMMER))
        r = t.rect
        bar = QColor(col)
        bar.setAlphaF(0.14)
        p.fillRect(r, bar)
        p.setPen(QPen(col, 1))
        p.drawLine(QPointF(r.left(), 0.5), QPointF(r.right(), 0.5))
        p.drawLine(QPointF(r.left() + 0.5, 0), QPointF(r.left() + 0.5, RIBBON_H - 1))
        p.drawLine(QPointF(r.right() - 0.5, 0), QPointF(r.right() - 0.5, RIBBON_H - 1))
        p.setFont(theme.mono(9, True))
        p.drawText(r, AC, self._seg_name(seg) + ("  (click to close)" if opened and r.width() > 260 else ""))

    def _frame(self, p: QPainter, t: Tile, color: str, bg: str, strong: bool = False) -> bool:
        sel = t.key == self._selected and t.kind != "panel"
        r = t.rect.adjusted(0.5, 0.5, -0.5, -0.5)
        p.fillRect(t.rect, QColor(bg))
        c = QColor(color)
        c.setAlphaF(1.0 if sel or strong else (0.75 if self._hover == t.kind + t.key else 0.5))
        p.setPen(QPen(c, 1))
        p.drawRect(r)
        if sel and t.kind != "head":
            p.drawRect(r.adjusted(2, 2, -2, -2))
        if sel and self.canvas.keyboard and self.canvas.hasFocus():
            p.setPen(QPen(QColor(theme.TEXT), 1, Qt.PenStyle.DotLine))
            p.drawRect(r.adjusted(4, 4, -4, -4))
        return sel

    @staticmethod
    def _text(p: QPainter, r: QRectF, text: str, font, color: str, align=AL) -> None:
        p.setFont(font)
        p.setPen(QColor(color))
        p.drawText(r, align, ascii_elide(text, QFontMetrics(font), int(r.width()) + 1))

    def _paint_big(self, p: QPainter, t: Tile) -> None:
        m, hop, r = t.model, t.model.hop, t.rect
        down = m.state == STATE_DOWN and not t.cut
        seg = m.seg
        if t.group:
            seg = next((h.segment for h in t.hops if h.ip), seg)
        seg_color = theme.DIMMER if hop.paused or t.cut else theme.SEG_COLORS.get(seg, theme.DIMMER)
        self._frame(p, t, theme.FAIL if down else seg_color, "#150a0d" if down else theme.PANEL, down)
        pad = 10
        x, w = r.left() + pad, r.width() - 2 * pad
        y = r.top()
        mono = theme.mono
        if hop.ttl == 0:
            self._text(p, QRectF(x, y + 6, w, 16), "THIS PC", mono(8.5), theme.DIM)
            self._text(p, QRectF(x, y + 24, w, 16), hop.ip or "local", mono(8.8), theme.TEXT)
            self._text(p, QRectF(x, y + 44, w, 26), "SOURCE", mono(14.5, True), seg_color)
            p.setFont(theme.ui_font(8.8))
            p.setPen(QColor(theme.DIM))
            p.drawText(QRectF(x, y + 74, w, 110), Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignTop,
                       "Every path starts here. Right-click for local addresses and DNS servers.")
            return
        lo, hi = t.hops[0].ttl, t.hops[-1].ttl
        self._text(p, QRectF(x, y + 6, w, 16), f"HOPS {lo}-{hi}" if t.group else f"HOP {lo}", mono(8.5), theme.DIM)
        badge = "CUT OFF" if t.cut else m.badge
        self._text(p, QRectF(x, y + 6, w, 16), badge, mono(8.5, True), theme.DIM if t.cut else m.color, AR)
        first = next((h for h in t.hops if h.ip), t.hops[0])
        addr = (first.ip or "no address") + (f" +{len(t.hops) - 1}" if t.group else "")
        self._text(p, QRectF(x, y + 23, w, 16), addr, mono(8.8), theme.DIM if t.cut else
                   theme.TEXT if first.ip else theme.DIMMER)
        if any(h.label_source == "override" for h in t.hops):
            self._text(p, QRectF(x, y + 23, w, 16), "SET", mono(7.5), theme.CYAN, AR)
        handoff = self._snap.handoff_ttl is not None and lo <= self._snap.handoff_ttl <= hi
        if t.cut:
            was = usual_rtt(hop)
            self._text(p, QRectF(x, y + 42, w, 28), "-- ms", mono(15, True), theme.DIM)
            self._text(p, QRectF(x, y + 74, w, 16), f"was {fmt_ms(was)}" if was is not None else "no info", mono(8.5),
                       theme.DIM)
            p.setFont(theme.ui_font(8.8))
            p.drawText(QRectF(x, y + 94, w, 60), Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignTop,
                       f"Cannot be checked until {self._cut_name()} is back.")
            if handoff:
                self._text(p, QRectF(x, r.bottom() - 26, w, 16), "ISP HAND-OFF", mono(8.5), theme.DIM)
            return
        if hop.paused:
            txt, rcol = "PAUSED", theme.DIMMER
        elif m.state == STATE_DOWN:
            txt, rcol = "NO REPLY", theme.FAIL
        elif m.state == STATE_SILENT:
            txt, rcol = "-- ms", theme.DIMMER
        elif m.last_rtt is not None:
            txt, rcol = fmt_ms(m.last_rtt), m.color
        else:
            txt, rcol = "-- ms", theme.DIM
        self._text(p, QRectF(x, y + 40, w, 28), txt, mono(15, True), rcol)
        frac = None if (m.last_rtt is None or m.state == STATE_DOWN or hop.paused) else log_fraction(m.last_rtt)
        paint_vfd(p, x, y + 69, w, 9, frac, rcol if frac is not None else theme.DIMMER if not down else theme.FAIL)
        have = hop.total_sent > 0 and m.state != STATE_SILENT and not hop.paused
        loss = 100.0 if down else m.loss
        lcol = theme.FAIL if loss >= 50 else (theme.WARN if loss >= 10 else theme.OK)
        if not have or m.state == STATE_MEASURING:
            lcol = theme.DIMMER
        self._text(p, QRectF(x, y + 82, 40, 16), "LOSS", mono(8.5), theme.DIM)
        self._text(p, QRectF(x + 36, y + 81, w - 36, 18), f"{loss:.0f}%" if have else "--", mono(11, True), lcol)
        paint_vfd(p, x, y + 102, w, 9, min(1.0, loss / 50.0) if have else None, lcol)
        jit = f"{m.jitter:.1f}" if m.jitter is not None and not down else "--"
        avg = f"{m.avg_rtt:.0f} ms" if m.avg_rtt is not None and not down else "--"
        self._text(p, QRectF(x, y + 114, w, 14), f"AVG {avg} JIT {jit}", mono(8), theme.DIM)
        if t.group:
            hint = "click to expand"
        elif t.key == self._selected and m.pausable:
            hint = "2x click: resume" if hop.paused else "2x click: pause"
        elif hop.paused:
            hint = "not pinged"
        elif handoff:
            hint = "ISP HAND-OFF"
        else:
            hint = "last 60 s"
        self._text(p, QRectF(x, y + 130, w, 14), hint, mono(8), theme.DIM)
        pts = [(s.ts, s.rtt_ms if s.ok else None) for s in hop.samples[-90:]]
        paint_spark(p, QRectF(x, r.bottom() - 48, w, 36), theme.SEG_COLORS.get(hop.segment, theme.OK), pts,
                    self._snap.ts, self._interval)
        self._badge(p, t)

    def _cut_name(self) -> str:
        v, snap = self._verdict, self._snap
        if v is None or v.cut_ttl is None:
            return "the connection"
        hop = snap.hop_by_ttl(v.cut_ttl)
        name = snap.segment_name(hop.segment).title() if hop is not None and hop.segment in SEGMENT_NAMES else ""
        return {"Gateway": "your router", "Dish": "the dish", "Internet": f"hop {v.cut_ttl}"}.get(name, name) or "it"

    def _badge(self, p: QPainter, t: Tile) -> None:
        if t.key in self.badges:
            r = QRectF(t.rect.right() - 9, t.rect.bottom() - 9, 7, 7)
            p.fillRect(r, QColor(theme.WARN))

    def _paint_head(self, p: QPainter, t: Tile) -> None:
        r, row = t.rect, t.row
        sel = t.key == self._selected
        col = theme.CYAN if sel and not t.cut else theme.DIM if sel else "#2c4150"
        self._frame(p, t, col, "#0c2b33" if sel and not t.cut else theme.PANEL_HI)
        x, w = r.left() + 11, r.width() - 20
        off = t.cut or row.idle
        ncol = theme.DIM if off else theme.TEXT
        name = theme.ui_font(10.2, True)
        sub = row.ip or row.host
        if row.name in (row.ip, row.host) and row.ip and row.ip != row.name:
            sub = row.ip
        elif row.origin == ORIGIN_PROGRAM and row.program:
            sub = f"server, {row.ip or row.host}"
        ports = ""
        if row.ports and self.show_ports:           # the address and a port only fit without the word "server"
            sub = row.ip or row.host
            ports = f"  {row.ports[0]}" + (f" +{len(row.ports) - 1}" if len(row.ports) > 1 else "")
        if t.text == row.ip and row.label:          # the address is the name: say what the traffic is instead
            sub, ports = (row.what or "server", "") if not ports else (ports.strip(), "")
            both = f"{row.what}  {sub}"
            if row.what and sub != row.what and QFontMetrics(theme.mono(8.5)).horizontalAdvance(both) <= w:
                sub = both
        if row.traced:
            self._text(p, QRectF(x, r.top() + 8, w, 18), t.text, name, ncol)
            self._text(p, QRectF(x, r.top() + 27, w, 15), sub + ports, theme.mono(8.5), theme.DIM)
            mode = closed_text(row, self._snap.ts).upper() if row.closed else "PAUSED" if row.paused else "TRACED"
            self._text(p, QRectF(x, r.top() + 42, w, 15), mode, theme.mono(8.5), theme.DIM if off else theme.CYAN)
        else:
            self._text(p, QRectF(x, r.top() + 5, w, 18), t.text, name, ncol)
            sub = "WATCHED BY DEFAULT" if row.origin == ORIGIN_DNS else sub + ports
            self._text(p, QRectF(x, r.top() + 23, w, 15), sub, theme.mono(8.5), theme.DIM)
        self._badge(p, t)

    def _paint_small(self, p: QPainter, t: Tile) -> None:
        m, r = t.model, t.rect
        if m is None:
            return
        hop = m.hop
        closed = bool(t.row and t.row.closed)
        paused = hop.paused or bool(t.row and t.row.idle)
        silent = m.state in (STATE_SILENT, STATE_MEASURING)
        bad = not (t.cut or paused) and (m.state in (STATE_DOWN, STATE_LOSSY) or m.slow)
        col = theme.DIMMER if t.cut or paused or silent else m.color
        bg = theme.PANEL
        if bad:
            bg = "#150a0d" if m.state == STATE_DOWN else "#16110a"
        self._frame(p, t, col, bg, bad)
        x, w, y = r.left() + 10, r.width() - 20, r.top()
        tall = r.height() > 50
        lo, hi = (t.hops[0].ttl, t.hops[-1].ttl) if t.hops else (0, 0)
        if t.text == "target":
            head = (f"HOP {lo}  TARGET" if t.row.mapped else "TARGET")
        else:
            head = f"HOPS {lo}-{hi}" if t.group else f"HOP {lo}"
        mono = theme.mono
        y0 = y + (8 if tall else 6)
        self._text(p, QRectF(x, y0, w, 15), head, mono(8.5), theme.DIM)
        badge = "CLOSED" if closed else "CUT OFF" if t.cut else "PAUSED" if paused else m.badge
        self._text(p, QRectF(x, y0, w, 15), badge, mono(8.5, True), theme.DIM if t.cut or silent or paused else m.color, AR)
        if tall:
            first = next((h for h in t.hops if h.ip), hop)
            addr = (first.ip or "no address") + (f" +{len(t.hops) - 1}" if t.group else "")
            self._text(p, QRectF(x, y + 23, w, 15), addr, mono(8.8), theme.DIM if t.cut or not first.ip else theme.TEXT)
        yb = y + (39 if tall else 21)
        if t.cut or closed:
            was = usual_rtt(hop)
            left, right = "-- ms", f"was {fmt_ms(was)}" if was is not None else "no info"
        elif paused:
            left, right = "-- ms", "not pinged"
        elif m.state == STATE_DOWN:
            left, right = "NO REPLY", "100% loss"
        elif m.state == STATE_SILENT:
            left, right = "-- ms", "no info"
        else:
            left, right = fmt_ms(m.last_rtt), f"{m.loss:.0f}% loss"
        vcol = theme.DIM if t.cut or silent or paused else m.color
        self._text(p, QRectF(x, yb, w, 19), left, mono(11.2 if tall else 10.2, True), vcol)
        self._text(p, QRectF(x, yb, w, 19), right, mono(8.5), vcol, AR)
        self._badge(p, t)

    def _paint_button(self, p: QPainter, t: Tile) -> None:
        hot = self._hover == t.kind + t.key
        p.fillRect(t.rect, QColor(theme.PANEL_HI))
        p.setPen(QPen(QColor(theme.CYAN if hot else theme.BORDER), 1))
        p.drawRect(t.rect.adjusted(0.5, 0.5, -0.5, -0.5))
        p.setFont(theme.ui_font(9.2))
        p.setPen(QColor(theme.TEXT))
        p.drawText(t.rect, AC, t.text)

    def _paint_fold(self, p: QPainter, t: Tile) -> None:
        on = t.key in (self._selected, (self._hover or "")[len(t.kind):])
        p.fillRect(t.rect, QColor(theme.PANEL))
        p.setPen(QPen(QColor(theme.CYAN if on else theme.BORDER), 1))
        p.drawRect(t.rect.adjusted(0.5, 0.5, -0.5, -0.5))
        r = t.rect.adjusted(11, 0, -10, 0)
        self._text(p, r, t.text, theme.ui_font(9.6), theme.DIM)
        self._text(p, r, "hide" if t.cut else "show", theme.mono(8.5), theme.CYAN if on else theme.DIM, AR)

    def _paint_panel(self, p: QPainter, t: Tile) -> None:
        snap, v, r = self._snap, self._verdict, t.rect
        p.fillRect(r, QColor(theme.PANEL))
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))
        x, w = r.left() + 15, r.width() - 30
        on_trunk = v is not None and v.kind in (KIND_OUTAGE, KIND_DEGRADED) and v.row_id is None and v.ttl is not None \
            and v.ttl <= snap.trunk
        down = on_trunk and v.kind == KIND_OUTAGE
        word, col = ("DOWN", theme.FAIL) if down else ("TROUBLE", theme.WARN) if on_trunk else ("CLEAN", theme.OK)
        if v is not None and v.is_cant_tell:
            word, col = ("MEASURING", theme.INFO) if v.kind == "measuring" else ("UNKNOWN", theme.DIM)
        self._text(p, QRectF(x, r.top() + 11, w, 16), "SHARED TRUNK", theme.mono(9, True), theme.CYAN)
        self._text(p, QRectF(x, r.top() + 11, w, 16), word, theme.mono(9, True), col, AR)
        traced = sum(1 for x_ in snap.rows if x_.traced and not x_.closed)
        light = sum(1 for x_ in snap.rows if not x_.traced and not x_.closed)
        n = snap.trunk
        these = f"these {n} hops" if n != 1 else "this hop"
        if down and v.cut_ttl is not None:
            body = (f"Every traced path crosses {these}, so this break cuts off every destination. Greyed-out hops are "
                    f"not faults: NetPulse cannot see past {self._cut_name()} until it is back.")
        elif on_trunk:
            body = f"Every traced path crosses {these}, so trouble here hits every destination."
        elif traced > 1:
            body = (f"Every traced path crosses {these}, so they are drawn once. A fault here would hit everything; a "
                    "fault in one row on the right is that destination's own.")
        else:
            body = (f"Everything you reach crosses {these}. Show the hops of another row to see where its path branches "
                    "off.")
        p.setFont(theme.ui_font(10))
        p.setPen(QColor(theme.TEXT))
        flags = Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignTop
        box = p.boundingRect(QRectF(x, r.top() + 34, w, 200), flags, body)
        p.drawText(box, flags, body)
        facts = [f"{traced} traced" + (f", {light} ping only" if light else ""),
                 f"{n} shared hop{'s' if n != 1 else ''}"]
        quiet = [h.ttl for h in snap.hops if 1 <= h.ttl <= n and not h.paused and cell_model(h).state == STATE_SILENT]
        if quiet:
            which = f"hop {quiet[0]} ignores" if len(quiet) == 1 else f"hops {', '.join(map(str, quiet))} ignore"
            facts.append(f"{which} pings, not a fault")
        y = box.bottom() + 8
        fx = x
        f = theme.mono(8.5)
        fm = QFontMetrics(f)
        for s in facts:
            if fx > x and fx + fm.horizontalAdvance(s) > x + w:
                fx, y = x, y + 17
            self._text(p, QRectF(fx, y, w, 16), s, f, theme.DIM)
            fx += fm.horizontalAdvance(s) + 28
        if y + 40 <= r.bottom():
            self._text(p, QRectF(x, y + 21, w, 18), "Right-click any hop or row for its actions.", theme.ui_font(9.2),
                       theme.DIM)
