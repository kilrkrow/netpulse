"""Settings for the root-cause view: target, probe interval, label overrides, lookups, location source, notifications."""

from __future__ import annotations

import ipaddress

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from core.location import (CUSTOM_FIELD_LABELS, CUSTOM_FIELDS, LITE_SIGNUP_URL, SECRET_CUSTOM, SECRET_IO_KEY,
                           SOURCE_CUSTOM, SOURCE_IO, SOURCE_LITE, SOURCES, attribution_for, lite_file_warning,
                           validate_custom_mapping, validate_custom_url, validate_header_name)
from core.secrets import KeyringSecretStore, SecretStoreError

from core.rc.model import DISH_LABEL_MAX, SEG_DISH, SEG_GATEWAY, SEG_INTERNET, SEGMENT_NAMES
from core.rc.settings import (GRAPH_POINTS, PING_INTERVAL_MS, PING_TIMEOUT_MS, STALE_REMOVE_MIN, STALE_TCP_S,
                              STALE_UDP_OPEN_S, STALE_UDP_S)
from ui.rc import theme


class SettingsDialog(QDialog):
    def __init__(self, settings_store, on_applied=None, parent=None, secrets=None, on_alerts=None, programs=None):
        super().__init__(parent)
        self.store = settings_store
        self.secrets = secrets if secrets is not None else KeyringSecretStore()
        self.on_applied = on_applied
        self.programs = programs                    # core.rc.progwatch.ProgramWatcher, or None
        self.setWindowTitle("NetPulse Settings")
        self.setMinimumWidth(480)
        s = settings_store.value
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 10)
        self._body = QWidget()
        lay = QVBoxLayout(self._body)
        self._scroll = QScrollArea()                # the settings scroll on a small screen; Save stays in view
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(self._body)
        outer.addWidget(self._scroll, 1)
        form = QFormLayout()
        self.target = QLineEdit(s.target)
        self.target.setPlaceholderText("1.1.1.1")
        form.addRow("Probe target", self.target)
        self.interval = QDoubleSpinBox()
        self.interval.setRange(0.5, 10.0)
        self.interval.setSingleStep(0.5)
        self.interval.setSuffix(" s")
        self.interval.setValue(s.interval_s)
        self.interval.setFixedHeight(29)
        form.addRow("Probe interval", self.interval)
        self.dish = QLineEdit(s.dish_lan_ip)
        form.addRow("Dish address on the LAN", self.dish)
        self.dish_label = QLineEdit(s.dish_label)
        self.dish_label.setMaxLength(DISH_LABEL_MAX)
        self.dish_label.setPlaceholderText("Automatic: hop owner (e.g. STARLINK), else DISH")
        self.dish_label.setToolTip("Name shown over the dish / provider segment of the path. "
                                   "Leave blank to name it after the network that owns those hops.")
        form.addRow("Dish segment name", self.dish_label)
        self.notify = QCheckBox("Show a notification when an outage starts or ends")
        self.notify.setChecked(s.notifications)
        form.addRow("", self.notify)
        if on_alerts is not None:
            self.alerts_btn = QPushButton("Alert rules...")
            self.alerts_btn.clicked.connect(lambda: on_alerts(self))
            form.addRow("Alerts", self.alerts_btn)
        self.lookups = QCheckBox("Allow IP lookups (sends public addresses to Team Cymru, RDAP, DNS "
                                 "and the location source below)")
        self.lookups.setChecked(s.lookups_allowed)
        form.addRow("", self.lookups)
        self.autoid = QCheckBox("Identify hops by owner so the Starlink dish can be recognized")
        self.autoid.setChecked(s.auto_identify_hops)
        form.addRow("", self.autoid)
        self._build_location(form, s)
        form.addRow(self._section("PATHS"))
        self.watch_dns = QCheckBox("Watch this PC's DNS servers")
        self.watch_dns.setChecked(s.watch_dns)
        form.addRow("", self.watch_dns)
        self.watch_handoff = QCheckBox("Mark the hop where my provider hands traffic over (needs lookups)")
        self.watch_handoff.setChecked(s.watch_handoff)
        form.addRow("", self.watch_handoff)
        self.show_ports = QCheckBox("Show remote ports on program rows")
        self.show_ports.setChecked(s.show_ports)
        form.addRow("", self.show_ports)
        self.prog_list = QComboBox()
        self.prog_stop = QPushButton("Stop watching")
        self.prog_stop.clicked.connect(self._stop_program)
        pw = QWidget()
        pw.setObjectName("progRow")
        pw.setStyleSheet("QWidget#progRow { background: transparent; }")
        ph = QHBoxLayout(pw)
        ph.setContentsMargins(0, 0, 0, 0)
        ph.addWidget(self.prog_list, 1)
        ph.addWidget(self.prog_stop)
        form.addRow("Watched programs", pw)
        self._fill_programs()
        form.addRow(self._section("STALE TRAFFIC"))
        self.stale_remove = QCheckBox("Automatically remove stale traffic")
        self.stale_remove.setChecked(s.stale_remove)
        form.addRow("", self.stale_remove)
        self.stale_remove_min = self._spin(STALE_REMOVE_MIN, s.stale_remove_min, " min")
        self.stale_remove_min.setEnabled(s.stale_remove)
        self.stale_remove.toggled.connect(self.stale_remove_min.setEnabled)
        form.addRow("Remove after", self.stale_remove_min)
        self.stale_tcp_s = self._spin(STALE_TCP_S, s.stale_tcp_s, " s")
        form.addRow("TCP is stale after", self.stale_tcp_s)
        self.stale_udp_s = self._spin(STALE_UDP_S, s.stale_udp_s, " s")
        form.addRow("UDP is stale after", self.stale_udp_s)
        self.stale_udp_open_s = self._spin(STALE_UDP_OPEN_S, s.stale_udp_open_s, " s")
        form.addRow("UDP, port still open", self.stale_udp_open_s)
        form.addRow("", self._hint("Traffic is stale when the program closed the connection or, for UDP, went quiet. A removed "
                                   "row loses its history and comes back if the program connects again. Pinned rows and rows "
                                   "whose hops you show are never removed."))
        form.addRow(self._section("PINGS AND GRAPH"))
        self.ping_interval = self._spin(PING_INTERVAL_MS, s.ping_interval_ms, " ms")
        form.addRow("Interval", self.ping_interval)
        self.ping_timeout = self._spin(PING_TIMEOUT_MS, s.ping_timeout_ms, " ms")
        form.addRow("Timeout", self.ping_timeout)
        self.graph_points = self._spin(GRAPH_POINTS, s.graph_points, " pts")
        form.addRow("Graph", self.graph_points)
        lay.addLayout(form)

        lay.addWidget(self._section("YOUR HOP LABELS"))
        self.overrides = QComboBox()
        self._fill_overrides()
        lay.addWidget(self.overrides)
        self.remove_btn = QPushButton("Remove selected label")
        self.remove_btn.clicked.connect(self._remove_override)
        lay.addWidget(self.remove_btn)
        hint = QLabel("Right-click a hop in the path to label it as Gateway, Dish or Internet.")
        hint.setStyleSheet(f"color: {theme.DIM};")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self._save)
        box.rejected.connect(self.reject)
        holder = QHBoxLayout()
        holder.setContentsMargins(11, 0, 11, 0)
        holder.addWidget(box)
        outer.addLayout(holder)
        self._box = box
        self._fit()

    def _fill_programs(self) -> None:
        self.prog_list.clear()
        names = self.programs.programs() if self.programs is not None else []
        for n in names:
            self.prog_list.addItem(n, n)
        if not names:
            self.prog_list.addItem("(none)", None)
        self.prog_stop.setEnabled(bool(names))

    def _stop_program(self) -> None:
        p = self.prog_list.currentData()
        if p:
            self.programs.forget(p)
            self._fill_programs()

    # ------------------------------------------------------------------ location source
    @staticmethod
    def _hint(text: str, color: str = theme.DIM) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(f"color: {color};")
        lbl.setWordWrap(True)
        lbl.setOpenExternalLinks(True)
        return lbl

    @staticmethod
    def _link(url: str, text: str = "") -> str:
        return f'<a href="{url}" style="color: {theme.CYAN};">{text or url}</a>'

    def _file_row(self, value: str, placeholder: str):
        edit = QLineEdit(value)
        edit.setPlaceholderText(placeholder)
        btn = QPushButton("Browse...")
        btn.setFixedHeight(29)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        h.addWidget(edit, 1)
        h.addWidget(btn)
        btn.clicked.connect(lambda: self._browse(edit))
        return row, edit

    def _browse(self, edit: QLineEdit) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose an IP2Location BIN file", edit.text(),
                                              "IP2Location BIN (*.BIN *.bin);;All files (*)")
        if path:
            edit.setText(path)

    def _secret_edit(self, name: str, empty_hint: str) -> QLineEdit:
        edit = QLineEdit()
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        saved = self.secrets.has(name)
        edit.setPlaceholderText("Saved in the OS secure store. Type to replace." if saved else empty_hint)
        return edit

    def _sub_form(self, parent: QWidget) -> QFormLayout:
        f = QFormLayout(parent)
        f.setContentsMargins(0, 0, 0, 0)
        f.setVerticalSpacing(self._row_gap)         # nested rows keep the dialog's row pitch
        return f

    def _build_location(self, form: QFormLayout, s) -> None:
        self._row_gap = 6                           # the 29 px rows of this dialog sit 35 px apart
        form.addRow(self._section("LOCATION LOOKUPS"))
        self.loc_source = QComboBox()
        for sid, label in SOURCES:
            self.loc_source.addItem(label, sid)
        i = self.loc_source.findData(s.location_source)
        self.loc_source.setCurrentIndex(max(0, i))
        self.loc_source.setFixedHeight(29)
        form.addRow("Location source", self.loc_source)

        nest = QWidget()
        nest.setObjectName("locationNest")
        nest.setStyleSheet("QWidget#locationNest, QWidget#locationPanel, QWidget#locationPanel QLabel "
                           "{ background: transparent; }")
        nv = QVBoxLayout(nest)
        nv.setContentsMargins(16, 0, 0, 0)          # dependent fields sit indented under the dropdown
        nv.setSpacing(6)
        self.loc_consent_note = self._hint("Lookups are off, so no location source is used.", theme.WARN)
        nv.addWidget(self.loc_consent_note)

        # IP2Location LITE (local file)
        self.lite_panel = QWidget()
        self.lite_panel.setObjectName("locationPanel")
        lf = self._sub_form(self.lite_panel)
        row, self.lite_db = self._file_row(s.location_lite_db, "IP2LOCATION-LITE-DB5.BIN")
        lf.addRow("DB5 BIN file", row)
        row, self.lite_asn = self._file_row(s.location_lite_asn_db, "Optional: IP2LOCATION-LITE-ASN.BIN")
        lf.addRow("ASN BIN file", row)
        self.lite_warn = self._hint("", theme.WARN)
        lf.addRow(self.lite_warn)
        lf.addRow(self._hint("The free LITE files are never bundled with NetPulse. "
                             f"Sign up at {self._link(LITE_SIGNUP_URL, 'ip2location.com')}, then download "
                             "DB5 LITE (and optionally ASN LITE) in BIN format."))
        self.lite_db.textChanged.connect(self._update_lite_warning)
        self.lite_asn.textChanged.connect(self._update_lite_warning)
        nv.addWidget(self.lite_panel)

        # IP2Location.io (HTTPS)
        self.io_panel = QWidget()
        self.io_panel.setObjectName("locationPanel")
        iof = self._sub_form(self.io_panel)
        self.io_key = self._secret_edit(SECRET_IO_KEY, "Optional. Blank = keyless (1,000 lookups a day)")
        iof.addRow("API key", self.io_key)
        self.io_forget = QCheckBox("Forget the saved key")
        self.io_forget.setVisible(self.secrets.has(SECRET_IO_KEY))
        iof.addRow("", self.io_forget)
        self.io_err = self._hint("", theme.FAIL)
        iof.addRow(self.io_err)
        iof.addRow(self._hint("A free key allows 50,000 lookups a month. The key is kept in the OS secure "
                              "store, never in the settings file."))
        nv.addWidget(self.io_panel)

        # Custom
        self.custom_panel = QWidget()
        self.custom_panel.setObjectName("locationPanel")
        cf = self._sub_form(self.custom_panel)
        self.custom_url = QLineEdit(s.location_custom_url)
        self.custom_url.setPlaceholderText("https://example.com/json/{ip}")
        cf.addRow("URL", self.custom_url)
        self.custom_url_err = self._hint("", theme.FAIL)
        cf.addRow(self.custom_url_err)
        self.custom_header = QLineEdit(s.location_custom_header)
        self.custom_header.setPlaceholderText("Header name (optional)")
        self.custom_secret = self._secret_edit(SECRET_CUSTOM, "Key or header value (optional)")
        self.custom_secret.setToolTip("Sent as the header value when a header name is set, and used for {key} "
                                      "in the URL. Kept in the OS secure store.")
        pair = QWidget()
        pair.setObjectName("locationPanel")
        ph = QHBoxLayout(pair)
        ph.setContentsMargins(0, 0, 0, 0)
        ph.setSpacing(6)
        ph.addWidget(self.custom_header, 1)
        ph.addWidget(self.custom_secret, 1)
        cf.addRow("Header / key", pair)
        self.custom_forget = QCheckBox("Forget the saved key")
        self.custom_forget.setVisible(self.secrets.has(SECRET_CUSTOM))
        cf.addRow("", self.custom_forget)
        self.custom_map = {}
        grid_w = QWidget()
        grid_w.setObjectName("locationPanel")
        grid = QGridLayout(grid_w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(self._row_gap)
        order = ("country", "region", "city", "as_name", "lat", "lon")     # two per row
        for i, k in enumerate(order):
            e = QLineEdit(s.location_custom_map.get(k, ""))
            e.setPlaceholderText(f"e.g. data.{k}")
            self.custom_map[k] = e
            r, c = divmod(i, 2)
            lbl = QLabel(CUSTOM_FIELD_LABELS[k])
            grid.addWidget(lbl, r, c * 2)
            grid.addWidget(e, r, c * 2 + 1)
            e.textChanged.connect(self._update_custom_errors)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        cf.addRow("JSON paths", grid_w)
        self.custom_err = self._hint("", theme.FAIL)
        cf.addRow(self.custom_err)
        self.custom_url.textChanged.connect(self._update_custom_errors)
        self.custom_header.textChanged.connect(self._update_custom_errors)
        nv.addWidget(self.custom_panel)

        self.loc_attr = self._hint("")
        nv.addWidget(self.loc_attr)
        form.addRow(nest)

        for e in [self.lite_db, self.lite_asn, self.io_key, self.custom_url, self.custom_header, self.custom_secret,
                  *self.custom_map.values()]:
            e.setFixedHeight(29)                    # same row height as the rest of this dialog
        self.loc_source.currentIndexChanged.connect(self._update_location)
        self.lookups.toggled.connect(self._update_location)
        self._update_lite_warning()
        self._update_custom_errors()
        self._update_location()

    def _update_lite_warning(self) -> None:
        msgs = [w for w in (lite_file_warning(self.lite_db.text().strip()),
                            lite_file_warning(self.lite_asn.text().strip())) if w]
        if len(msgs) == 2 and msgs[0] == msgs[1]:
            msgs = msgs[:1]
        self.lite_warn.setText(" ".join(msgs))
        self.lite_warn.setVisible(bool(msgs) and self.loc_source.currentData() == SOURCE_LITE)

    def _custom_errors(self):
        url = self.custom_url.text().strip()
        url_err = validate_custom_url(url) if (url or self.loc_source.currentData() == SOURCE_CUSTOM) else ""
        other = ""
        if self.loc_source.currentData() == SOURCE_CUSTOM:
            other = validate_header_name(self.custom_header.text()) or                 validate_custom_mapping({k: e.text() for k, e in self.custom_map.items()})
        return url_err, other

    def _update_custom_errors(self) -> None:
        url_err, other = self._custom_errors()
        self.custom_url_err.setText(url_err)
        self.custom_url_err.setVisible(bool(url_err))
        self.custom_err.setText(other)
        self.custom_err.setVisible(bool(other))
        if self.isVisible():
            self._fit()

    def _update_location(self) -> None:
        sid = self.loc_source.currentData()
        self.lite_panel.setVisible(sid == SOURCE_LITE)
        self.io_panel.setVisible(sid == SOURCE_IO)
        self.custom_panel.setVisible(sid == SOURCE_CUSTOM)
        self.io_err.setVisible(bool(self.io_err.text()))
        self.loc_consent_note.setVisible(sid != SOURCES[0][0] and not self.lookups.isChecked())
        attr = attribution_for(sid)
        if attr:
            self.loc_attr.setText(f"{attr[0]} {self._link(attr[1])}.")
        self.loc_attr.setVisible(bool(attr))
        self._update_lite_warning()
        self._update_custom_errors()
        if self.isVisible():                        # re-fit once shown; before that the first show sizes it
            self._fit()

    def _fit(self) -> None:
        """Resize to the content (adjustSize caps at 2/3 of the screen and would squeeze the rows)."""
        hint = self._body.sizeHint()
        hint.setHeight(self._body.layout().totalHeightForWidth(max(self.width(), hint.width()))
                       if self._body.layout().hasHeightForWidth() else hint.height())
        hint.setHeight(hint.height() + self._box.sizeHint().height() + 24)
        scr = self.screen().availableGeometry() if self.screen() else None
        h = min(hint.height(), scr.height() - 40) if scr else hint.height()
        self.resize(max(self.width(), hint.width()), h)

    def _save_secret(self, name: str, edit: QLineEdit, forget: QCheckBox, err_label: QLabel) -> bool:
        value = edit.text().strip()
        try:
            if value:
                self.secrets.set(name, value)
            elif forget.isChecked():
                self.secrets.delete(name)
        except SecretStoreError as exc:
            err_label.setText(f"Key not saved: {exc}.")
            err_label.setVisible(True)
            return False
        edit.clear()
        return True

    @staticmethod
    def _section(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setContentsMargins(0, 8, 0, 0)         # a clear gap above each section heading
        return lbl

    @staticmethod
    def _spin(rng, value, suffix) -> QSpinBox:
        sp = QSpinBox()
        sp.setRange(rng[0], rng[1])
        sp.setSuffix(suffix)
        sp.setValue(value)
        sp.setFixedHeight(29)                       # same height as the line edits and combo boxes in this dialog
        return sp

    def _fill_overrides(self) -> None:
        self.overrides.clear()
        ov = self.store.value.label_overrides
        if not ov:
            self.overrides.addItem("(none set)", None)
            return
        own = self.store.value.dish_label.strip()
        for k, seg in sorted(ov.items()):
            name = own.upper() if seg == SEG_DISH and own else SEGMENT_NAMES.get(seg, seg)
            self.overrides.addItem(f"{k.split(':', 1)[1]}  ->  {name.title()}", k)

    def _remove_override(self) -> None:
        k = self.overrides.currentData()
        if k:
            self.store.set_override(k, "")
            self._fill_overrides()

    def _save(self) -> None:
        target = self.target.text().strip() or "1.1.1.1"
        try:
            ipaddress.ip_address(target)
        except ValueError:
            QMessageBox.warning(self, "Settings", "The probe target must be an IP address, for example 1.1.1.1 or 8.8.8.8.")
            return
        dish = self.dish.text().strip() or "192.168.100.1"
        try:
            ipaddress.ip_address(dish)
        except ValueError:
            QMessageBox.warning(self, "Settings", "The dish address must be an IP address.")
            return
        url_err, other = self._custom_errors()
        if url_err or other:                        # an http:// or otherwise bad Custom source is never saved
            self._update_custom_errors()
            if url_err:
                self.custom_url.setFocus()
            return
        sid = self.loc_source.currentData()
        if sid == SOURCE_IO and not self._save_secret(SECRET_IO_KEY, self.io_key, self.io_forget, self.io_err):
            return
        if sid == SOURCE_CUSTOM and not self._save_secret(SECRET_CUSTOM, self.custom_secret, self.custom_forget,
                                                          self.custom_err):
            return
        s = self.store.value
        s.location_source = sid
        s.location_lite_db = self.lite_db.text().strip()
        s.location_lite_asn_db = self.lite_asn.text().strip()
        s.location_custom_url = self.custom_url.text().strip()
        s.location_custom_header = self.custom_header.text().strip()
        s.location_custom_map = {k: e.text().strip() for k, e in self.custom_map.items() if e.text().strip()}
        s.target, s.interval_s, s.dish_lan_ip = target, float(self.interval.value()), dish
        s.dish_label = self.dish_label.text().strip()
        s.notifications = self.notify.isChecked()
        s.lookups_allowed = self.lookups.isChecked()
        if s.lookups_allowed:
            s.lookups_notice_seen = True
        s.auto_identify_hops = self.autoid.isChecked()
        s.watch_dns, s.watch_handoff = self.watch_dns.isChecked(), self.watch_handoff.isChecked()
        s.show_ports = self.show_ports.isChecked()
        s.stale_remove = self.stale_remove.isChecked()
        for name in ("stale_remove_min", "stale_tcp_s", "stale_udp_s", "stale_udp_open_s"):
            setattr(s, name, int(getattr(self, name).value()))
        s.ping_interval_ms = int(self.ping_interval.value())
        s.ping_timeout_ms = int(self.ping_timeout.value())
        s.graph_points = int(self.graph_points.value())
        self.store.save()
        if self.on_applied:
            self.on_applied()
        self.accept()
