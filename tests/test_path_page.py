"""The Path page as the user meets it: three views, menus, dialogs, adding things, what gets saved."""

import csv
import os
import sys

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QPushButton  # noqa: E402

from core.rc.actions import find_object, hop_key, pc_key, row_key, segment_key, trunk_key, verbs_for  # noqa: E402
from core.rc.multipath import MAX_TRACED  # noqa: E402
from core.rc.settings import SettingsStore  # noqa: E402
from core.rc.sim import SIM_GAME  # noqa: E402
from tests.uikit import click, running, spin, tile  # noqa: E402

GAME = f"row:{SIM_GAME}"
CALL = "row:192.0.2.24"


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication(sys.argv[:1])
    from ui.rc import theme
    a.setStyleSheet(theme.build_qss(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                 "assets", "ui")))
    yield a
    a.setStyleSheet("")


@pytest.mark.parametrize("scenario", ["game-loss", "starlink-drop", "many-paths", "app-closes", "healthy", "gateway-outage", "measuring"])
@pytest.mark.parametrize("size", [(1440, 926), (960, 690)])
def test_all_views_draw(app, tmp_path, monkeypatch, scenario, size):
    with running(tmp_path, monkeypatch, scenario, size) as (rt, win, page):
        for view in ("technical", "compact", "simple"):
            page.set_view(view)
            spin(60)
            assert not win.grab().isNull()
            assert page.verdict.headline.text() and page.verdict.headline.text() in win._sb_label.text()
            for w in win.findChildren(QLabel) + win.findChildren(QPushButton):
                assert w.text().isascii(), w.text()
        assert rt.settings.value.view == "simple"


def test_the_selection_follows_the_trouble_until_something_is_picked(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch, "game-loss") as (rt, win, page):
        assert page.path.selected_key() == row_key(GAME)
        click(page, row_key(CALL), kind="head")
        page.redraw()
        assert page.path.selected_key() == row_key(CALL)
        assert "WORK CALL" in page.detail.title.text()


def test_after_the_break_everything_is_grey(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch, "starlink-drop") as (rt, win, page):
        cut = [t for t in page.path.tiles if t.cut]
        red = [t for t in page.path.tiles if t.fault]
        assert cut and len(red) == 1 and not red[0].cut
        assert all(t.cut for t in page.path.tiles if t.kind in ("small", "head"))
        page.select(row_key(GAME))
        assert page.detail.cells["LAST"]._text == "CUT OFF"


def test_double_click_pauses_a_hop_and_it_is_remembered(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch, "many-paths") as (rt, win, page):
        k = next(t.key for t in page.path.tiles if t.model is not None and t.model.hop.ttl == 1)
        click(page, k, double=True)
        assert rt.settings.value.paused_hops == ["ip:192.168.1.1"]
        assert tile(page, k).model.badge == "PAUSED"
        click(page, k, double=True)
        assert rt.settings.value.paused_hops == []
        target = next(t.key for t in page.path.tiles if t.model is not None and t.model.hop.is_target)
        click(page, target, double=True)
        assert rt.settings.value.paused_hops == [], "a target cannot be paused by a slip of the mouse"


def test_every_menu_line_has_something_behind_it(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch, "game-loss") as (rt, win, page):
        keys = [pc_key(), trunk_key(), row_key("main"), row_key(GAME), hop_key(GAME, 7), segment_key(GAME, 2, 4)]
        for k in keys:
            obj = find_object(k, page._snap)
            m = page.build_menu(k)
            assert [a for a in m.actions() if a.text()]
            for v in verbs_for(obj):
                assert v.id == "label" or callable(getattr(page, "do_" + v.id, None)), v.id


