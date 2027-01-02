"""Which servers is a program talking to? (Qt-free)

TCP comes from the Windows connection table (GetExtendedTcpTable): remote address, port, owning process and the time the
connection was opened. No administrator rights and no child processes.

Windows keeps no remote address for UDP, which most games and calls use. Those come from core/rc/udptrace.py, an elevated
helper the user starts on purpose.
"""

from __future__ import annotations

import ctypes
import re
import socket
import struct
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from core.rc.ipclass import CAT_INVALID, CAT_LINK_LOCAL, CAT_LOOPBACK, CAT_MULTICAST, classify_ip, parse_ip

WELL_KNOWN = {
    (22, "TCP"): "SSH", (25, "TCP"): "Mail (SMTP)", (53, "TCP"): "DNS", (53, "UDP"): "DNS", (80, "TCP"): "HTTP",
    (123, "UDP"): "Time (NTP)", (143, "TCP"): "Mail (IMAP)", (443, "TCP"): "HTTPS", (443, "UDP"): "HTTPS (QUIC)",
    (465, "TCP"): "Mail (SMTP)", (587, "TCP"): "Mail (SMTP)", (993, "TCP"): "Mail (IMAP)",
    (3074, "UDP"): "Xbox Live", (3389, "TCP"): "Remote Desktop", (3478, "UDP"): "Voice / call setup (STUN)",
    (5222, "TCP"): "Chat (XMPP)", (5223, "TCP"): "Push messages", (8080, "TCP"): "HTTP",
}


@dataclass(frozen=True)
class Conn:
    pid: int
    ip: str
    port: int
    proto: str = "TCP"                    # "TCP" | "UDP"
    local_port: int = 0
    opened_ts: Optional[float] = None     # epoch seconds, when known
    last_ts: Optional[float] = field(default=None, compare=False)     # UDP: when it was last heard; TCP: None, open now


@dataclass
class Server:
    """All connections of one program to one remote address: the unit that becomes a row (addresses are pinged, not ports)."""

    ip: str
    conns: List[Conn] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.conns)

    @property
    def opened_ts(self) -> Optional[float]:
        ts = [c.opened_ts for c in self.conns if c.opened_ts]
        return min(ts) if ts else None

    @property
    def ports(self) -> List[str]:
        return [f"{p} {pr}" for p, pr in sorted({(c.port, c.proto) for c in self.conns})]

    def last_ts(self, now: float) -> float:
        """When there was last a sign of a connection: now for TCP, the last datagram for UDP."""
        return max((now if c.last_ts is None else c.last_ts for c in self.conns), default=now)

    @property
    def has_udp(self) -> bool:
        return any(c.proto == "UDP" for c in self.conns)

    @property
    def what(self) -> str:
        """Plain words for what the traffic looks like."""
        for c in sorted(self.conns, key=lambda c: (c.proto != "UDP", c.port)):
            known = WELL_KNOWN.get((c.port, c.proto))
            if known:
                return known
        return "Game or call traffic (UDP)" if self.has_udp else "TCP"


def routable(ip: str) -> bool:
    return classify_ip(ip) not in (CAT_INVALID, CAT_LOOPBACK, CAT_LINK_LOCAL, CAT_MULTICAST) \
        and ip not in ("0.0.0.0", "::", "255.255.255.255")


def group_servers(conns: Iterable[Conn]) -> List[Server]:
    """One entry per remote address: game and call traffic first, then the longest-lived."""
    by_ip: Dict[str, Server] = {}
    for c in dict.fromkeys(conns):
        if routable(c.ip):
            by_ip.setdefault(c.ip, Server(c.ip)).conns.append(c)
    return sorted(by_ip.values(), key=lambda s: (not any(c.proto == "UDP" for c in s.conns), s.opened_ts is None,
                                                 s.opened_ts or 0.0, s.ip))


@dataclass
class ProgramInfo:
    """A running program in the list to pick from."""

    name: str
    window: bool = False                  # has a window on screen: most likely what the user is looking for
    servers: int = 0


@dataclass
class ProgramState:
    """One look at a watched program."""

    running: bool
    servers: List[Server] = field(default_factory=list)
    udp_ports: Set[int] = field(default_factory=set)      # its own open UDP ports
    hears_udp: bool = False               # the helper is on, so silence means something


