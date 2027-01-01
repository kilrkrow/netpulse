"""Alert rules and their log, in one window opened from Settings or from "Alert me" on a path."""

from __future__ import annotations

from typing import List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
                               QLineEdit, QPushButton, QSpinBox, QTableWidgetItem, QVBoxLayout)

from core.alerts import METRICS, OPERATORS, AlertManager, AlertRule
from ui.rc import theme
from ui.rc.dialogs import _caption, _dim, _table
from ui.rc.widgets import harden_text

EVERY = "Every destination you added"


class RuleDialog(QDialog):
    """Edits a copy: nothing changes until OK."""

    def __init__(self, rule: Optional[AlertRule] = None, targets: Optional[List[Tuple[str, str]]] = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Alert rule")
        self.setMinimumWidth(420)
        self._rule = rule
        r = rule or AlertRule(name="", metric="last_rtt", operator=">", threshold=100.0)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(r.name)
        self.name.setPlaceholderText("For example: High latency")
        form.addRow("Name", self.name)
        self.target = QComboBox()
        self.target.addItem(EVERY, "")
        for key, label in targets or []:
            self.target.addItem(label, key)
        if r.target and self.target.findData(r.target) < 0:
            self.target.addItem(r.target_name or r.target, r.target)
        self.target.setCurrentIndex(max(0, self.target.findData(r.target)))
        form.addRow("Watch", self.target)
        self.metric = QComboBox()
        for key, (label, unit) in METRICS.items():
            self.metric.addItem(f"{label} ({unit})", key)
        self.metric.setCurrentIndex(max(0, self.metric.findData(r.metric)))
        form.addRow("Figure", self.metric)
        self.op = QComboBox()
        self.op.addItems(list(OPERATORS))
        self.op.setCurrentIndex(max(0, self.op.findText(r.operator)))
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0.0, 100000.0)
        self.threshold.setDecimals(1)
        self.threshold.setValue(r.threshold)
        pair = QHBoxLayout()
        pair.addWidget(self.op)
        pair.addWidget(self.threshold, 1)
        form.addRow("Is", pair)
        self.cooldown = QSpinBox()
        self.cooldown.setRange(5, 3600)
        self.cooldown.setSuffix(" s")
        self.cooldown.setValue(r.cooldown_sec)
        form.addRow("At most once every", self.cooldown)
        self.enabled = QCheckBox("Enabled")
        self.enabled.setChecked(r.enabled)
        form.addRow("", self.enabled)
        lay.addLayout(form)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        harden_text(self)

    def rule(self) -> AlertRule:
        r = self._rule or AlertRule(name="", metric="last_rtt", operator=">", threshold=100.0)
        r.name = self.name.text().strip() or "Unnamed"
        r.metric, r.operator = self.metric.currentData(), self.op.currentText()
        r.threshold, r.cooldown_sec = self.threshold.value(), self.cooldown.value()
        r.enabled = self.enabled.isChecked()
        r.target = self.target.currentData() or ""
        r.target_name = self.target.currentText() if r.target else ""
        return r


class AlertsDialog(QDialog):
    def __init__(self, mgr: AlertManager, targets=None, on_change=None, parent=None):
        super().__init__(parent)
        self.mgr, self.targets, self.on_change = mgr, targets or [], on_change
        self.setWindowTitle("Alerts")
        self.resize(820, 520)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(_caption("ALERT RULES"))
        head.addStretch()
        for text, fn in (("Add rule", self.add), ("Edit", self.edit), ("Remove", self.remove)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            head.addWidget(b)
        lay.addLayout(head)
        self.rules = _table(["NAME", "WATCHES", "WHEN", "AT MOST EVERY", "STATE"], [190, 200, 190, 140, 60])
        self.rules.doubleClicked.connect(self.edit)
        lay.addWidget(self.rules, 2)
        head = QHBoxLayout()
        head.addWidget(_caption("ALERT LOG"))
        head.addStretch()
        clear = QPushButton("Clear log")
        clear.clicked.connect(self.clear)
        head.addWidget(clear)
        lay.addLayout(head)
        self.log = _table(["TIME", "RULE", "VALUE", "WHAT HAPPENED"], [90, 170, 100, 400])
        lay.addWidget(self.log, 1)
        lay.addWidget(_dim("An outage of your own connection always shows a notification; that is a separate switch in "
                           "Settings."))
        row = QHBoxLayout()
        row.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row.addWidget(close)
        lay.addLayout(row)
        mgr.log_updated.connect(self.refresh_log)
        self.refresh()
        self.refresh_log()
        harden_text(self)

    def refresh(self) -> None:
        self.rules.setRowCount(len(self.mgr.rules))
        for i, r in enumerate(self.mgr.rules):
            label, unit = METRICS.get(r.metric, (r.metric, ""))
            vals = [r.name, r.target_name or EVERY, f"{label} {r.operator} {r.threshold:g} {unit}", f"{r.cooldown_sec} s",
                    "ON" if r.enabled else "off"]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.ItemDataRole.UserRole, r.id)
                if j == 4:
                    it.setForeground(QColor(theme.OK if r.enabled else theme.DIM))
                self.rules.setItem(i, j, it)

    def refresh_log(self) -> None:
        events = list(reversed(self.mgr.log[-200:]))
        self.log.setRowCount(len(events))
        for i, e in enumerate(events):
            unit = METRICS.get(e.metric, ("", ""))[1]
            for j, v in enumerate([e.timestamp.strftime("%H:%M:%S"), e.rule_name, f"{e.value:.1f} {unit}",
                                   e.message]):
                self.log.setItem(i, j, QTableWidgetItem(v))

    def _current(self) -> Optional[AlertRule]:
        it = self.rules.item(self.rules.currentRow(), 0) if self.rules.currentRow() >= 0 else None
        return self.mgr.get_rule(it.data(Qt.ItemDataRole.UserRole)) if it else None

    def _changed(self) -> None:
        self.refresh()
        if self.on_change:
            self.on_change()

    def add(self) -> None:
        d = RuleDialog(targets=self.targets, parent=self)
        if d.exec() == QDialog.DialogCode.Accepted:
            self.mgr.add_rule(d.rule())
            self._changed()

    def edit(self) -> None:
        r = self._current()
        if r is None:
            return
        d = RuleDialog(r, self.targets, self)
        if d.exec() == QDialog.DialogCode.Accepted:
            d.rule()
            self._changed()

    def remove(self) -> None:
        r = self._current()
        if r is not None:
            self.mgr.remove_rule(r.id)
            self._changed()

    def clear(self) -> None:
        self.mgr.log.clear()
        self.refresh_log()