def test_add_by_name_duplicates_and_nonsense(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch, "many-paths") as (rt, win, page):
        n = len(rt.ctl.paths.specs())
        page.add("https://files.example.net/x")                      # already there: selected, not doubled
        assert len(rt.ctl.paths.specs()) == n and "files.example.net" in page.path.selected_key()
        page.add("192.0.2.99")
        assert len(rt.ctl.paths.specs()) == n + 1 and page.path.selected_key() == "row|row:192.0.2.99"
        page.add("http://?/@")
        assert len(rt.ctl.paths.specs()) == n + 1 and page.verdict.hint.text()
        assert rt.settings.value.recent[0] == "192.0.2.99"
        page.run("remove_row", "row|row:192.0.2.99")
        assert len(rt.ctl.paths.specs()) == n


def test_showing_hops_stops_at_the_limit_and_says_so(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch, "many-paths") as (rt, win, page):
        for i in range(MAX_TRACED + 1):
            page.add(f"203.0.113.{100 + i}")
        ids = [s.id for s in rt.ctl.paths.specs() if not s.traced]
        for rid in ids[:MAX_TRACED]:
            page.run("toggle_hops", row_key(rid))
        assert rt.ctl.paths.traced_count() == MAX_TRACED
        assert "at most" in page.verdict.hint.text()


def test_program_window_adds_rows_and_udp_is_opt_in(app, tmp_path, monkeypatch):
    from ui.rc.dialogs import AddProgramDialog
    with running(tmp_path, monkeypatch, "many-paths") as (rt, win, page):
        d = AddProgramDialog(rt.ctl, rt.settings, win._udp, "EmberReach.exe", page)
        assert d.with_udp.isChecked() is False and d.ports.isChecked() is False
        before = {s.ip for s in d.chosen()}
        assert before == {"198.51.100.120", "192.0.2.140"}              # TCP only
        d.with_udp.setChecked(True)
        assert SIM_GAME in {s.ip for s in d.chosen()}
        d.ports.setChecked(True)
        d.accept()
        page.redraw()
        assert {"198.51.100.120", "192.0.2.140", "203.0.113.77"} <= {r.ip for r in page._snap.rows}
        assert rt.settings.value.show_ports and page.path.show_ports
        d.deleteLater()


def test_copy_as_traceroute_and_lookup_windows(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch, "game-loss") as (rt, win, page):
        page.run("copy_trace", row_key(GAME))
        assert QApplication.clipboard().text().startswith("Tracing route to fra-07.match.example.net")
        page.run("copy_trace", row_key(CALL))                         # ping only: has to trace first
        for _ in range(40):
            spin(50)
            if "Trace complete." in page._windows[-1].text.toPlainText():
                break
        assert "Trace complete." in page._windows[-1].text.toPlainText()
        page.look_up("files.example.net")
        page.run("connections", row_key(GAME))
        page.run("local", pc_key())
        spin(100)
        assert len(page._windows) == 5
        for d in page._windows:
            assert all(x.text().isascii() for x in d.findChildren(QLabel))


def test_csv_holds_the_pings_of_one_row_or_all(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch, "game-loss") as (rt, win, page):
        p = str(tmp_path / "x.csv")
        one = win.write_csv(p, [GAME])
        rows = list(csv.reader(open(p, encoding="utf-8")))
        assert one == len(rows) - 1 > 100 and {r[0] for r in rows[1:]} == {"Ember Reach"}
        assert any(r[4] == "" and r[7] for r in rows[1:]), "lost probes are in the file with their reason"
        assert win.write_csv(p, []) > one


def test_alert_rules_persist_and_a_path_rule_only_watches_its_path(app, tmp_path, monkeypatch):
    from core.alerts import AlertManager, AlertRule, AlertStats
    with running(tmp_path, monkeypatch, "game-loss") as (rt, win, page):
        win._alert_mgr.add_rule(AlertRule("Mine", "loss_pct", ">", 10.0, target=row_key(CALL), target_name="Work call"))
        win._save_rules()
        saved = SettingsStore(rt.settings.path).value.alert_rules
        m = AlertManager()
        m.load(saved + [{"name": "broken", "metric": "nope", "operator": ">", "threshold": 1}, {}])
        assert [r.name for r in m.rules][-1] == "Mine"
        m.rules = m.rules[-1:]
        bad = AlertStats(loss_pct=50.0)
        assert m.check(bad, "x", row_key(GAME)) == []
        assert len(m.check(bad, "Work call", row_key(CALL))) == 1
        assert m.check(bad, "Work call", row_key(CALL)) == []             # cooling down
        assert m.active_targets() == {row_key(CALL)}


