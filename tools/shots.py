"""Developer helper: render the real main window in simulation mode and save widget grabs as PNG files.

    python tools/shots.py OUTDIR [scenario[:view] ...]        view: technical (default), compact, simple, outages

Uses Qt's own widget grab, so it needs no screen capture permission. Not used by the shipped app.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication     # noqa: E402

import main as app_main                         # noqa: E402
from ui.main_window import MainWindow           # noqa: E402
from ui.rc import theme                         # noqa: E402
from ui.rc.runtime import RcRuntime, resource_path             # noqa: E402

DEFAULT = ["game-loss", "game-loss:compact", "game-loss:simple", "starlink-drop", "history:outages"]


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("NetPulse")
    app.setApplicationVersion(app_main.APP_VERSION)
    app.setStyleSheet(theme.build_qss(resource_path(os.path.join("assets", "ui"))))
    for name in sys.argv[2:] or DEFAULT:
        scenario, _, view = name.partition(":")
        rt = RcRuntime(app_main.APP_VERSION, scenario)
        win = MainWindow(rt)
        win.resize(1440, 926)
        win.show()
        rt.start()
        wait(2500)
        if view == "outages":
            win._tabs.setCurrentIndex(1)
        else:
            win._path_page.set_view(view or "technical")
        wait(700)
        win.grab().save(os.path.join(out, name.replace(":", "-") + ".png"))
        rt.stop()
        win._tray_mgr.hide()
        win.deleteLater()
    print("done")


if __name__ == "__main__":
    main()
