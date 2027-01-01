"""Interval / Timeout / Graph live behind a Settings button: never above the tabs, persisted, applied."""

import json
import os
import sys

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtGui import QGuiApplication, QImage  # noqa: E402
from PySide6.QtWidgets import (QAbstractButton, QApplication, QHeaderView, QLineEdit, QPushButton,  # noqa: E402
                               QSpinBox, QTableWidget)

from core.rc.settings import RcSettings, SettingsStore  # noqa: E402
from tests.uikit import running, spin  # noqa: E402


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication(sys.argv[:1])
    a.setApplicationName("NetPulse")
    a.setApplicationVersion("test")
    from ui.rc import theme
    a.setStyleSheet(theme.build_qss(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "ui")))
    yield a
    a.setStyleSheet("")


def sim(tmp_path, monkeypatch, **kw):
    return running(tmp_path, monkeypatch, "many-paths", keep=True, **kw)


def test_defaults_are_unchanged():
    s = RcSettings()
    assert (s.ping_interval_ms, s.ping_timeout_ms, s.graph_points) == (1000, 2000, 300)


def test_ping_settings_round_trip_and_bad_values_fall_back(tmp_path):
    p = str(tmp_path / "s.json")
    s = SettingsStore(p)
    s.value.ping_interval_ms, s.value.ping_timeout_ms, s.value.graph_points = 250, 3500, 900
    s.save()
    s2 = SettingsStore(p)
    assert (s2.value.ping_interval_ms, s2.value.ping_timeout_ms, s2.value.graph_points) == (250, 3500, 900)
    open(p, "w").write(json.dumps({"ping_interval_ms": 5, "ping_timeout_ms": "x", "graph_points": 10 ** 9}))
    s3 = SettingsStore(p)
    assert (s3.value.ping_interval_ms, s3.value.ping_timeout_ms, s3.value.graph_points) == (1000, 2000, 300)
    open(p, "w").write(json.dumps({"ping_interval_ms": True}))
    assert SettingsStore(p).value.ping_interval_ms == 1000


def rect_of(win, w) -> QRect:
    return QRect(w.mapTo(win, w.rect().topLeft()), w.size())


def test_two_tabs_no_spinners_and_settings_on_both(app, tmp_path, monkeypatch):
    with sim(tmp_path, monkeypatch) as (rt, win, page):
        bar = win._tabs.tabBar()
        assert [bar.tabText(i) for i in range(bar.count())] == ["Path", "Outages"]
        assert win._tabs.cornerWidget() is None, "nothing may sit in the tab row"
        seen = set()
        for i in range(win._tabs.count()):
            win._tabs.setCurrentIndex(i)
            spin(60)
            assert not [w for w in win.findChildren(QSpinBox) if w.isVisible() and w.window() is win]
            assert [b for b in win.findChildren(QPushButton) if b.isVisible() and b.text() == "Settings"], i
            seen.add((tuple(rect_of(win, bar).getRect()), tuple(rect_of(win, win._tabs.currentWidget()).getRect())))
        assert len(seen) == 1, f"tab row or content moved between tabs: {seen}"


@pytest.mark.parametrize("size", [(1440, 926), (960, 690)])
def test_no_control_overlaps_another(app, tmp_path, monkeypatch, size):
    with sim(tmp_path, monkeypatch, size=size) as (rt, win, page):
        for view in ("technical", "compact", "simple", "outages"):
            if view == "outages":
                win._tabs.setCurrentIndex(1)
            else:
                page.set_view(view)
            spin(80)
            ws = [w for w in win.findChildren(QAbstractButton) + win.findChildren(QLineEdit)
                  if w.isVisible() and w.window() is win and w.width() > 0 and not isinstance(w.parentWidget(), (
                      QLineEdit, QTableWidget, QHeaderView)) and w.metaObject().className() != "QTableCornerButton"]
            assert len(ws) >= 3
            for i, a in enumerate(ws):
                for b in ws[i + 1:]:
                    assert not rect_of(win, a).intersects(rect_of(win, b)), (view, a.text(), b.text())


