"""Parts that only exist on Windows, run against the real system (the Windows job of .github/workflows/tests.yml)."""

import ctypes
import os
import socket
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def is_admin():
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def test_ipv4_and_ipv6_echo_to_this_pc():
    from core.rc.icmp import IcmpProber
    p = IcmpProber()
    for ip in ("127.0.0.1", "::1"):
        r = p.echo(ip, 128, 1000)
        assert r.ok and r.reached, (ip, r)


def test_dns_servers_can_be_read():
    from core.rc.names import system_dns_servers
    assert isinstance(system_dns_servers(), list)


@pytest.mark.skipif(sys.platform == "win32" and not is_admin(), reason="needs administrator rights")
def test_udp_helper_reports_a_real_datagram(tmp_path):
    """The whole chain except the permission prompt: main.py --udp-helper, the kernel trace, the pipe, the table."""
    import subprocess
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    from ui.rc.udp_helper import OFF, ON, UdpHelper
    QCoreApplication.instance() or QApplication(sys.argv[:1])
    main = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
    procs = []

    def launch(pipe):
        exe = os.environ.get("NETPULSE_TEST_EXE")           # the built program, when there is one
        procs.append(subprocess.Popen(([exe] if exe else [sys.executable, main]) + ["--udp-helper", pipe]))
        return ""

    h = UdpHelper(launch=launch)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer = ("203.0.113.50", 27015)
    try:
        h.start()
        end = time.time() + 40
        mine = []
        while time.time() < end and not mine:
            sock.sendto(b"netpulse", peer)
            loop = QEventLoop()
            QTimer.singleShot(200, loop.quit)
            loop.exec()
            mine = [c for c in h.conns() if c.ip == peer[0] and c.port == peer[1]]
        assert h.state == ON, (h.state, h.text, procs and procs[0].poll())
        assert mine, [str(c) for c in h.conns()][:20]
        assert h.table.programs_heard() >= 1
        assert mine[0].local_port == sock.getsockname()[1]
        assert mine[0].pid == os.getpid(), "the event must name the sending program"
        h.stop()
        assert h.state == OFF
        assert procs[0].wait(timeout=20) == 0, "the helper must end when NetPulse closes the pipe"
    finally:
        h.stop()
        sock.close()
        for p in procs:
            if p.poll() is None:
                p.kill()


def test_the_window_on_the_real_network(tmp_path, monkeypatch):
    """No simulation: real pings, the real connection table, all views. What answers depends on the machine."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from tests.uikit import running, spin
    _app = QApplication.instance() or QApplication(sys.argv[:1])
    srv = socket.create_server(("127.0.0.1", 0))
    with running(tmp_path, monkeypatch, None) as (rt, win, page):
        assert rt.error == ""
        page.add("localhost")
        page.add("::1")
        rt.ctl.programs.watch("python.exe", rt.ctl.programs.source.servers("python.exe"))
        for view in ("technical", "compact", "simple"):
            page.set_view(view)
            spin(2500)
            assert not win.grab().isNull()
        rows = {r.host: r for r in page._snap.rows}
        assert rows["::1"].target.ever_ok and rows["localhost"].target.ever_ok
        assert rt.ctl.report_text().isascii()
    srv.close()


def test_open_udp_ports_are_seen_without_administrator_rights():
    from core.rc.conns import ConnSource, udp_sockets, window_pids
    for fam, ip in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        s = socket.socket(fam, socket.SOCK_DGRAM)
        s.bind((ip, 0))
        assert (os.getpid(), s.getsockname()[1]) in udp_sockets()
        st = ConnSource().state(os.path.basename(sys.executable))
        assert st.running and s.getsockname()[1] in st.udp_ports
        s.close()
    assert isinstance(window_pids(), set)
    me = os.path.basename(sys.executable)
    assert any(p.name.lower() == me.lower() for p in ConnSource().overview()) and ConnSource().look(me).running
