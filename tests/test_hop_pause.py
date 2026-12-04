"""Pausing one hop: double-click a hop cell to stop pinging it; the verdict then ignores it; saved across restarts."""

import json
import sys

import pytest

from core.rc.model import HopView, PathSnapshot, Sample, hop_pause_key
from core.rc.probe import ProbeConfig, ProbeEngine
from core.rc.settings import SettingsStore
from core.rc.sim import SCENARIOS, SIM_TARGET, SimClock, SimProber, sim_route
from core.rc.verdict import STATE_SILENT, VerdictConfig, VerdictEngine, assess_hop


def make_engine(scenario, paused):
    now = 1_800_000_000.0
    clock = SimClock(now)
    eng = ProbeEngine(SimProber(scenario, clock, now), ProbeConfig(target=SIM_TARGET, dish_lan_ip=""),
                      clock=clock.time, route_fn=sim_route, paused_fn=lambda: paused)
    return eng, clock


def run(eng, clock, seconds):
    for _ in range(seconds):
        eng.run_once()
        clock.advance(1.0)


def test_engine_stops_pinging_a_paused_hop_and_resumes():
    paused = set()
    eng, clock = make_engine(SCENARIOS["healthy"], paused)
    run(eng, clock, 12)
    hop2 = eng.snapshot().hop_by_ttl(2)
    sent = hop2.total_sent
    paused.add(hop2.pause_key)
    run(eng, clock, 10)
    snap = eng.snapshot()
    assert snap.hop_by_ttl(2).paused and snap.hop_by_ttl(2).total_sent == sent      # not one probe more
    assert snap.hop_by_ttl(3).total_sent > sent and not snap.hop_by_ttl(3).paused   # the rest carry on
    paused.clear()
    run(eng, clock, 3)
    assert eng.snapshot().hop_by_ttl(2).total_sent == sent + 3


def test_the_target_can_never_be_paused():
    paused = {f"ip:{SIM_TARGET}", "ttl:99"}
    eng, clock = make_engine(SCENARIOS["healthy"], paused)
    run(eng, clock, 12)
    tgt = eng.snapshot().hops[-1]
    assert tgt.is_target and not tgt.paused and tgt.total_sent >= 10


def test_a_paused_dead_hop_no_longer_drives_the_verdict():
    fails = [Sample(float(i), False) for i in range(40)]
    h = HopView(ttl=3, ip="203.0.113.3", segment="internet", samples=fails, ever_ok=True, total_sent=40, paused=True)
    assert assess_hop(h, VerdictConfig()).state == STATE_SILENT
    snap = PathSnapshot(ts=40.0, target="1.1.1.1", hops=[HopView(ttl=0, ip="10.0.0.2", segment="pc"), h])
    v = VerdictEngine().evaluate(snap)
    assert any("paused by you" in e.text for e in v.evidence)


def test_pause_is_saved_and_toggles(tmp_path):
    p = str(tmp_path / "s.json")
    s = SettingsStore(p)
    key = hop_pause_key(4, "206.224.69.168")
    assert key == "ip:206.224.69.168" and hop_pause_key(4, None) == "ttl:4"
    assert s.toggle_paused(key) is True
    assert SettingsStore(p).value.paused_hops == [key]
    assert s.toggle_paused(key) is False
    assert SettingsStore(p).value.paused_hops == []
    json.dump({"paused_hops": ["ip:1.2.3.4", "junk", 7]}, open(p, "w"))
    assert SettingsStore(p).value.paused_hops == ["ip:1.2.3.4"]


def test_double_click_pauses_and_the_selected_cell_hints_it(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication(sys.argv[:1])
    from tests.test_phosphor_gap import _Ctl
    from ui.rc.page import PathPage
    from core.rc.model import SEG_INTERNET, SEG_PC
    store = SettingsStore(str(tmp_path / "s.json"))
    page = PathPage(_Ctl(1.0), store)
    samples = [Sample(float(i), True, 10.0) for i in range(20)]
    snap = PathSnapshot(ts=20.0, target="1.1.1.1", hops=[
        HopView(ttl=0, ip="10.0.0.2", segment=SEG_PC),
        HopView(ttl=1, ip="10.0.0.1", segment="gateway", samples=samples, ever_ok=True, total_sent=20),
        HopView(ttl=2, ip="1.1.1.1", segment=SEG_INTERNET, is_target=True, samples=samples, ever_ok=True,
                total_sent=20)])
    page.ctl.verdict = VerdictEngine().evaluate(snap)
    page.update_data(snap, page.ctl.verdict)
    cell = page.path._cells[1]
    assert cell.selected and cell.model.pausable and cell.model.badge != "PAUSED"
    QTest.mouseDClick(cell, Qt.MouseButton.LeftButton)
    assert store.value.paused_hops == ["ip:10.0.0.1"]
    assert page.path._cells[1].model.badge == "PAUSED"
    assert "Double-click it to resume" in page.detail.note.text()
    QTest.mouseDClick(page.path._cells[2], Qt.MouseButton.LeftButton)     # the target ignores it
    assert store.value.paused_hops == ["ip:10.0.0.1"]
    QTest.mouseDClick(page.path._cells[1], Qt.MouseButton.LeftButton)
    assert store.value.paused_hops == [] and page.path._cells[1].model.badge != "PAUSED"