def test_settings_apply_and_persist_across_restart(app, tmp_path, monkeypatch):
    with sim(tmp_path, monkeypatch) as (rt, win, page):
        dlg = win._settings_dialog()
        assert (dlg.ping_interval.value(), dlg.ping_timeout.value(), dlg.graph_points.value()) == (1000, 2000, 300)
        dlg.ping_interval.setValue(400)
        dlg.ping_timeout.setValue(1500)
        dlg.graph_points.setValue(120)
        dlg._save()
        paths = rt.ctl.paths
        assert (paths.interval_fn(), paths.timeout_fn()) == (0.4, 1500)                    # applied at once
        traced = [r.engine for r in paths._rows.values() if r.engine]
        assert traced and all((e.cfg.interval_s, e.cfg.timeout_ms) == (0.4, 1500) for e in traced)
        page.select("row|row:192.0.2.24")
        assert page.detail.graph.window_s == 120 * 0.4
        saved = json.load(open(rt.settings.path))
        assert (saved["ping_interval_ms"], saved["ping_timeout_ms"], saved["graph_points"]) == (400, 1500, 120)
    with sim(tmp_path, monkeypatch) as (rt2, win2, _page):          # a full restart: new runtime, new window, same profile
        assert (rt2.ctl.paths.interval_fn(), rt2.ctl.paths.timeout_fn()) == (0.4, 1500)
        d2 = win2._settings_dialog()
        assert (d2.ping_interval.value(), d2.ping_timeout.value(), d2.graph_points.value()) == (400, 1500, 120)
        d2.reject()


def test_cancel_changes_nothing(app, tmp_path, monkeypatch):
    with sim(tmp_path, monkeypatch) as (rt, win, _page):
        dlg = win._settings_dialog()
        dlg.ping_interval.setValue(777)
        dlg.reject()
        assert rt.ctl.paths.interval_fn() == 1.0 and rt.settings.value.ping_interval_ms == 1000


def test_tray_settings_and_buttons_open_the_same_dialog(app, tmp_path, monkeypatch):
    with sim(tmp_path, monkeypatch) as (rt, win, page):
        opened = []

        class Stub:
            def exec(self):
                opened.append(1)

        monkeypatch.setattr(win, "_settings_dialog", lambda: Stub())
        page.verdict.settings_btn.click()
        tray = [a for a in win._tray_mgr.menu.actions() if a.text() == "Settings..."]
        assert len(tray) == 1
        tray[0].trigger()
        assert opened == [1, 1]


def test_screenshot_action_writes_a_valid_png_and_copies_to_clipboard(app, tmp_path, monkeypatch):
    with sim(tmp_path, monkeypatch) as (rt, win, page):
        out = str(tmp_path / "shot.png")
        assert win._save_screenshot_to(out)
        raw = open(out, "rb").read()
        assert raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) > 2000
        img = QImage(out)
        assert not img.isNull() and img.width() >= win.width() and img.height() >= win.height()
        assert win._save_screenshot_to(str(tmp_path / "noext"))                 # ".png" is added
        assert os.path.exists(str(tmp_path / "noext.png"))
        assert win._copy_screenshot()
        clip = QGuiApplication.clipboard().image()
        assert not clip.isNull() and clip.width() >= win.width()
        import re
        assert re.fullmatch(r"netpulse_\d{8}_\d{6}\.png", win._screenshot_name())
        assert not win._save_screenshot_to("")                                  # nothing to write to
        menu = page.verdict.more
        menu.aboutToShow.emit()
        items = [x.text() for x in menu.actions() if x.text()]
        assert all(s.isascii() for s in items)
        QGuiApplication.clipboard().clear()
        next(x for x in menu.actions() if x.text().startswith("Copy screenshot")).trigger()                                             # the menu's copy action works
        assert not QGuiApplication.clipboard().image().isNull()


