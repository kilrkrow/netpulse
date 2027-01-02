"""Keeps one row per server a watched program talks to (Qt-free).

Servers that appear later (the match server after the lobby) get a row by themselves. When the program closes its
connections to a server, the row stays with its history but is marked closed and no longer pinged; it goes on when the
program connects again. Old closed rows are folded away on screen (core/rc/rowgroups.py).

TCP says when a connection ends. UDP does not: there only silence tells, so a quiet spell has to last before it counts.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set

from core.rc.conns import ConnSource, ProgramState, Server, same_program
from core.rc.ipclass import CAT_CGNAT, CAT_PRIVATE, classify_ip
from core.rc.model import ORIGIN_PROGRAM
from core.rc.names import program_title

POLL_S = 2.0
MAX_SERVERS = 12            # rows in use per program: a browser talks to dozens
MAX_CLOSED = 20             # closed rows per program; the oldest give way
# how long without a sign of life before a connection counts as closed (the user can change the first three)
TCP_GRACE_S = 10.0          # many programs close a connection and open the next one right away
UDP_QUIET_S = 60.0          # its UDP port is closed too
UDP_QUIET_OPEN_S = 180.0    # the program still holds the port, so this may only be a quiet spell
MAX_QUIET_S = 600.0         # each time a closed row comes back its limit doubles, up to this, so it does not flicker


@dataclass
class Limits:
    tcp_s: float = TCP_GRACE_S
    udp_s: float = UDP_QUIET_S
    udp_open_s: float = UDP_QUIET_OPEN_S
    remove_s: Optional[float] = None      # closed rows are removed after this long; None = they are kept


@dataclass
class Watch:
    program: str
    keep: bool = True                                   # add servers that show up later
    skip: Set[str] = field(default_factory=set)         # addresses the user unticked or removed
    seen: Dict[str, float] = field(default_factory=dict)    # address -> when a connection to it last existed
    servers: Dict[str, Server] = field(default_factory=dict)        # as of the last look
    last: Dict[str, Server] = field(default_factory=dict)   # address -> its connections when there last were any
    back: Dict[str, int] = field(default_factory=dict)      # address -> how often it came back after going quiet


def server_label(name: str) -> str:
    """'login.example.net' -> 'login'. Empty when the name is only the address spelled out."""
    head = name.split(".")[0] if name else ""
    return "" if sum(c.isdigit() for c in head) > 6 else head


class ProgramWatcher:
    def __init__(self, paths, source: Optional[ConnSource] = None, clock: Callable[[], float] = time.time,
                 name_fn: Callable[[str], str] = lambda ip: "", on_change: Optional[Callable[[], None]] = None,
                 limits_fn: Callable[[], Limits] = Limits):
        self.paths = paths
        self.source = source or ConnSource()
        self.clock = clock
        self.name_fn = name_fn
        self.on_change = on_change
        self.limits_fn = limits_fn
        self._watches: Dict[str, Watch] = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _key(program: str) -> str:
        p = program.strip().lower()
        return p[:-4] if p.endswith(".exe") else p

    @staticmethod
    def row_id(program: str, ip: str) -> str:
        return f"prog:{ProgramWatcher._key(program)}:{ip}"

    # ------------------------------------------------------------------ what is watched
    def programs(self) -> List[str]:
        with self._lock:
            return [w.program for w in self._watches.values()]

    def watch(self, program: str, servers: List[Server], skip: List[str] = (), keep: bool = True) -> int:
        """Start watching. `servers` get a row now. Returns how many rows there are for this program."""
        with self._lock:
            w = self._watches.setdefault(self._key(program), Watch(program))
            w.keep = keep
            w.skip = (w.skip | set(skip)) - {s.ip for s in servers}
            for s in servers:
                self._add(w, s)
            n = len(self._rows(w))
        self._changed()
        return n

    def skip(self, program: str, ip: str) -> None:
        """The user removed a server's row: do not bring it back. With no row left the program is forgotten."""
        with self._lock:
            w = self._watches.get(self._key(program))
            if w is None:
                return
            w.skip.add(ip)
            if not self._rows(w):
                del self._watches[self._key(program)]
        self._changed()

    def forget(self, program: str) -> None:
        with self._lock:
            w = self._watches.pop(self._key(program), None)
            ids = self._rows(w) if w else []
        for rid in ids:
            self.paths.remove(rid)
        self._changed()

    def _changed(self) -> None:
        if self.on_change:
            self.on_change()

    def load(self, saved: List[dict]) -> None:
        with self._lock:
            for p in saved:
                self._watches.setdefault(self._key(p["program"]), Watch(
                    p["program"], True, {x for x in p.get("skip", []) if isinstance(x, str)}))

    def to_settings(self) -> List[dict]:
        with self._lock:
            return [{"program": w.program, "skip": sorted(w.skip)[:50]} for w in self._watches.values() if w.keep]

    def server(self, program: str, ip: str) -> Optional[Server]:
        """The connections behind one row, as of the last look."""
        with self._lock:
            w = self._watches.get(self._key(program))
            if w is not None and ip in w.servers:
                return w.servers[ip]
        return next((s for s in self.source.servers(program) if s.ip == ip), None)

    def servers_of(self, program: str) -> Dict[str, Server]:
        """What the last look found, without looking again (cheap enough for every repaint)."""
        with self._lock:
            w = self._watches.get(self._key(program))
            return dict(w.servers) if w else {}

    def _rows(self, w: Watch) -> List[str]:
        return [s.id for s in self.paths.specs() if s.program and same_program(s.program, w.program)]

    def _spec(self, w: Watch, ip: str):
        return next((s for s in self.paths.specs() if s.program and s.host == ip and same_program(s.program, w.program)),
                    None)

    def _label(self, w: Watch, ip: str) -> str:
        """What tells this server apart from the program's others: its role when its name says one, else its address."""
        role = server_label(self.name_fn(ip))
        taken = {s.label for s in self.paths.specs() if s.program and same_program(s.program, w.program)}
        return ip if not role else f"{role} {ip}" if role in taken else role

    def _add(self, w: Watch, s: Server) -> None:
        now = self.clock()
        heard = s.last_ts(now)
        w.seen[s.ip], w.servers[s.ip], w.last[s.ip] = max(heard, w.seen.get(s.ip, heard)), s, s
        spec = self._spec(w, s.ip)
        if spec is not None:
            spec.ports, spec.what = s.ports, s.what
            if spec.closed_ts is not None and heard > spec.closed_ts:
                if not spec.exited:
                    w.back[s.ip] = w.back.get(s.ip, 0) + 1
                self.paths.reopen(spec.id)
            return
        if sum(1 for x in self.paths.specs() if x.program and x.closed_ts is None
               and same_program(x.program, w.program)) >= MAX_SERVERS:
            return
        self.paths.add(s.ip, program_title(w.program), ORIGIN_PROGRAM, program=w.program, ports=s.ports,
                       rid=self.row_id(w.program, s.ip), label=self._label(w, s.ip), what=s.what)

    # ------------------------------------------------------------------ polling
    def _quiet_limit(self, w: Watch, ip: str, st: ProgramState) -> float:
        """How long this server may go without a sign of life before its row counts as closed."""
        last = w.last.get(ip)
        udp = [c.local_port for c in last.conns if c.proto == "UDP"] if last else []
        opt = self.limits_fn()
        limit = opt.tcp_s
        if udp:
            held = any(p in st.udp_ports for p in udp)
            if not st.hears_udp:             # the helper is off: only the port can tell
                return math.inf if held else opt.tcp_s
            limit = max(opt.udp_s, opt.udp_open_s) if held else opt.udp_s
        return min(max(MAX_QUIET_S, limit), limit * 2 ** min(10, w.back.get(ip, 0)))

    def run_once(self) -> None:
        with self._lock:
            watches = list(self._watches.values())
        for w in watches:
            st = self.source.state(w.program)
            if st is None:
                continue
            with self._lock:
                if self._watches.get(self._key(w.program)) is not w:
                    continue
                w.servers = {s.ip: s for s in st.servers}
                for s in st.servers:
                    known = s.ip in w.seen
                    if s.ip in w.skip or not (known or w.keep) or classify_ip(s.ip) in (CAT_PRIVATE, CAT_CGNAT):
                        continue
                    self._add(w, s)
                self._close_quiet(w, st)

    def _close_quiet(self, w: Watch, st: ProgramState) -> None:
        now = self.clock()
        mine = {s.host: s for s in self.paths.specs() if s.program and same_program(s.program, w.program)}
        for ip, ts in list(w.seen.items()):
            spec = mine.get(ip)
            if spec is None:
                if w.keep and now - ts > MAX_QUIET_S:    # without "keep" these are the only servers that may return
                    for d in (w.seen, w.last, w.back):
                        d.pop(ip, None)
            elif spec.closed_ts is None and (not st.running or now - ts > self._quiet_limit(w, ip, st)):
                self.paths.close(spec.id, ts)
        for spec in mine.values():
            spec.exited = not st.running
        old = sorted((s for s in mine.values() if s.closed_ts is not None and not s.keep and not s.traced),
                     key=lambda s: -s.closed_ts)
        remove_s = self.limits_fn().remove_s
        for i, spec in enumerate(old):
            if i >= MAX_CLOSED or (remove_s is not None and now - spec.closed_ts > remove_s):
                self.paths.remove(spec.id)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="np-programs", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self._watches:
                    self.run_once()
            except Exception:                   # a failed look at the table must not end the watch
                pass
            self._stop.wait(POLL_S)
