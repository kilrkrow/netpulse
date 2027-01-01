"""Shared by the UI tests: the real main window on a simulated network."""

import contextlib

from PySide6.QtCore import QEventLoop, QTimer


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


@contextlib.contextmanager
def running(tmp_path, monkeypatch, scenario="healthy", size=(1440, 926), keep=False):
    monkeypatch.setenv("NETPULSE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    if keep:
        monkeypatch.setenv("NETPULSE_SIM_KEEP", "1")        # keep settings-sim.json, so a second window is a "restart"
    from ui.main_window import MainWindow
    from ui.rc.runtime import RcRuntime
    rt = RcRuntime("test", scenario)
    win = MainWindow(rt)
    win.resize(*size)
    win.show()
    rt.start()
    spin(300)
    page = win._path_page
    page.redraw()
    try:
        yield rt, win, page
    finally:
        rt.stop()
        for w in list(page._windows):
            w.close()
        win._quitting = True
        win._tray_mgr.hide()
        win.close()


def tile(page, key, kind=None):
    """The tile on the canvas behind a key."""
    return next(t for t in page.path.tiles if t.key == key and (kind is None or t.kind == kind))


def click(page, key, double=False, kind=None):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    page.path.grab()
    p = tile(page, key, kind).rect.center().toPoint()
    canvas = page.path.canvas
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=p)
    if double:
        QTest.mouseDClick(canvas, Qt.MouseButton.LeftButton, pos=p)
