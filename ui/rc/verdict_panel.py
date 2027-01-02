"""The verdict banner: status block, plain-English headline, explanation and evidence; the Add box and view switch."""

from __future__ import annotations

import html
import time
from typing import List, Optional

from PySide6.QtCore import Qt, QStringListModel, Signal
from PySide6.QtGui import QAction, QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QCompleter, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSizePolicy,
                               QTextBrowser, QToolButton, QVBoxLayout, QWidget)

from core.rc.model import KIND_DEGRADED, KIND_OUTAGE, Verdict
from core.rc.outages import fmt_duration, fmt_time
from ui.rc import theme
from ui.rc.icons import search_icon
from ui.rc.inspector import Panel

STATUS_TAG = {"ok": "OK", "info": "--", "warn": "!!", "fail": "XX"}
VIEW_LABELS = (("technical", "Technical"), ("compact", "Compact"), ("simple", "Simple"))
BTN_H = 30


class StatusBlock(QWidget):
    """A square status lamp: two-letter glyph in a glowing 1px frame."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.kind = "measuring"
        self.setFixedSize(76, 76)

    def set_kind(self, kind: str) -> None:
        self.kind = kind
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        col = QColor(theme.KIND_COLORS.get(self.kind, theme.UNKNOWN))
        glow = QColor(col)
        glow.setAlphaF(0.10)
        p.fillRect(self.rect(), glow)
        p.setPen(QPen(col, 1))
        p.drawRect(0, 0, self.width() - 1, self.height() - 1)
        p.drawRect(4, 4, self.width() - 9, self.height() - 9)
        p.setFont(theme.mono(24, True))
        p.setPen(col)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, theme.KIND_GLYPH.get(self.kind, "??"))


class VerdictPanel(Panel):
    copy_report = Signal()
    open_settings = Signal()
    add_requested = Signal(str)
    lookup_requested = Signal(str)
    view_changed = Signal(str)
    stale_toggled = Signal(bool)
    more_menu = Signal(object)                  # a QMenu the window fills (screenshots, export)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last_html = ""
        self._simple = False
        self._head_col = ""
        root = QHBoxLayout(self)
        root.setContentsMargins(13, 8, 11, 10)
        root.setSpacing(16)
        self.block = StatusBlock()
        box = QVBoxLayout()
        box.setContentsMargins(0, 5, 0, 0)
        box.addWidget(self.block)
        box.addStretch()
        root.addLayout(box)

        mid = QVBoxLayout()
        mid.setSpacing(4)
        self.headline = QLabel("Starting...")
        theme.style(self.headline, theme.ui_font(16, True))
        self.headline.setWordWrap(True)
        self.explain = QLabel("")
        theme.style(self.explain, theme.ui_font(10.2))
        self.explain.setWordWrap(True)
        self.meta = QLabel("")
        theme.style(self.meta, theme.mono(8.2), theme.DIM)
        mid.addWidget(self.headline)
        mid.addWidget(self.explain)
        line = QHBoxLayout()                    # always in view, and beside nothing else
        line.addWidget(self.meta)
        line.addStretch()
        self.stale = QCheckBox("Hide stale traffic")
        theme.style(self.stale, theme.ui_font(9.2), theme.DIM)
        self.stale.setToolTip("Leave out rows whose program has closed the connection. Pinned rows and rows whose hops you "
                              "show stay.")
        self.stale.toggled.connect(self.stale_toggled)
        self.stale.hide()
        line.addWidget(self.stale)
        mid.addLayout(line)
        self.evidence = QTextBrowser()
        self.evidence.setFrameShape(QTextBrowser.Shape.NoFrame)
        self.evidence.setStyleSheet(f"QTextBrowser {{ background: {theme.PANEL_HI}; border: 1px solid {theme.BORDER}; }}")
        self.evidence.setFixedHeight(66)
        self.evidence.document().setDocumentMargin(5)
        self.evidence.setOpenLinks(False)
        self.evidence.setAccessibleName("Evidence")
        mid.addWidget(self.evidence)
        mid.addStretch()
        root.addLayout(mid, 1)

        side = QWidget()
        side.setObjectName("verdictSide")
        side.setStyleSheet("QWidget#verdictSide { background: transparent; }")
        side.setFixedWidth(268)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.add_edit = QLineEdit()
        self.add_edit.setPlaceholderText("Host, IP or program")
        self.add_edit.setAccessibleName("Add a host, an address or a program")
        self.add_edit.setFixedHeight(BTN_H)
        self.add_edit.returnPressed.connect(self._add)
        self.look_action = QAction(search_icon(), "Look up only, without watching it", self)
        self.look_action.triggered.connect(self._look)
        self.add_edit.addAction(self.look_action, QLineEdit.ActionPosition.TrailingPosition)
        self._recent = QStringListModel([], self)
        comp = QCompleter(self._recent, self)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        self.add_edit.setCompleter(comp)
        self.add_btn = QPushButton("+ Add")
        self.add_btn.setObjectName("primary")
        self.add_btn.setFixedSize(64, BTN_H)
        self.add_btn.setStyleSheet("padding: 0; min-width: 62px;")
        self.add_btn.clicked.connect(self._add)
        row.addWidget(self.add_edit, 1)
        row.addWidget(self.add_btn)
        sv.addLayout(row)
        seg = QHBoxLayout()
        seg.setSpacing(0)
        self.view_group = QButtonGroup(self)
        self.view_btns = {}
        for vid, label in VIEW_LABELS:
            b = QPushButton(label)
            b.setObjectName("segment")
            b.setCheckable(True)
            b.setFixedHeight(BTN_H + 1)
            b.clicked.connect(lambda _=False, v=vid: self.view_changed.emit(v))
            self.view_group.addButton(b)
            self.view_btns[vid] = b
            seg.addWidget(b, 1)
        self.view_btns["technical"].setChecked(True)
        sv.addLayout(seg)
        self.button_row = QWidget()
        self.button_row.setObjectName("verdictSide")
        br = QHBoxLayout(self.button_row)
        br.setContentsMargins(0, 0, 0, 0)
        br.setSpacing(6)
        self.copy_btn = QToolButton()
        self.copy_btn.setText("Copy report")
        self.copy_btn.setObjectName("split")
        self.copy_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.copy_btn.setToolTip("Copy a plain-text report of this verdict, the paths and recent outages. "
                                 "The arrow has screenshots and CSV export.")
        self.copy_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.copy_btn.setFixedHeight(BTN_H)
        self.copy_btn.clicked.connect(self.copy_report)
        self.more = QMenu(self.copy_btn)
        self.more.aboutToShow.connect(lambda: self.more_menu.emit(self.more))
        self.copy_btn.setMenu(self.more)
        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setFixedHeight(BTN_H)
        self.settings_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.settings_btn.clicked.connect(self.open_settings)
        br.addWidget(self.copy_btn, 1)
        br.addWidget(self.settings_btn, 1)
        sv.addWidget(self.button_row)
        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet(f"color: {theme.WARN}; font-size: 8.5pt;")
        sv.addWidget(self.hint)
        sv.addStretch()
        root.addWidget(side)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(152)

    # ------------------------------------------------------------------ add box and views
    def _add(self) -> None:
        t = self.add_edit.text().strip()
        if t:
            self.add_requested.emit(t)
        else:
            self.add_edit.setFocus()

    def _look(self) -> None:
        t = self.add_edit.text().strip()
        if t:
            self.lookup_requested.emit(t)
        else:
            self.add_edit.setFocus()

    def set_hint(self, text: str) -> None:
        self.hint.setText(text)

    def set_stale(self, offered: bool, hide: bool, count: int) -> None:
        """Offered while a program is watched; the number says how many rows it is about."""
        self.stale.setVisible(offered and not self._simple)
        self.stale.setText(f"Hide stale traffic ({count})" if count else "Hide stale traffic")
        if self.stale.isChecked() != hide:
            self.stale.blockSignals(True)
            self.stale.setChecked(hide)
            self.stale.blockSignals(False)

    def set_recent(self, items: List[str]) -> None:
        self._recent.setStringList(items)

    def set_view(self, view: str) -> None:
        self.view_btns[view].setChecked(True)
        self._simple = view == "simple"
        self.add_edit.setPlaceholderText("Where to?" if self._simple else "Host, IP or program")
        self.meta.setVisible(not self._simple)
        self.evidence.setVisible(not self._simple)
        self.setMinimumHeight(118 if self._simple else 152)
        self.button_row.setVisible(not self._simple)
        theme.style(self.explain, theme.ui_font(11.2 if self._simple else 10.2))

    # ------------------------------------------------------------------ verdict
    def show_verdict(self, v: Verdict, now: Optional[float] = None, simple: Optional[tuple] = None) -> None:
        now = now if now is not None else time.time()
        col = theme.KIND_COLORS.get(v.kind, theme.UNKNOWN)
        self.block.set_kind(v.kind)
        head, text = simple if self._simple and simple else (v.headline, v.explanation)
        self.headline.setText(head)
        if col != self._head_col:
            self._head_col = col
            theme.style(self.headline, theme.ui_font(16, True), col)
        self.explain.setText(text)
        bits = [f"CONFIDENCE {v.confidence.upper()}"]
        if v.kind in (KIND_OUTAGE, KIND_DEGRADED) and v.since_ts:
            bits.append(f"SINCE {fmt_time(v.since_ts)[11:]} ({fmt_duration(max(0.0, now - v.since_ts))})")
        bits.append(f"COMPARED ACROSS {v.compared} PATHS" if v.compared > 1 else "BASED ON THIS PC'S OWN PROBES")
        room = self.evidence.width() - (self.stale.sizeHint().width() + 12 if self.stale.isVisible() else 0)
        fm = QFontMetrics(theme.mono(8.2))
        while len(bits) > 2 and fm.horizontalAdvance("   |   ".join(bits)) > room:
            bits.pop()                          # an outage in the smallest window; the evidence counts the paths too
        self.meta.setText("   |   ".join(bits))
        rows = []
        for e in v.evidence:
            c = theme.STATUS_COLORS.get(e.status, theme.DIM)
            tag = STATUS_TAG.get(e.status, "--")
            rows.append(f'<tr><td style="color:{c}; font-family:\'{theme.mono_family()}\'; padding-right:8px; '
                        f'white-space:pre;">[{tag}]</td>'
                        f'<td style="color:{theme.TEXT if e.status != "ok" else theme.DIM};">{html.escape(e.text)}</td></tr>')
        doc = ('<table cellspacing="0" cellpadding="0" style="font-size:9.4pt;">' + "".join(rows) + "</table>"
               if rows else f'<span style="color:{theme.DIM};">No evidence yet.</span>')
        if doc != self._last_html:
            sb = self.evidence.verticalScrollBar()
            pos = sb.value()
            self.evidence.setHtml(doc)
            sb.setValue(pos)
            self._last_html = doc