@dataclass
class Look:
    """What is known about one program right now, enough to explain an empty list."""

    running: bool = False
    servers: List[Server] = field(default_factory=list)
    local: int = 0                        # TCP connections that stay on this PC
    udp_ports: int = 0                    # UDP ports it holds open; who is at the other end needs the helper
    related: List[Tuple[str, str, int]] = field(default_factory=list)   # (program, "parent" | "child", servers)


def squash(text: str) -> str:
    """For searching: 'Crimson Desert.exe', 'crimsondesert' and 'crimson desert' are the same."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\.exe$", "", text.strip().lower()))


def same_program(a: str, b: str) -> bool:
    strip = lambda n: re.sub(r"\.exe$", "", n.strip().lower())
    return bool(strip(a)) and strip(a) == strip(b)


if sys.platform == "win32":
    from ctypes import wintypes

    TCP_TABLE_OWNER_MODULE_CONNECTIONS = 7        # established connections, with owner and creation time
    ERROR_INSUFFICIENT_BUFFER = 122
    _EPOCH_DIFF = 11644473600.0

    class _TCPROW4(ctypes.Structure):
        _fields_ = [("dwState", wintypes.DWORD), ("dwLocalAddr", wintypes.DWORD), ("dwLocalPort", wintypes.DWORD),
                    ("dwRemoteAddr", wintypes.DWORD), ("dwRemotePort", wintypes.DWORD), ("dwOwningPid", wintypes.DWORD),
                    ("liCreateTimestamp", ctypes.c_longlong), ("OwningModuleInfo", ctypes.c_ulonglong * 16)]

    class _TCPROW6(ctypes.Structure):
        _fields_ = [("ucLocalAddr", ctypes.c_ubyte * 16), ("dwLocalScopeId", wintypes.DWORD),
                    ("dwLocalPort", wintypes.DWORD), ("ucRemoteAddr", ctypes.c_ubyte * 16),
                    ("dwRemoteScopeId", wintypes.DWORD), ("dwRemotePort", wintypes.DWORD), ("dwState", wintypes.DWORD),
                    ("dwOwningPid", wintypes.DWORD), ("liCreateTimestamp", ctypes.c_longlong),
                    ("OwningModuleInfo", ctypes.c_ulonglong * 16)]

    class _UDPROW4(ctypes.Structure):
        _fields_ = [("dwLocalAddr", wintypes.DWORD), ("dwLocalPort", wintypes.DWORD), ("dwOwningPid", wintypes.DWORD)]

    class _UDPROW6(ctypes.Structure):
        _fields_ = [("ucLocalAddr", ctypes.c_ubyte * 16), ("dwLocalScopeId", wintypes.DWORD),
                    ("dwLocalPort", wintypes.DWORD), ("dwOwningPid", wintypes.DWORD)]

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    _iphlp = ctypes.WinDLL("iphlpapi")
    _iphlp.GetExtendedTcpTable.restype = wintypes.DWORD
    _iphlp.GetExtendedTcpTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                                           wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    _iphlp.GetExtendedUdpTable.restype = wintypes.DWORD
    _iphlp.GetExtendedUdpTable.argtypes = _iphlp.GetExtendedTcpTable.argtypes
    _u32 = ctypes.WinDLL("user32")
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _u32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    _u32.IsWindowVisible.argtypes = [wintypes.HWND]
    _u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    def _table(family: int, row_type, fn=None, kind: int = TCP_TABLE_OWNER_MODULE_CONNECTIONS) -> list:
        fn = fn or _iphlp.GetExtendedTcpTable
        size = wintypes.DWORD(0)
        for _ in range(5):                           # the table can grow between asking for its size and reading it
            buf = ctypes.create_string_buffer(max(size.value, 8))
            rc = fn(buf, ctypes.byref(size), False, family, kind, 0)
            if rc == 0:
                n = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD)).contents.value
                off = max(ctypes.alignment(row_type), 4)
                return list((row_type * n).from_buffer_copy(buf.raw[off:off + n * ctypes.sizeof(row_type)]))
            if rc != ERROR_INSUFFICIENT_BUFFER:
                return []
            size.value += 4096
        return []

    def _opened(filetime: int) -> Optional[float]:
        return filetime / 1e7 - _EPOCH_DIFF if filetime > 0 else None

    def tcp_connections() -> List[Conn]:
        out = []
        port = lambda v: socket.ntohs(v & 0xFFFF)
        for r in _table(2, _TCPROW4):
            out.append(Conn(r.dwOwningPid, socket.inet_ntoa(struct.pack("<I", r.dwRemoteAddr)), port(r.dwRemotePort),
                            "TCP", port(r.dwLocalPort), _opened(r.liCreateTimestamp)))
        for r in _table(23, _TCPROW6):
            ip = parse_ip(socket.inet_ntop(socket.AF_INET6, bytes(r.ucRemoteAddr)))
            ip = str(ip.ipv4_mapped or ip)
            out.append(Conn(r.dwOwningPid, ip, port(r.dwRemotePort), "TCP", port(r.dwLocalPort),
                            _opened(r.liCreateTimestamp)))
        return out

    def udp_sockets() -> List[Tuple[int, int]]:
        """(pid, local port) of every open UDP port. Windows has no remote address for these."""
        port = lambda v: socket.ntohs(v & 0xFFFF)
        fn = _iphlp.GetExtendedUdpTable
        return sorted({(r.dwOwningPid, port(r.dwLocalPort)) for fam, row in ((2, _UDPROW4), (23, _UDPROW6))
                       for r in _table(fam, row, fn, 1)})           # 1 = UDP_TABLE_OWNER_PID

    def window_pids() -> Set[int]:
        """Processes with a titled window on screen. The titles themselves are not read."""
        out: Set[int] = set()

        def each(hwnd, _l):
            if _u32.IsWindowVisible(hwnd) and _u32.GetWindowTextLengthW(hwnd):
                pid = wintypes.DWORD(0)
                _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                out.add(pid.value)
            return True
        _u32.EnumWindows(_WNDENUMPROC(each), 0)
        return out

    def processes() -> List[Tuple[int, str, int]]:
        """(pid, image name, parent pid) of every running process."""
        h = _k32.CreateToolhelp32Snapshot(0x00000002, 0)
        if h is None or h == ctypes.c_void_p(-1).value:
            return []
        out = []
        try:
            e = _PROCESSENTRY32W(dwSize=ctypes.sizeof(_PROCESSENTRY32W))
            ok = _k32.Process32FirstW(h, ctypes.byref(e))
            while ok:
                out.append((int(e.th32ProcessID), e.szExeFile, int(e.th32ParentProcessID)))
                ok = _k32.Process32NextW(h, ctypes.byref(e))
        finally:
            _k32.CloseHandle(h)
        return out
else:
    def tcp_connections() -> List[Conn]:
        return []

    def udp_sockets() -> List[Tuple[int, int]]:
        return []

    def window_pids() -> Set[int]:
        return set()

    def processes() -> List[Tuple[int, str, int]]:
        return []


# started by nearly everything, so being related to them says nothing
_SHELLS = {"explorer.exe", "svchost.exe", "services.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "conhost.exe"}


class ConnSource:
    """Connections of a program by image name. The simulated source in tests and demos has the same two methods."""

    def __init__(self, tcp=tcp_connections, procs=processes, udp=None, sockets=udp_sockets, windows=window_pids):
        self._tcp, self._procs, self.udp = tcp, procs, udp       # udp: object with conns() -> List[Conn], or None
        self._sockets, self._windows = sockets, windows

    def _conns(self) -> List[Conn]:
        return self._tcp() + (self.udp.conns() if self.udp is not None else [])

    def overview(self) -> List[ProgramInfo]:
        """Every running program once: those with a window first, then those that talk to a server."""
        windows, ips = self._windows(), {}
        for c in self._conns():
            if routable(c.ip):
                ips.setdefault(c.pid, set()).add(c.ip)
        found: Dict[str, ProgramInfo] = {}
        talk: Dict[str, Set[str]] = {}
        for pid, name, *_ in self._procs():
            if pid > 4 and name:
                p = found.setdefault(name.lower(), ProgramInfo(name))
                p.window = p.window or pid in windows
                talk.setdefault(name.lower(), set()).update(ips.get(pid, ()))
        for k, p in found.items():
            p.servers = len(talk[k])
        return sorted(found.values(), key=lambda p: (not p.window, not p.servers, p.name.lower()))

    def look(self, program: str) -> Look:
        procs = [(p[0], p[1], p[2] if len(p) > 2 else 0) for p in self._procs()]
        pids = {pid for pid, name, _ in procs if same_program(name, program)}
        if not pids:
            return Look()
        conns = self._conns()
        out = Look(True, group_servers(c for c in conns if c.pid in pids),
                   sum(1 for c in conns if c.pid in pids and classify_ip(c.ip) == CAT_LOOPBACK),
                   sum(1 for pid, _port in self._sockets() if pid in pids))
        if not out.servers:
            above = {pp for pid, _n, pp in procs if pid in pids}
            seen = set()
            for pid, name, pp in procs:
                how = "parent" if pid in above else "child" if pp in pids else ""
                if not how or pid <= 4 or pid in pids or name.lower() in _SHELLS | seen:
                    continue
                n = len(group_servers(c for c in conns if c.pid == pid))
                if n:
                    seen.add(name.lower())
                    out.related.append((name, how, n))
        return out

    def programs(self) -> List[str]:
        names: Dict[str, str] = {}
        for pid, name, *_ in self._procs():
            if pid > 4 and name:
                names.setdefault(name.lower(), name)
        return sorted(names.values(), key=str.lower)

    def servers(self, program: str) -> List[Server]:
        st = self.state(program)
        return st.servers if st else []

    def state(self, program: str) -> Optional[ProgramState]:
        """None when Windows gave no list of processes: nothing can be concluded from that."""
        procs = self._procs()
        if not procs:
            return None
        pids: Set[int] = {pid for pid, name, *_ in procs if same_program(name, program)}
        udp = self.udp
        if not pids:
            return ProgramState(False, hears_udp=udp is not None)
        conns = [c for c in self._tcp() if c.pid in pids]
        if udp is not None:
            conns += [c for c in udp.conns() if c.pid in pids]
        return ProgramState(True, group_servers(conns), {port for pid, port in self._sockets() if pid in pids},
                            udp is not None)

    def running(self, program: str) -> bool:
        return any(same_program(name, program) for _pid, name, *_ in self._procs())


class SimConnSource(ConnSource):
    """The simulated game: two TCP servers, and two UDP servers that show once UDP is switched on."""

    PROGRAM = "EmberReach.exe"

    def __init__(self, clock=time.time):
        t = clock()
        tcp = [Conn(4242, "198.51.100.120", 443, "TCP", 50101, t - 41 * 60)] + \
              [Conn(4242, "192.0.2.140", 443, "TCP", 50110 + i, t - 125) for i in range(4)]
        self._u = [Conn(4242, "203.0.113.50", 27015, "UDP", 50200 + i, t - 14 * 60) for i in range(3)] + \
                  [Conn(4242, "203.0.113.77", 3478, "UDP", 50301, t - 13 * 60)]
        procs = [(4242, self.PROGRAM, 4100), (4300, "Browser.exe", 1), (4400, "VideoCall.exe", 1),
                 (4100, "GameLauncher.exe", 1), (4500, "SoloQuest.exe", 4100)]
        tcp.append(Conn(4100, "192.0.2.150", 443, "TCP", 50400, t - 50 * 60))
        super().__init__(lambda: tcp, lambda: procs, None, lambda: [(4242, 50200 + i) for i in range(4)],
                         lambda: {4242, 4300, 4400, 4500})

    def conns(self) -> List[Conn]:
        return self._u


class SimClosingSource(SimConnSource):
    """Adds a chat program whose connections come and go, and a game that was closed a while ago. Times are seconds
    relative to the start of the live part; None means it goes on."""

    CHAT, GAME = "ChatApp.exe", "EmberReach.exe"
    PLAN = [("198.51.100.120", 443, "TCP", -900, None), ("192.0.2.140", 443, "TCP", -900, None),
            ("203.0.113.77", 19304, "UDP", -900, -260), ("198.51.100.131", 443, "UDP", -850, None),
            ("198.51.100.132", 443, "TCP", -860, -130), ("198.51.100.133", 443, "TCP", -880, -700),
            ("198.51.100.134", 443, "TCP", -890, -760), ("198.51.100.135", 443, "UDP", -895, -790)]

    def __init__(self, clock=time.time, origin: float = 0.0):
        super().__init__(clock)
        self._clock, self._origin = clock, origin
        self.udp = self
        self._tcp = lambda: self._now("TCP")
        self._procs = lambda: [(5100, self.CHAT, 1), (4300, "Browser.exe", 1)] + \
            ([(4242, self.GAME, 1)] if self._clock() - self._origin < -200 else [])
        self._sockets = list

    def _now(self, proto: str) -> List[Conn]:
        t = self._clock() - self._origin
        out = [Conn(5100, ip, port, proto, 50100 + i, self._origin + a) for i, (ip, port, pr, a, b) in
               enumerate(self.PLAN) if pr == proto and a <= t and (b is None or t < b)]
        if proto == "UDP":
            out.append(Conn(4242, "203.0.113.50", 27015, "UDP", 50200, self._origin - 900))
        return out

    def conns(self) -> List[Conn]:
        return self._now("UDP")
