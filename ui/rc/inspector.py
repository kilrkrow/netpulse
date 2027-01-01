"""The inspector: what is known about the selected thing, and everything that can be done with it."""

from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton, QScrollArea, QSizePolicy,
                               QVBoxLayout, QWidget)

from core.rc.actions import PathObject, verbs_for
from core.rc.describe import facts_of, inspector_title
from core.rc.model import PathSnapshot, Verdict
from ui.rc import theme


class FlowLayout(QLayout):
    """Buttons in a row that wraps, like text."""

    def __init__(self, parent=None, gap: int = 6):
        super().__init__(parent)
        self._items: list = []
        self._gap = gap
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._place(QRect(0, 0, w, 0), True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        return s

    def setGeometry(self, r):
        super().setGeometry(r)
        self._place(r, False)

    def _place(self, r: QRect, dry: bool) -> int:
        x, y, line = r.x(), r.y(), 0
        for it in self._items:
            if it.widget() is not None and it.widget().isHidden():
                continue
            s = it.sizeHint()
            if x > r.x() and x + s.width() > r.right() + 1:
                x, y, line = r.x(), y + line + self._gap, 0
            if not dry:
                it.setGeometry(QRect(QPoint(x, y), s))
            x += s.width() + self._gap
            line = max(line, s.height())
        return y + line - r.y()


class Panel(QWidget):
    """A bordered panel in the instrument look."""

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.PANEL))
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawRect(0, 0, self.width() - 1, self.height() - 1)


class Inspector(Panel):
    action = Signal(str, str)                   # verb id, object key

    ROWS = 8

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.key = ""
        self._verbs: List[tuple] = []
        self.setMinimumWidth(360)
        root = QVBoxLayout(self)
        root.setContentsMargins(13, 10, 13, 10)
        root.setSpacing(8)
        head = QHBoxLayout()
        cap = QLabel("INSPECTOR")
        self.title = QLabel("")
        for w in (cap, self.title):
            theme.style(w, theme.mono(8.5, True), theme.CYAN)
        head.addWidget(cap)
        head.addSpacing(12)
        head.addWidget(self.title, 1)
        root.addLayout(head)
        holder = QWidget()
        holder.setStyleSheet(f"background: {theme.PANEL};")
        grid = QGridLayout(holder)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(3)
        grid.setColumnStretch(1, 1)
        self.facts = []
        for i in range(self.ROWS):
            k, v = QLabel(""), QLabel("")
            theme.style(k, theme.mono(8), theme.DIM)
            k.setMinimumWidth(108)
            theme.style(v, theme.ui_font(9.4))
            v.setWordWrap(True)
            v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(k, i, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(v, i, 1)
            self.facts.append((k, v))
        grid.setRowStretch(self.ROWS, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(holder)
        root.addWidget(scroll, 1)
        self.buttons = QWidget()
        self.buttons.setObjectName("flowHolder")
        self.buttons.setStyleSheet("QWidget#flowHolder { background: transparent; }")
        sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        sp.setHeightForWidth(True)
        self.buttons.setSizePolicy(sp)
        self.flow = FlowLayout(self.buttons)
        root.addWidget(self.buttons)

    def show_object(self, obj: Optional[PathObject], snap: PathSnapshot, verdict: Optional[Verdict]) -> None:
        if obj is None:
            return
        self.key = obj.key
        self.title.setText(inspector_title(obj, snap))
        facts = facts_of(obj, snap, verdict, self.ctl)
        for i, (k, v) in enumerate(self.facts):
            cap, text = facts[i] if i < len(facts) else ("", "")
            if k.text() != cap:
                k.setText(cap)
            if v.text() != text:                # replacing unchanged text would drop the user's selection
                v.setText(text)
            k.setVisible(bool(cap))
            v.setVisible(bool(cap))
        verbs = [(v.id, v.button if "alert" in v.id or not _renamed(v, obj) else v.label(obj), v.enabled(obj))
                 for v in verbs_for(obj) if v.button]
        if verbs != self._verbs:
            self._verbs = verbs
            while self.flow.count():
                w = self.flow.takeAt(0).widget()
                w.hide()
                w.deleteLater()
            for vid, label, on in verbs:
                b = QPushButton(label)
                b.setEnabled(on)
                b.setProperty("verb", vid)
                if not on:
                    b.setToolTip("This is the path your connection is judged by. Change it in Settings.")
                b.clicked.connect(lambda _=False, x=vid: self.action.emit(x, self.key))
                self.flow.addWidget(b)
                b.show()
            self.buttons.updateGeometry()


def _renamed(v, obj: PathObject) -> bool:
    """Verbs that say what they will do next (Show hops / Hide hops, Pause / Resume) use their live label."""
    return v.id in ("toggle_hops", "pause_row", "pause_hop", "expand")
