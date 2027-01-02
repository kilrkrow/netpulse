"""Developer helper: render the real main window in simulation mode and save widget grabs as PNG files.

    python tools/shots.py OUTDIR [scenario[:view[:small]] ...]        view: technical (default), compact, simple, outages

Also prints every text that did not fit, which depends on the fonts of the machine.

Uses Qt's own widget grab, so it needs no screen capture permission. Not used by the shipped app.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtGui import QFontInfo            # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton     # noqa: E402

import main as app_main                         # noqa: E402
from ui.main_window import MainWindow           # noqa: E402
from ui.rc import city_view, compact_view, path_view, theme, widgets         # noqa: E402
from ui.rc.runtime import RcRuntime, resource_path             # noqa: E402

DEFAULT = ["game-loss", "game-loss:compact", "game-loss:compact:small", "starlink-drop:compact:small",
           "game-loss:simple", "starlink-drop", "starlink-drop:technical:small", "app-closes", "app-closes:compact:small",
           "app-closes:simple", "history:outages"]


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def watch_for_cut_text():
    """Collects the texts that the drawn views had to shorten."""
    cut = set()

    def elide(text, fm, width):
        out = widgets_elide(text, fm, width)
        if out != text:
            cut.add(f"{text!r} shown as {out!r}")
        return out
    widgets_elide = widgets.ascii_elide
    for m in (city_view, compact_view, path_view):
        m.ascii_elide = elide
    return cut


def too_narrow(win):
    return {f"{w.text()!r} needs {w.sizeHint().width()} px, has {w.width()}"
            for w in win.findChildren(QLabel) + win.findChildren(QPushButton)
            if w.isVisible() and w.text() and w.sizeHint().width() > w.width() + 1
            and not (isinstance(w, QLabel) and w.wordWrap())}


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("NetPulse")
    app.setApplicationVersion(app_main.APP_VERSION)
    app.setStyleSheet(theme.build_qss(resource_path(os.path.join("assets", "ui"))))
    print(f"fonts: {QFontInfo(theme.ui_font(10)).family()}, {QFontInfo(theme.mono(10)).family()}")
    cut = watch_for_cut_text()
    for name in sys.argv[2:] or DEFAULT:
        scenario, view, small = (name.split(":") + ["", ""])[:3]
        rt = RcRuntime(app_main.APP_VERSION, scenario)
        win = MainWindow(rt)
        win.resize(*((960, 690) if small else (1440, 926)))
        win.show()
        rt.start()
        wait(2500)
        if view == "outages":
            win._tabs.setCurrentIndex(1)
        else:
            win._path_page.set_view(view or "technical")
        wait(700)
        win.grab().save(os.path.join(out, name.replace(":", "-") + ".png"))
        for t in sorted(cut | too_narrow(win)):
            print(f"{name} at {win.width()}x{win.height()}: {t}")
        cut.clear()
        rt.stop()
        win._tray_mgr.hide()
        win.deleteLater()
    print("done")


if __name__ == "__main__":
    main()
