"""The main window: the Path and Outages pages, the status bar and the tray icon."""

import csv
import datetime
import json
import os

from PySide6.QtCore import QStandardPaths, Qt, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QApplication, QFileDialog, QLabel, QMainWindow, QMenu, QMessageBox, QStatusBar,
                               QSystemTrayIcon, QTabWidget, QVBoxLayout, QWidget)

from core.alerts import AlertManager
from core.dossier import DossierEngine
from core.location import LocationService
from core.rc.names import clean_host
from core.secrets import KeyringSecretStore, MemorySecretStore
from ui.rc import theme
from ui.rc.alerts import AlertsDialog
from ui.rc.page import OutagePanel, PathPage
from ui.rc.settings_dialog import SettingsDialog
from ui.rc.tray import TrayManager, app_icon
from ui.rc.udp_helper import UdpHelper
from ui.rc.widgets import harden_text

CSV_HEADER = ["Session", "Timestamp", "Host", "Seq", "RTT_ms", "TTL", "IP", "Error"]


class MainWindow(QMainWindow):
    def __init__(self, runtime):
        super().__init__()
        self.rt = runtime
        self._in_outage = False
        self._bad_streak = 0
        self._good_streak = 0
        self._last_headline = ""
        self._hint_shown = False
        self._quitting = False
        self._alert_target = ""             # what the newest alert balloon was about
        self._said_until = 0.0
        self.setWindowIcon(app_icon())
        self.setWindowTitle("NetPulse - Network Diagnostic Tool")
        self.setMinimumSize(960, 690)
        scr = QGuiApplication.primaryScreen()
        free = scr.availableGeometry() if scr else None
        self.resize(min(1440, free.width() - 20) if free else 1440, min(960, free.height() - 40) if free else 960)

        s = runtime.settings.value
        self._alert_mgr = AlertManager()
        if s.alert_rules_saved:
            self._alert_mgr.load(s.alert_rules)
        # simulated runs never touch the real OS secure store
        self._secrets = MemorySecretStore() if runtime.is_sim else KeyringSecretStore()
        self._location = LocationService(runtime.settings, runtime.db, self._secrets)
        self._dossier = DossierEngine(self._location)
        self._udp = UdpHelper(self)
        if not runtime.is_sim:
            self._import_old_history()
        self._build_ui()
        self._build_tray()
        self._alert_mgr.alert_triggered.connect(self._on_alert)
        runtime.bridge.updated.connect(self._on_rc_update)
        runtime.bridge.outages_changed.connect(self._outage_page.refresh)
        if runtime.error:
            self._sb_label.setText("  " + runtime.error)
        harden_text(self)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 8, 12, 8)
        self._tabs = QTabWidget()
        self._tabs.setDocumentMode(True)
        self._tabs.tabBar().setDrawBase(False)
        self._path_page = PathPage(self.rt.ctl, self.rt.settings, self._alert_mgr, self._dossier, self._udp)
        self._outage_page = OutagePanel(self.rt.ctl)
        self._tabs.addTab(self._path_page, "Path")
        self._tabs.addTab(self._outage_page, "Outages")
        root.addWidget(self._tabs)
        pg = self._path_page
        pg.copy_report.connect(self._copy_report)
        pg.open_settings.connect(self._open_settings)
        pg.export_rows.connect(self._export_csv)
        pg.said.connect(self._say)
        pg.headline.connect(self._show_headline)
        pg.notify.connect(lambda t, x: self._tray_mgr.notify(t, x))
        pg.rules_changed.connect(self._save_rules)
        pg.verdict.more_menu.connect(self._fill_more)
        self._outage_page.copy_report.connect(self._copy_report)
        self._outage_page.open_settings.connect(self._open_settings)

        bar = QStatusBar()
        self.setStatusBar(bar)
        self._sb_label = QLabel("  Starting...")
        bar.addWidget(self._sb_label, 1)
        if self.rt.is_sim:
            sim = QLabel("SIMULATED DATA")
            sim.setStyleSheet(f"color: {theme.WARN}; padding: 2px 8px; font-size: 8.5pt; font-weight: bold;")
            bar.addPermanentWidget(sim)
        ver = QLabel(f"v{QApplication.applicationVersion()}")
        ver.setStyleSheet(f"color: {theme.DIMMER}; padding: 2px 8px; font-size: 8pt;")
        bar.addPermanentWidget(ver)

    def _build_tray(self):
        self._tray_mgr = TrayManager(self, on_show=self._show_window, on_copy=self._copy_report,
                                     on_settings=self._open_settings, on_about=self._show_about, on_exit=self._exit_app,
                                     simulate=self.rt.is_sim)
        self._tray = self._tray_mgr.tray
        self._tray.activated.connect(self._tray_activated)
        self._tray.messageClicked.connect(self._on_notification_clicked)
        self._tray_mgr.show()

    # ------------------------------------------------------------------ updates
    def _say(self, text: str) -> None:
        """A confirmation that stays in the status bar for a few seconds."""
        self._said_until = self.rt.ctl.clock() + 6.0
        self._sb_label.setText("  " + text)

    def _show_headline(self) -> None:
        self._sb_label.setText("  " + (self._path_page.verdict.headline.text() or self._last_headline))

    @Slot(object, object)
    def _on_rc_update(self, snap, verdict):
        self._path_page.update_data(snap, verdict)
        self._tray_mgr.set_verdict(verdict.kind, verdict.headline)
        self._last_headline = verdict.headline
        if snap.ts >= self._said_until:
            self._show_headline()
        # notifications: require two bad (or good) evaluations in a row so one blip never pops a balloon
        if verdict.kind == "outage":
            self._bad_streak, self._good_streak = self._bad_streak + 1, 0
        elif verdict.kind == "healthy":
            self._good_streak, self._bad_streak = self._good_streak + 1, 0
        if self.rt.settings.value.notifications and not self.rt.is_sim:
            if verdict.kind == "outage" and not self._in_outage and self._bad_streak >= 2:
                self._in_outage = True
                self._alert_target = ""
                self._tray_mgr.notify("NetPulse: connection problem", verdict.headline, warn=True)
            elif verdict.kind == "healthy" and self._in_outage and self._good_streak >= 3:
                self._in_outage = False
                self._tray_mgr.notify("NetPulse: back online", "The connection is answering again.")
        elif verdict.kind == "healthy":
            self._in_outage = False

    # ------------------------------------------------------------------ report, screenshot, CSV
    def _copy_report(self):
        QGuiApplication.clipboard().setText(self.rt.ctl.report_text())
        self._tray_mgr.notify("NetPulse", "Report copied to the clipboard.")
        self._say("Report copied to the clipboard")

    def _fill_more(self, m: QMenu) -> None:
        m.clear()
        m.addAction("Copy report").triggered.connect(self._copy_report)
        m.addSeparator()
        m.addAction("Copy screenshot to clipboard").triggered.connect(self._copy_screenshot)
        m.addAction("Save screenshot as PNG...").triggered.connect(self._save_screenshot)
        m.addSeparator()
        m.addAction("Export every row as CSV...").triggered.connect(lambda: self._export_csv([]))

    def _screenshot_name(self) -> str:
        return datetime.datetime.now().strftime("netpulse_%Y%m%d_%H%M%S.png")

    def _copy_screenshot(self) -> bool:
        pm = self.grab()
        if pm.isNull():
            return False
        QGuiApplication.clipboard().setPixmap(pm)
        self._say("Screenshot copied to the clipboard")
        return True

    def _save_screenshot_to(self, path: str) -> bool:
        pm = self.grab()
        if pm.isNull() or not path:
            return False
        if not path.lower().endswith(".png"):
            path += ".png"
        ok = pm.save(path, "PNG")
        if ok:
            self._say(f"Screenshot saved to {path}")
        return ok

    def _save_screenshot(self) -> None:
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation) or os.path.expanduser("~")
        path, _ = QFileDialog.getSaveFileName(self, "Save Screenshot", os.path.join(folder, self._screenshot_name()),
                                              "PNG Images (*.png)")
        if path and not self._save_screenshot_to(path):
            QMessageBox.warning(self, "Screenshot", "The screenshot could not be saved.")

    def csv_rows(self, ids: list) -> list:
        """The measurements of the given rows (all when empty), one line per ping."""
        snap = self.rt.ctl.snapshot
        out = []
        for r in (snap.rows if snap is not None else []):
            if (ids and r.id not in ids) or r.target is None:
                continue
            for i, s in enumerate(r.target.samples, 1):
                out.append([r.name, datetime.datetime.fromtimestamp(s.ts).isoformat(), r.host, i,
                            round(s.rtt_ms, 2) if s.ok and s.rtt_ms is not None else "", "", s.ip or r.ip or "",
                            "" if s.ok else (s.status or "timeout")])
        return out

    def write_csv(self, path: str, ids: list) -> int:
        rows = self.csv_rows(ids)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(CSV_HEADER)
            w.writerows(rows)
        return len(rows)

    def _export_csv(self, ids: list):
        if not self.csv_rows(ids):
            QMessageBox.information(self, "Export", "No data to export yet.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export CSV", "netpulse_export.csv", "CSV Files (*.csv)")
        if not path:
            return
        try:
            n = self.write_csv(path, ids)
        except OSError as exc:
            QMessageBox.warning(self, "Export", f"The file could not be written:\n{exc.strerror or exc}")
            return
        self._say(f"{n} measurements saved to {path}")

    # ------------------------------------------------------------------ settings and alerts
    def _open_settings(self):
        self.show()
        self._settings_dialog().exec()

    def _settings_dialog(self) -> SettingsDialog:
        return SettingsDialog(self.rt.settings, on_applied=self._apply_settings, parent=self, secrets=self._secrets,
                              on_alerts=self._open_alerts, programs=self.rt.ctl.programs)

    def _apply_settings(self):
        self.rt.apply_settings()
        self._path_page.redraw()

    def _open_alerts(self, parent=None):
        AlertsDialog(self._alert_mgr, self._path_page.alert_targets(), self._save_rules, parent or self).exec()

    def _save_rules(self):
        s = self.rt.settings
        s.value.alert_rules, s.value.alert_rules_saved = self._alert_mgr.dump(), True
        s.save()

    @Slot(object)
    def _on_alert(self, event):
        if self.rt.is_sim:
            return
        self._alert_target = event.target
        self._tray.showMessage("NetPulse Alert", event.message + "\n\nClick to see its path",
                               QSystemTrayIcon.MessageIcon.Warning, 6000)

    @Slot()
    def _on_notification_clicked(self):
        """Open the window on what the balloon was about."""
        self._show_window()
        self._tabs.setCurrentWidget(self._path_page)
        if self._alert_target.startswith("row|"):
            self._path_page.select(self._alert_target)

    # ------------------------------------------------------------------ hosts typed in older versions
    def _import_old_history(self):
        """Versions up to 1.4 kept recent hosts in %APPDATA%\\NetPulse\\history.json: offer them in the Add box."""
        s = self.rt.settings
        if s.value.recent:
            return
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        try:
            with open(os.path.join(base, "NetPulse", "history.json"), encoding="utf-8") as f:
                data = json.load(f)
            hosts = [h for k in ("ping", "tracert", "dossier") for h in data.get(k, []) if isinstance(h, str)]
        except (OSError, ValueError, AttributeError, TypeError):
            return
        found = [h for h in dict.fromkeys(hosts) if clean_host(h)][:15]
        if found:
            s.value.recent = found
            s.save()

    # ------------------------------------------------------------------ window and tray
    def _show_window(self):
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def _exit_app(self):
        self._quitting = True
        self._udp.stop()
        self._tray_mgr.hide()
        QApplication.quit()

    def closeEvent(self, event):
        if self._quitting or not QSystemTrayIcon.isSystemTrayAvailable():
            event.accept()
            return
        event.ignore()
        self.hide()
        if not self._hint_shown:
            self._hint_shown = True
            self._tray_mgr.notify("NetPulse", "Still running in the tray. Right-click the tray icon to exit.")

    def _show_about(self):
        ver = QApplication.applicationVersion()
        QMessageBox.about(
            self, "About NetPulse",
            f"<h3>NetPulse v{ver}</h3>"
            "<p>Shows every path from this PC on one screen: the hops they share, where each one branches off, and in "
            "plain English whose side a problem is on. With an outage log, lookups, alerts and a simple view.</p>"
            f"<p style='color:{theme.DIM}; font-size:9pt;'>(c) 2026 kilrkrow<br>"
            "Free software under the GNU General Public License v3.</p>")

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            if self.isVisible():
                self.hide()
            else:
                self._show_window()
