"""The simple view: the same paths as a small city. Your house and garage, the bridge your provider runs, and a freeway
with one exit per destination. Cars are pings; a car that never arrives is drawn dashed. Painted with QPainter only."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from core.rc.actions import PathObject, find_object, hop_key, pc_key, row_key, segment_key, trunk_key, verb, verbs_for
from core.rc.model import (KIND_DEGRADED, KIND_OUTAGE, ORIGIN_DNS, SEG_DISH, SEG_GATEWAY, PathSnapshot, RowView,
                           Verdict)
from core.rc.rowgroups import ROW, arrange
from core.rc.simple_text import (CLEAR, CLOSED, CUT, LOSSY, MUTE, PAUSED, SLOW, UNUSED, WAITING, has_bridge, provider,
                                 road_state, road_text, simple_buttons)
from ui.rc import theme
from ui.rc.inspector import FlowLayout, Panel
from ui.rc.path_view import cell_model
from ui.rc.widgets import ascii_elide

W0, H0 = 1414.0, 546.0
OX, OY = 96.0, 258.0
ROAD, LINE, PLATE = "#2a3a45", "#8aa2ad", "#0d1a22"
STATE_COLOR = {CLEAR: theme.OK, LOSSY: theme.WARN, SLOW: theme.WARN, CLOSED: theme.FAIL, MUTE: theme.DIM,
               CUT: theme.DIM, PAUSED: theme.DIMMER, UNUSED: theme.DIMMER, WAITING: theme.INFO}
PALETTE = [("#1d5a66", "#bff6ff"), ("#28566f", "#d4ecff"), ("#7a4a22", "#ffd08a"), ("#2b6650", "#c9ffe2"),
           ("#3d4f7a", "#d6e0ff"), ("#6a3d5c", "#ffd6ee"), ("#5a6330", "#f2ffc0"), ("#4a4470", "#e0d9ff")]
MAX_PLACES = 14
LOOP_S = 14.0
CARS = 3


def P(x: float, y: float, z: float = 0.0) -> QPointF:
    return QPointF(OX + x * .985 - y * .42, OY + x * .1 + y * .36 - z)


def shade(c: str, f: float) -> QColor:
    q = QColor(c)
    return QColor(min(255, int(q.red() * f)), min(255, int(q.green() * f)), min(255, int(q.blue() * f)))


def grey(c: str) -> str:
    q = QColor(c)
    v = int(0.3 * q.red() + 0.5 * q.green() + 0.2 * q.blue())
    return QColor(int(v * .62), int(v * .70), int(v * .76)).name()


def poly(p: QPainter, pts, fill, stroke=None, width: float = 1.0) -> None:
    p.setPen(QPen(QColor(stroke), width) if stroke else Qt.PenStyle.NoPen)
    p.setBrush(QColor(fill) if fill is not None else Qt.BrushStyle.NoBrush)
    p.drawPolygon(QPolygonF(pts))


def flat(p, x, y, w, d, c, z=0.0, stroke=None) -> None:
    poly(p, [P(x, y, z), P(x + w, y, z), P(x + w, y + d, z), P(x, y + d, z)], c, stroke)


def block(p, x, y, w, d, h, c, z=0.0, win=None) -> None:
    poly(p, [P(x + w, y, z), P(x + w, y + d, z), P(x + w, y + d, z + h), P(x + w, y, z + h)], shade(c, .6))
    poly(p, [P(x, y + d, z), P(x + w, y + d, z), P(x + w, y + d, z + h), P(x, y + d, z + h)], c)
    poly(p, [P(x, y, z + h), P(x + w, y, z + h), P(x + w, y + d, z + h), P(x, y + d, z + h)], shade(c, 1.35))
    if win:
        rnd = random.Random(x * 7 + y)
        for i in range(int((w - 8) // 13)):
            for k in range(int((h - 10) // 16)):
                a, q = x + 8 + i * 13, z + 8 + k * 16
                poly(p, [P(a, y + d, q), P(a + 7, y + d, q), P(a + 7, y + d, q + 9), P(a, y + d, q + 9)],
                     win if rnd.random() < .62 else shade(c, .7))


def road_x(p, x, w, y=0.0, d=44.0) -> None:
    flat(p, x, y - d / 2, w, d, ROAD)
    a = x + 8
    while a < x + w - 14:
        flat(p, a, y - 1.5, 16, 3, LINE)
        a += 34


def road_y(p, x, y0, y1, d=40.0) -> None:
    flat(p, x - d / 2, y0, d, y1 - y0, ROAD)
    a = y0 + 8
    while a < y1 - 14:
        flat(p, x - 1.5, a, 3, 16, LINE)
        a += 34


def car(p, x, y, c, along="x", ghost=False) -> None:
    w, d = (22, 11) if along == "x" else (11, 22)
    if ghost:
        pen = QPen(QColor(c), 1.4)
        pen.setDashPattern([2.2, 1.6])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for z in (0, 11):
            p.drawPolygon(QPolygonF([P(x, y, z), P(x + w, y, z), P(x + w, y + d, z), P(x, y + d, z)]))
        return
    block(p, x, y, w, d, 6, c, 2)
    if along == "x":
        block(p, x + 5, y + 1, 11, 9, 5, shade(c, .8).name(), 8)
    else:
        block(p, x + 1, y + 5, 9, 11, 5, shade(c, .8).name(), 8)


def sign(p, x, y, c, mute=False) -> None:
    a, t = P(x, y), P(x, y, 40)
    p.setPen(QPen(QColor(LINE), 3))
    p.drawLine(a, t)
    poly(p, [QPointF(t.x() - 4, t.y() - 7), QPointF(t.x() + 18, t.y() - 7), QPointF(t.x() + 26, t.y()),
             QPointF(t.x() + 18, t.y() + 7), QPointF(t.x() - 4, t.y() + 7)], theme.PANEL if mute else c, c, 1.5)


@dataclass
class Place:
    key: str
    title: str
    sub: str
    color: str
    at: QPointF                         # middle of the label
    width: float
    row: Optional[RowView] = None
    state: str = CLEAR
    x: float = 0.0                      # where its road leaves the freeway
    back: bool = True
    hit: Optional[QRectF] = None
    loss: float = 0.0


def slots(n: int, dns: int) -> List[Tuple[bool, float]]:
    """(behind the freeway?, x) for every destination: first and second behind it, then in front, and so on."""
    seq, bi, fi = [], 0, 0
    pattern = [True, True, False, False, True]
    i = 0
    while len(seq) < n:
        back = pattern[i] if i < len(pattern) else bool(i % 2)
        if back:
            seq.append((True, 790.0 + 210.0 * bi))
            bi += 1
        else:
            seq.append((False, 930.0 + 260.0 * fi))
            fi += 1
        i += 1
    return seq


class CityCanvas(QWidget):
    clicked = Signal(str)
    context = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(640, 300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setAccessibleName("City view of your connection")
        self._snap: Optional[PathSnapshot] = None
        self._verdict: Optional[Verdict] = None
        self.places: List[Place] = []
        self.extra = 0
        self.hide_stale = False
        self.selected = ""
        self._sig = None
        self._back: Optional[QPixmap] = None
        self._front: Optional[QPixmap] = None
        self._bridge = QPainterPath()
        self._bridge_up = QPainterPath()
        self._home_state = {}
        self._t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.update)
        self._timer.setInterval(50)

    def showEvent(self, e):
        super().showEvent(e)
        self._timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._timer.stop()

    # ------------------------------------------------------------------ data
    def update_data(self, snap: PathSnapshot, v: Verdict, selected: str) -> None:
        self._snap, self._verdict, self.selected = snap, v, selected
        self._build()
        sig = (self.width(), self.height(), selected, self.extra, self._home_state.get("sig"),
               tuple((p.key, p.title, p.sub, p.color) for p in self.places))
        if sig != self._sig:
            self._sig = sig
            self._back = self._front = None
        self.update()

    def _world_w(self) -> float:
        far = max([p.x for p in self.places if p.row is not None] + [1210.0])
        return far + 110.0

    def _scale(self) -> Tuple[float, float, float]:
        w = max(W0, P(self._world_w(), -190).x() + 14)
        s = min(self.width() / w, self.height() / H0)
        return s, (self.width() - w * s) / 2, (self.height() - H0 * s) / 2

    def _build(self) -> None:
        snap, v = self._snap, self._verdict
        hops = [h for h in snap.hops if h.ttl >= 1]
        bad = v.kind in (KIND_OUTAGE, KIND_DEGRADED) and v.row_id is None
        cut = v.cut_ttl
        bridge = has_bridge(snap)

        def stretch(seg):
            part = [h for h in hops if h.segment == seg and not h.is_target and h.ttl <= max(snap.trunk, 1)]
            if not part:
                return "", CLEAR, 99
            key = hop_key("main", part[0].ttl) if len(part) == 1 else segment_key("main", part[0].ttl, part[-1].ttl)
            if cut is not None and part[0].ttl > cut:
                return key, CUT, part[0].ttl
            here = bad and v.ttl is not None and part[0].ttl <= v.ttl <= part[-1].ttl
            if here:
                worst = next(cell_model(h) for h in part if h.ttl == v.ttl)
                st = CLOSED if v.kind == KIND_OUTAGE else LOSSY if worst.loss >= 10 else SLOW
                return key, st, part[0].ttl
            return key, CLEAR, part[0].ttl
        word = {CLEAR: "clear", CLOSED: "closed", LOSSY: "dropping cars", SLOW: "jammed", CUT: "cannot be reached now"}
        gk, gs, _ = stretch(SEG_GATEWAY)
        bk, bs, _ = stretch(SEG_DISH)
        nk, ns, _ = stretch("internet")
        off = bad and v.ttl == 0
        if off:
            gs = bs = ns = CUT
        who = provider(snap)
        pl: List[Place] = []

        def add(key, title, sub, color, at, w, dy, **kw):
            pl.append(Place(key, title, sub, color, QPointF(at.x(), at.y() + dy + 20), w, **kw))
        add(pc_key(), "Your house", "no road out" if off else "this PC", theme.FAIL if off else "#b4c6d0",
            P(42, -80, 96), 112, -40)
        gcol = theme.CYAN if gs == CLEAR else STATE_COLOR[gs]
        if gk:
            add(gk, "Garage", f"router, {word[gs]}", gcol, P(178, -70, 60), 132 if gs != CLEAR else 112, -34)
        if bridge:
            add(bk or trunk_key(), "Sky bridge", (f"{who}, " if who else "") + word[bs], STATE_COLOR[bs], P(425, -20, 200),
                130 if bs == CLEAR else 190, -44)
        if nk or not bridge:
            sub = f"{who} hands you over" if who and ns == CLEAR else word[ns]
            add(nk or trunk_key(), "On-ramp" if bridge else "Way to the freeway", sub, STATE_COLOR[ns], P(655, -70, 40), 164, -30)
        rows = [ln.row for ln in arrange(snap.rows, snap.ts, hide=self.hide_stale) if ln.kind == ROW]
        rows.sort(key=lambda r: r.closed)       # when there is no room for all, the closed ones are left out first
        dns = [r for r in rows if r.origin == ORIGIN_DNS][:1]
        rest = [r for r in rows if r not in dns]
        room = MAX_PLACES - len(dns)
        self.extra = max(0, len(rest) - room)
        spots = slots(len(rest[:room]), len(dns))
        for r, (back, x) in [(r, (False, 735.0)) for r in dns] + list(zip(rest[:room], spots)):
            state, sub = road_state(r)
            col = STATE_COLOR[state]
            if r in dns:
                title = "Address office"
                if state == CLEAR:
                    sub, col = "DNS, answers quickly", theme.INFO
                at, dy = P(655, 232), 8
            elif back:
                title, at, dy = r.name, P(x, -140, 128 + 22 * (int(x) // 210 % 2)), -40
            else:
                title, at, dy = r.name, P(x - 84, 234), 8
            fm = QFontMetricsF(theme.ui_font(9.6, True))
            fs = QFontMetricsF(theme.ui_font(9.0))
            w = min(190.0, max(120.0, fm.horizontalAdvance(title) + 26, fs.horizontalAdvance(sub) + 26))
            m = cell_model(r.target) if r.target is not None else None
            add(row_key(r.id), title, sub, col, at, w, dy, row=r, state=state, x=x, back=back,
                loss=100.0 if state == CLOSED else (m.loss if m and state == LOSSY else 0.0))
        self.places = pl
        self._home_state = {"garage": gs, "bridge": bs, "net": ns, "has_bridge": bridge, "off": off,
                            "sig": (gs, bs, ns, bridge, off)}
        s, _, _ = self._scale()
        for q in pl:
            q.hit = QRectF(q.at.x() - q.width / 2, q.at.y() - 20, q.width, 40)

    # ------------------------------------------------------------------ input
    def _place_at(self, pos: QPointF) -> Optional[Place]:
        s, dx, dy = self._scale()
        w = QPointF((pos.x() - dx) / s, (pos.y() - dy) / s)
        for q in self.places:
            if q.hit and q.hit.contains(w):
                return q
        for q in self.places:                       # the building belongs to its label
            if q.row is None:
                continue
            bx = q.x - 40 if q.back else (622 if q.x == 735 else q.x - 130)
            a, b = (P(bx, -113, 130), P(bx + 82, -113, 0)) if q.back else (P(bx, 226, 92), P(bx + 92, 226, 0))
            if QRectF(a, b).normalized().contains(w):
                return q
        return None

    def mouseMoveEvent(self, e):
        q = self._place_at(e.position())
        self.setCursor(Qt.CursorShape.PointingHandCursor if q else Qt.CursorShape.ArrowCursor)
        self.setToolTip(f"{q.title}: {q.sub}" if q else "")

    def mousePressEvent(self, e):
        q = self._place_at(e.position())
        if q is not None and e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(q.key)

    def contextMenuEvent(self, e):
        q = self._place_at(QPointF(e.pos()))
        if q is not None:
            self.clicked.emit(q.key)
            self.context.emit(q.key, e.globalPos())

    # ------------------------------------------------------------------ painting
    def resizeEvent(self, _e):
        self._back = self._front = None

    def _layer(self, draw) -> QPixmap:
        r = self.devicePixelRatioF()
        pm = QPixmap(int(self.width() * r), int(self.height() * r))
        pm.setDevicePixelRatio(r)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._world(p)
        draw(p)
        p.end()
        return pm

    def _world(self, p: QPainter) -> None:
        s, dx, dy = self._scale()
        p.translate(dx, dy)
        p.scale(s, s)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#070c11"))
        if self._snap is None:
            return
        if self._back is None:
            self._back = self._layer(self._draw_back)
            self._front = self._layer(self._draw_front)
        p.drawPixmap(0, 0, self._back)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._world(p)
        self._draw_cars(p, time.monotonic() - self._t0)
        p.restore()
        p.drawPixmap(0, 0, self._front)
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(0, 0, self.width() - 1, self.height() - 1)

    def _colors(self, q: Place, i: int) -> Tuple[str, Optional[str]]:
        if q.state == MUTE:
            return "#3a4650", None
        c, w = ("#4b4a86", "#d9d6ff") if q.x == 735 else PALETTE[i % len(PALETTE)]
        if q.state in (CUT, PAUSED, UNUSED):
            return grey(c), None
        return c, w

    def _draw_back(self, p: QPainter) -> None:
        st = self._home_state
        end = self._world_w()
        grid = "#12222c"
        flat(p, -40, -190, 330, 500, PLATE, 0, "#1b2c38")
        flat(p, 560, -190, end - 560, 500, PLATE, 0, "#1b2c38")
        x = 600
        while x < end:
            poly(p, [P(x, -190), P(x, 310)], None, grid)
            x += 60
        for y in range(-160, 310, 48):
            poly(p, [P(560, y), P(end, y)], None, grid)
            poly(p, [P(-40, y), P(290, y)], None, grid)
        back = [q for q in self.places if q.row is not None and q.back]
        front = [q for q in self.places if q.row is not None and not q.back]
        for i, q in enumerate(back[:-1]):
            block(p, q.x + 70, -165, 40, 34, 52 - 8 * (i % 2), "#1a2b36", win="#3b5563")
        for q in back:
            road_y(p, q.x, -110, -20)
        rows = [q for q in self.places if q.row is not None and q.x != 735]
        for q in sorted(back, key=lambda a: a.x):
            i = rows.index(q)
            c, w = self._colors(q, i)
            h = 74 if q.state == MUTE else 104 + 24 * (i % 2)
            block(p, q.x - 40, -165, 80, 52, h, c, win=w)
        for tx, ty in ((20, -150), (160, -150), (235, -120)):
            block(p, tx, ty, 5, 5, 10, "#5b4636")
            block(p, tx - 5, ty - 5, 15, 15, 20, "#1f6b46", 10)
        # home
        block(p, 0, -112, 84, 62, 44, "#3d6577", win="#ffe2a0")
        poly(p, [P(-5, -45, 44), P(89, -45, 44), P(89, -81, 80), P(-5, -81, 80)], "#a5533f")
        poly(p, [P(89, -45, 44), P(89, -117, 44), P(89, -81, 80)], "#6f3528")
        gc = {CLOSED: "#6b2a30", CUT: "#2a343b"}.get(st["garage"], "#35525f")
        block(p, 132, -92, 62, 46, 34, gc)
        poly(p, [P(141, -46, 2), P(185, -46, 2), P(185, -46, 26), P(141, -46, 26)],
             "#8fb6c4" if st["garage"] not in (CLOSED, CUT) else "#4a565e")
        road_y(p, 42, -50, -20, 24)
        road_y(p, 163, -46, -20, 36)
        # the freeway and its exits
        road_x(p, 0, 290)
        road_x(p, 560, 110)
        road_x(p, 660, end - 660, 0, 60)
        for q in front:
            road_y(p, q.x, 22 if q.x == 735 else 30, 240)
        # the way across
        col = STATE_COLOR[st["bridge"]] if st["bridge"] != CLEAR else theme.WARN
        if st["has_bridge"]:
            pa, pb, pc = P(278, 0, 70), P(425, -20, 175), P(575, 0, 70)
            tower = "#8a6a34" if st["bridge"] != CUT else "#4a5258"
            block(p, 268, -10, 20, 20, 70, tower)
            block(p, 565, -10, 20, 20, 70, tower if st["bridge"] != CLOSED else "#4a5258")
            up, down = QPainterPath(pa), QPainterPath(pb)
            up.quadTo(QPointF(pa.x() + 80, pa.y() - 55), pb)
            down.quadTo(QPointF(pc.x() - 80, pc.y() - 85), pc)
            self._bridge_up, self._bridge = up, down
            pen = QPen(QColor(col), 3)
            if st["bridge"] in (CLOSED, CUT):
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(up)
            p.drawPath(down)
            dead = st["bridge"] in (CLOSED, CUT)
            p.save()
            p.translate(pb)
            p.setPen(QPen(QColor("#7db4ff" if not dead else "#5c6b75"), 1))
            p.setBrush(QColor("#24508a" if not dead else "#2a343b"))
            for sx in (-78, 26):
                p.drawRect(QRectF(sx, -13, 52, 20))
                for k in (17, 35):
                    p.drawLine(QPointF(sx + k, -13), QPointF(sx + k, 7))
            p.setPen(QPen(QColor("#e8f4f8" if not dead else "#7a8890"), 1))
            p.setBrush(QColor("#b4c6d0" if not dead else "#4f5c64"))
            p.drawRect(QRectF(-26, -20, 52, 34))
            p.fillRect(QRectF(-16, -10, 32, 12), QColor("#35525f"))
            p.restore()
        else:
            road_x(p, 290, 270)
            if st["net"] in (CLOSED, CUT):
                flat(p, 400, -24, 8, 48, theme.FAIL if st["net"] == CLOSED else "#4a5258", 10)

    def _draw_front(self, p: QPainter) -> None:
        for q in self.places:
            if q.row is None or q.x == 735:
                continue
            c = theme.DIMMER if q.state in (CUT, PAUSED, UNUSED) else q.color
            sign(p, q.x - 20 if q.back else q.x + 32, -34 if q.back else 52, c, q.state in (MUTE, CUT, PAUSED, UNUSED))
        rows = [q for q in self.places if q.row is not None and q.x != 735]
        for q in sorted((q for q in self.places if q.row is not None and not q.back), key=lambda a: a.x):
            if q.x == 735:
                c, w = self._colors(q, 0)
                block(p, 622, 170, 76, 50, 54, c, win=w)
            else:
                i = rows.index(q)
                c, w = self._colors(q, i)
                block(p, q.x - 130, 170, 92, 56, 92 if i % 2 == 0 else 74, c, win=w)
        for q in self.places:
            r = QRectF(q.at.x() - q.width / 2, q.at.y() - 20, q.width, 40)
            bg = QColor("#06080b")
            bg.setAlphaF(0.88)
            p.fillRect(r, bg)
            c = QColor(q.color)
            c.setAlphaF(1.0 if q.key == self.selected else 0.6)
            p.setPen(QPen(c, 2 if q.key == self.selected else 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(r)
            f = theme.ui_font(9.6, True)
            p.setFont(f)
            p.setPen(QColor(theme.DIM if q.state in (CUT, PAUSED, UNUSED) else theme.TEXT))
            p.drawText(QRectF(r.left(), r.top() + 4, r.width(), 17), Qt.AlignmentFlag.AlignCenter,
                       ascii_elide(q.title, QFontMetricsF(f), r.width() - 12))
            p.setFont(theme.ui_font(9.0))
            p.setPen(QColor(q.color))
            p.drawText(QRectF(r.left(), r.top() + 20, r.width(), 16), Qt.AlignmentFlag.AlignCenter, q.sub)
        if self.extra:
            p.setFont(theme.ui_font(9.4))
            p.setPen(QColor(theme.DIM))
            p.drawText(QRectF(14, H0 - 30, 600, 20), Qt.AlignmentFlag.AlignLeft,
                       f"{self.extra} more place{'s' if self.extra > 1 else ''} in the Technical and Compact views")

    def _draw_cars(self, p: QPainter, t: float) -> None:
        st = self._home_state
        if st["off"]:
            return
        todo = []                               # (depth, draw) so that near cars cover far ones
        bridge = st["has_bridge"]
        for n, q in enumerate(q for q in self.places if q.row is not None):
            if q.state in (PAUSED, UNUSED) or (q.row.local and q.x != 735):
                continue
            ex = q.x
            legs = [200.0, 300.0, ex - 575.0, 90.0 if q.back else 200.0]
            total = sum(legs)
            col = theme.INFO if q.x == 735 and q.state == CLEAR else theme.DIM if q.state == MUTE else q.color
            for k in range(CARS):
                turn = t / LOOP_S + k / CARS + n * 0.27
                d = (turn % 1.0) * total
                lost = random.Random(hash((q.key, int(turn), k))).random() * 100 < q.loss
                if d < legs[0]:
                    if st["garage"] in (CLOSED, CUT) and d > 120:
                        continue
                    x = 50 + d
                    todo.append((0, lambda x=x: car(p, x, -16 if n % 2 == 0 else 4, theme.CYAN)))
                    continue
                if st["garage"] in (CLOSED, CUT):
                    continue
                d -= legs[0]
                if d < legs[1]:
                    f = d / legs[1]
                    if bridge:
                        if n % 2 or (st["bridge"] in (CLOSED, CUT)):     # a few cabins, not a chain of them
                            continue
                        todo.append((1, lambda f=f: self._cabin(p, f)))
                    elif st["net"] not in (CLOSED, CUT) or f < 0.35:
                        todo.append((1, lambda f=f: car(p, 262 + 300 * f, -16, theme.CYAN)))
                    continue
                if st["bridge"] in (CLOSED, CUT) or st["net"] in (CLOSED, CUT) or q.state == CUT:
                    continue
                d -= legs[1]
                if d < legs[2]:
                    x = 575 + d
                    todo.append((2, lambda x=x: car(p, x, -18 if n % 2 == 0 else 6, theme.CYAN)))
                    continue
                d -= legs[2]
                y = (-22 - d) if q.back else (30 + d)
                ghost = (lost and d > legs[3] * 0.25) or (q.state == MUTE and d > legs[3] * 0.8)
                todo.append((3 + y / 1000.0, lambda y=y, g=ghost, c=col, q=q:
                             car(p, q.x - (4 if q.back else 12) + (0 if q.back else 4), y, c, "y", g)))
        for _d, fn in sorted(todo, key=lambda a: a[0]):
            fn()

    def _cabin(self, p: QPainter, f: float) -> None:
        path = self._bridge_up if f < 0.5 else self._bridge
        g = path.pointAtPercent((f * 2) % 1.0 if f < 1 else 1.0)
        p.setPen(QPen(QColor(theme.TEXT), 2))
        p.drawLine(QPointF(g.x(), g.y()), QPointF(g.x(), g.y() + 18))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.WARN))
        p.drawRoundedRect(QRectF(g.x() - 16, g.y() + 18, 32, 22), 3, 3)
        p.fillRect(QRectF(g.x() - 11, g.y() + 22, 22, 8), QColor("#3a2a0e"))


class _KeyMark(QWidget):
    def __init__(self, kind: str):
        super().__init__()
        self.kind = kind
        self.setFixedSize(18, 12)

    def paintEvent(self, _e):
        p = QPainter(self)
        r = QRectF(1, 1, 15, 9)
        if self.kind == "car":
            p.fillRect(r, QColor(theme.OK))
            return
        pen = QPen(QColor(theme.WARN if self.kind == "ghost" else theme.DIM), 1.4)
        if self.kind == "ghost":
            pen.setDashPattern([2, 1.5])
        p.setPen(pen)
        p.drawRect(r if self.kind == "ghost" else QRectF(4, 1, 9, 9))


class SimpleView(QWidget):
    """The city, what it says about the selected road, and the few things worth doing."""

    selected = Signal(str)
    context = Signal(str, object)
    action = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.canvas = CityCanvas()
        self.canvas.clicked.connect(self.selected)
        self.canvas.context.connect(self.context)
        root.addWidget(self.canvas, 1)
        foot = Panel()
        foot.setFixedHeight(150)
        row = QHBoxLayout(foot)
        row.setContentsMargins(15, 10, 15, 10)
        row.setSpacing(30)
        a = QVBoxLayout()
        a.setSpacing(8)
        self.title = self._cap("")
        self.text = QLabel("")
        self.text.setWordWrap(True)
        theme.style(self.text, theme.ui_font(10.5))
        self.text.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        a.addWidget(self.title)
        a.addWidget(self.text)
        a.addStretch()
        b = QVBoxLayout()
        b.setSpacing(9)
        b.addWidget(self._cap("WHAT YOU CAN DO"))
        holder = QWidget()
        holder.setObjectName("flowHolder")
        holder.setStyleSheet("QWidget#flowHolder { background: transparent; }")
        self.flow = FlowLayout(holder, 8)
        b.addWidget(holder, 1)
        c = QVBoxLayout()
        c.setSpacing(8)
        c.addWidget(self._cap("KEY"))
        for kind, name, what in (("car", "Car", "one test message"), ("ghost", "Dashed car", "one that never arrived"),
                                 ("sign", "Hollow signpost", "will not answer, still points the way")):
            h = QHBoxLayout()
            h.setSpacing(8)
            h.addWidget(_KeyMark(kind))
            h.addWidget(QLabel(f'<b>{name}</b>&nbsp;&nbsp;<span style="color:{theme.DIM};">{what}</span>'))
            h.addStretch()
            c.addLayout(h)
        c.addStretch()
        row.addLayout(a, 5)
        row.addLayout(b, 3)
        row.addLayout(c, 3)
        root.addWidget(foot)
        self._buttons: List[tuple] = []
        self._key = ""

    @staticmethod
    def _cap(text: str) -> QLabel:
        w = QLabel(text)
        theme.style(w, theme.mono(8.5, True), theme.CYAN)
        w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        return w

    def update_data(self, snap: PathSnapshot, v: Verdict, key: str) -> None:
        self.canvas.update_data(snap, v, key)
        obj = find_object(key, snap)
        self._key = key
        title, text = road_text(obj, snap, v)
        self.title.setText(title)
        self.text.setText(text)
        allowed = {x.id for x in verbs_for(obj)} if obj else set()
        want = [(vid, simple_label(vid, obj)) for vid in simple_buttons(obj) if vid in allowed]
        if want != self._buttons:
            self._buttons = want
            while self.flow.count():
                w = self.flow.takeAt(0).widget()
                w.hide()
                w.deleteLater()
            for vid, label in want:
                btn = QPushButton(label)
                if vid == "copy_trace":
                    btn.setObjectName("primary")
                btn.clicked.connect(lambda _=False, x=vid: self.action.emit(x, self._key))
                self.flow.addWidget(btn)
                btn.show()
            self.flow.invalidate()


def simple_label(vid: str, obj: PathObject) -> str:
    if vid == "alert" and obj.row is not None and road_state(obj.row)[0] in (LOSSY, SLOW, CLOSED, CUT):
        return "Tell me when it clears"
    return verb(vid).simple