def test_declined_permission_leaves_tcp_working(app):
    from ui.rc.udp_helper import FAILED, UdpHelper
    h = UdpHelper(launch=lambda pipe: "Permission was not given, so only TCP servers are shown.")
    said = []
    h.changed.connect(lambda s, t: said.append((s, t)))
    h.start()
    assert h.state == FAILED and "TCP" in said[-1][1] and h.conns() == []


def test_the_helper_pipe_carries_servers(app):
    """Everything but Windows itself: a client on the pipe stands in for the elevated helper."""
    from PySide6.QtNetwork import QLocalSocket
    from ui.rc.udp_helper import FAILED, ON, UdpHelper
    sock = QLocalSocket()

    def launch(pipe):
        sock.connectToServer(pipe)
        return ""
    h = UdpHelper(launch=launch)
    h.start()
    spin(50)
    sock.write(b'{"ready": true}\n{}\n{"pid": 7, "ip": "203.0.113.50", "port": 27015, "lpo')
    sock.flush()
    spin(50)
    assert h.state == ON and h.conns() == []
    sock.write(b'rt": 50200}\n')
    sock.flush()
    spin(50)
    assert [(c.ip, c.port) for c in h.conns()] == [("203.0.113.50", 27015)]
    assert h.live and h.note() == "On. It sees UDP traffic of 1 program right now."
    sock.abort()
    spin(50)
    assert h.state == FAILED and not h.live and "stopped" in h.note()


def test_a_helper_that_dies_later_is_reported(app, tmp_path, monkeypatch):
    from ui.rc.dialogs import AddProgramDialog
    with running(tmp_path, monkeypatch, "many-paths") as (rt, win, page):
        src = rt.ctl.programs.source
        src.udp = win._udp
        win._udp._fail("The helper stopped, so only TCP servers are shown.")
        assert src.udp is None and "only TCP" in page.verdict.hint.text()
        d = AddProgramDialog(rt.ctl, rt.settings, win._udp, "SoloQuest.exe", page)
        assert not d.with_udp.isChecked()
        d.deleteLater()


def test_settings_offer_the_path_options(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch, "many-paths") as (rt, win, page):
        d = win._settings_dialog()
        texts = [c.text() for c in d.findChildren(QCheckBox)]
        assert any("DNS servers" in t for t in texts) and any("hands traffic over" in t for t in texts)
        d.reject()


