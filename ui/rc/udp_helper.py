"""Starts the elevated UDP helper (core/rc/udptrace.py) and reads what it reports.

NetPulse never runs as administrator itself. When the user ticks "Include game and call traffic", Windows shows its own
permission prompt for a second, small NetPulse process, which can only write lines to the pipe opened here."""

from __future__ import annotations

import json
import os
import secrets
import sys

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalServer

from core.rc.udptrace import UdpTable

OFF, ASKING, ON, FAILED = "off", "asking", "on", "failed"


def launch_elevated(pipe: str) -> str:
    """Ask Windows to run the helper as administrator. Returns "" or why it did not start."""
    if sys.platform != "win32":
        return "Only available on Windows."
    import ctypes
    from ctypes import wintypes
    if getattr(sys, "frozen", False):
        exe, args = sys.executable, f"--udp-helper {pipe}"
    else:
        main = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "main.py")
        exe, args = sys.executable, f'"{main}" --udp-helper {pipe}'
    fn = ctypes.WinDLL("shell32").ShellExecuteW
    fn.restype = ctypes.c_ssize_t
    fn.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int]
    rc = fn(None, "runas", exe, args, None, 0)
    if rc > 32:
        return ""
    return "Permission was not given, so only TCP servers are shown." if rc == 5 else \
        f"Windows could not start the helper (error {rc})."


class UdpHelper(QObject):
    changed = Signal(str, str)                  # state, text for the user

    def __init__(self, parent=None, launch=launch_elevated):
        super().__init__(parent)
        self.table = UdpTable()
        self.state = OFF
        self.text = ""
        self._launch = launch
        self._server = None
        self._sock = None
        self._buf = b""
        self._wait = QTimer(self)
        self._wait.setSingleShot(True)
        self._wait.timeout.connect(lambda: self._fail("The helper did not answer, so only TCP servers are shown."))

    def _set(self, state: str, text: str = "") -> None:
        self.state, self.text = state, text
        self.changed.emit(state, text)

    def _fail(self, text: str) -> None:
        self.stop()
        self._set(FAILED, text)

    def start(self) -> None:
        if self.state in (ASKING, ON):
            return
        pipe = "NetPulse-udp-" + secrets.token_hex(16)
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._connected)
        if not self._server.listen(pipe):
            self._fail("The helper pipe could not be opened.")
            return
        self._set(ASKING, "Waiting for the Windows permission prompt...")
        why = self._launch(pipe)
        if why:
            self._fail(why)
        else:
            self._wait.start(45000)           # a first start can be held up by a virus scan

    def _connected(self) -> None:
        sock = self._server.nextPendingConnection()
        if self._sock is not None:              # one helper only
            sock.abort()
            return
        self._sock = sock
        sock.readyRead.connect(self._read)
        sock.disconnected.connect(self._gone)
        self._server.close()
        self._read()

    def _read(self) -> None:
        if self._sock is None:
            return
        self._buf += bytes(self._sock.readAll())
        *lines, self._buf = self._buf.split(b"\n")
        if len(self._buf) > 65536:
            self._buf = b""
        for raw in lines:
            line = raw.decode("ascii", "replace").strip()
            if not line or line == "{}":
                continue
            if self.state != ON:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and d.get("error"):
                    self._fail(f"Windows refused the network trace: {d['error']}.")
                    return
                self._wait.stop()
                self._set(ON, "Game and call traffic is included.")
            self.table.feed(line)

    def _gone(self) -> None:
        if self.state in (ASKING, ON):
            self._fail("The helper stopped, so only TCP servers are shown.")

    def stop(self) -> None:
        """Closing the pipe ends the helper."""
        self._wait.stop()
        sock, self._sock = self._sock, None
        if sock is not None:
            sock.abort()
            sock.deleteLater()
        if self._server is not None:
            self._server.close()
            self._server.deleteLater()
            self._server = None
        self._buf = b""
        if self.state != OFF:
            self._set(OFF)

    @property
    def live(self) -> bool:
        return self.state in (ASKING, ON)

    def note(self) -> str:
        """What the helper is doing right now, in words."""
        if self.state != ON:
            return self.text
        n = self.table.programs_heard()
        return (f"On. It sees UDP traffic of {n} program{'s' if n != 1 else ''} right now." if n else
                "On, but it has not seen UDP traffic of any program yet.")

    def conns(self):
        return self.table.conns()
