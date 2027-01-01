"""The phosphor trace joins samples across a gap that scales with the probe interval."""

import sys

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.rc.actions import row_key  # noqa: E402
from tests.uikit import running  # noqa: E402
from ui.rc.widgets import trace_break_gap  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(sys.argv[:1])


def test_break_gap_scales_with_interval():
    assert trace_break_gap(1.0) == 4.5          # the old fixed cutoff, at the default interval
    assert trace_break_gap(5.0) == 22.5         # a 5 s probe still draws a line
    assert trace_break_gap(0.5) == 2.25
    assert trace_break_gap(0) == 4.5            # a bad interval falls back to 1 s
    assert trace_break_gap(-3) == 4.5
    assert trace_break_gap(float("nan")) == 4.5


def test_path_traces_follow_the_live_interval(app, tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (rt, _win, page):
        page.select(row_key("main"))
        for interval in (5.0, 1.0):
            rt.ctl.engine.cfg.interval_s = interval
            page.redraw()
            assert page.path._interval == interval                     # the small traces in the tiles
            assert page.detail.graph.interval_s == interval
            assert trace_break_gap(interval) > interval                # consecutive samples join