def test_finding_a_program_by_typing(app, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from ui.rc.dialogs import AddProgramDialog
    with running(tmp_path, monkeypatch, "many-paths") as (rt, win, page):
        d = AddProgramDialog(rt.ctl, rt.settings, win._udp, "", page)
        d.show()
        spin(50)
        assert d.browse.isVisible() and not d.chosen_box.isVisible()
        assert d.picker.viewport().height() > 400, "the list gets the whole window"
        assert d.picker.rowCount() == 5 and not d.ok.isEnabled()
        d.edit.setText("solo quest")                                       # no .exe, a space the file name lacks
        assert [x[0] for x in d._listed] == ["SoloQuest.exe", "solo quest"]
        QTest.keyClick(d.edit, Qt.Key.Key_Return)
        assert d.isVisible() and d.edit.text() == "SoloQuest.exe" and d.chosen_box.isVisible()
        assert "not connected" in d.head.text() and "no UDP ports" in d.sub.text() and "Game Launcher" in d.sub.text()
        assert d.ok.isEnabled() and d.ok.text() == "Watch this program"
        d.sub.linkActivated.emit("GameLauncher.exe")
        assert len(d.chosen()) == 1
        d._pick()
        assert d.browse.isVisible() and d.picker.rowCount() == 5
        d._pick()
        assert d.chosen_box.isVisible()
        d.edit.setText("Ember")
        QTest.keyClick(d.edit, Qt.Key.Key_Down)                            # the last line: this name, once it starts
        QTest.keyClick(d.edit, Qt.Key.Key_Return)
        assert d.edit.text() == "Ember" and "is not running" in d.head.text() and d.ok.isEnabled()
        d.reject()
        d.deleteLater()


def test_a_program_without_servers_is_watched_and_the_page_says_so(app, tmp_path, monkeypatch):
    from ui.rc import page as page_mod
    with running(tmp_path, monkeypatch, "many-paths") as (rt, win, page):
        monkeypatch.setattr(page_mod.AddProgramDialog, "exec", lambda d: (d.accept(), d.result())[1])
        page.add_program("SoloQuest.exe")
        assert "Watching Solo Quest" in page.verdict.hint.text()
        assert "SoloQuest.exe" in rt.ctl.programs.programs()


def test_closed_connections_fold_and_open_in_both_views(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch, "app-closes") as (rt, win, page):
        def heads():
            return [t.text for t in page.path.tiles if t.kind == "head"]
        fold = tile(page, "fold|chatapp")
        before = len(heads())
        assert fold.text == "3 closed" and len(set(heads())) == before
        assert any("isn't running" in t for _r, t, _c in page.path._texts)
        closed = next(t for t in page.path.tiles if t.kind == "head" and t.row.closed)
        assert not any(t.kind == "button" and t.row.id == closed.row.id for t in page.path.tiles)
        click(page, "fold|chatapp")
        assert len(heads()) == before + 3
        page.set_view("compact")
        assert sum(1 for ln in page.compact.lines if ln[6] == "CLOSED") == 5
        page.compact.fold_toggled.emit("fold|chatapp")
        assert sum(1 for ln in page.compact.lines if ln[6] == "CLOSED") == 2
        page.run("keep_row", closed.key)
        assert rt.ctl.paths.spec(closed.row.id).keep and page.build_menu(closed.key).actions()
        page.select(closed.key)
        assert page.detail.cells["LAST"].grab() and "closed its connection" in page.detail.note.text()
        page.set_view("simple")
        page.simple.grab()


def test_hide_stale_traffic_and_remove_it_automatically(app, tmp_path, monkeypatch):
    from ui.rc.settings_dialog import SettingsDialog
    with running(tmp_path, monkeypatch, "app-closes", keep=True) as (rt, win, page):
        box, ctl = page.verdict.stale, rt.ctl
        assert box.isVisible() and box.text() == "Hide stale traffic (6)"
        page.select(next(t.key for t in page.path.tiles if t.kind == "head" and t.row.closed))
        box.click()
        assert not any(t.kind == "fold" or (t.row and t.row.closed) for t in page.path.tiles)
        assert not page._snap.row(page.path.selected_key().split("|")[1]).closed
        page.set_view("compact")
        assert not any(ln[6] in ("CLOSED", "NOT RUNNING") for ln in page.compact.lines)
        page.set_view("simple")
        assert not box.isVisible() and not any(p.row and p.row.closed for p in page.simple.canvas.places)
        page.set_view("technical")
        d = SettingsDialog(rt.settings, programs=ctl.programs)
        assert not d.stale_remove.isChecked() and not d.stale_remove_min.isEnabled()
        d.stale_remove.click()
        d.stale_remove_min.setValue(1)
        d.stale_tcp_s.setValue(20)
        d._save()
        ctl.programs.run_once()
        page.redraw()
        assert box.text() == "Hide stale traffic" and box.isVisible()
        assert not any(s.closed_ts for s in ctl.paths.specs())
    again = SettingsStore(rt.settings.path).value
    assert again.hide_stale and again.stale_remove and (again.stale_remove_min, again.stale_tcp_s) == (1, 20)
