"""Keeps one row per server a watched program talks to (Qt-free).

Servers that appear later (the match server after the lobby) get a row by themselves. A server the program has left alone
for ten minutes loses its row again, so a long session does not fill the screen with old matches.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set

from core.rc.conns import ConnSource, Server, same_program
from core.rc.ipclass import CAT_CGNAT, CAT_PRIVATE, classify_ip
from core.rc.model import ORIGIN_PROGRAM
from core.rc.names import program_title

POLL_S = 2.0
GONE_S = 600.0
MAX_SERVERS = 12            # rows per program: a browser talks to dozens


@dataclass
class Watch:
    program: str
    keep: bool = True                                   # add servers that show up later
    skip: Set[str] = field(default_factory=set)         # addresses the user unticked or removed
    seen: Dict[str, float] = field(default_factory=dict)    # address -> when a connection to it last existed
    servers: Dict[str, Server] = field(default_factory=dict)


def server_label(name: str) -> str:
    """'login.example.net' -> 'login'. Empty when the name is only the address spelled out."""
    head = name.split(".")[0] if name else ""
    return "" if sum(c.isdigit() for c in head) > 6 else head


class ProgramWatcher:
    def __init__(self, paths, source: Optional[ConnSource] = None, clock: Callable[[], float] = time.time,
                 name_fn: Callable[[str], str] = lambda ip: "", on_change: Optional[Callable[[], None]] = None):
        self.paths = paths
        self.source = source or ConnSource()
        self.clock = clock
        self.name_fn = name_fn
        self.on_change = on_change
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

    def _add(self, w: Watch, s: Server) -> None:
        w.seen[s.ip], w.servers[s.ip] = self.clock(), s
        mine = self._rows(w)
        if any(self.paths.spec(r).host == s.ip for r in mine if self.paths.spec(r)):
            spec = next(self.paths.spec(r) for r in mine if self.paths.spec(r) and self.paths.spec(r).host == s.ip)
            spec.ports = s.ports
            return
        if len(mine) >= MAX_SERVERS:
            return
        title = program_title(w.program)
        if mine:
            title += f" ({server_label(self.name_fn(s.ip)) or len(mine) + 1})"
        self.paths.add(s.ip, title, ORIGIN_PROGRAM, program=w.program, ports=s.ports,
                       rid=self.row_id(w.program, s.ip))

    # ------------------------------------------------------------------ polling
    def run_once(self) -> None:
        now = self.clock()
        with self._lock:
            watches = list(self._watches.values())
        for w in watches:
            found = self.source.servers(w.program)
            with self._lock:
                if self._watches.get(self._key(w.program)) is not w:
                    continue
                w.servers = {s.ip: s for s in found}
                for s in found:
                    known = s.ip in w.seen
                    if s.ip in w.skip or not (known or w.keep) or classify_ip(s.ip) in (CAT_PRIVATE, CAT_CGNAT):
                        continue
                    self._add(w, s)
                for ip, ts in list(w.seen.items()):
                    if now - ts > GONE_S:
                        del w.seen[ip]
                        for rid in self._rows(w):
                            spec = self.paths.spec(rid)
                            if spec is not None and spec.host == ip:
                                self.paths.remove(rid)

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
