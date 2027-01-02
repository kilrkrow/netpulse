"""Many destinations at once (Qt-free): ping-only rows, traced rows, and the trunk they share.

  * A ping-only ("light") row sends one end-to-end echo per interval. Cheap, so many are allowed.
  * A traced row has its own ProbeEngine, which maps and probes every hop. Hops it has in common with the main path
    (same TTL, same address) are not probed twice: the main path's samples are used for both.
  * A light row that starts failing on its own is promoted to traced, so the trouble can be located.
"""

from __future__ import annotations

import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, List, Optional

from core.rc.ipclass import CAT_CGNAT, CAT_LINK_LOCAL, CAT_LOOPBACK, CAT_PRIVATE, classify_ip, parse_ip
from core.rc.model import (ORIGIN_MAIN, ORIGIN_USER, ROW_MAIN, SEG_INTERNET, HopView, PathSnapshot, RowView, Sample)
from core.rc.names import display_name, program_title, resolve
from core.rc.probe import ProbeConfig, ProbeEngine, Prober

MAX_TRACED = 5              # traced paths, the main one included
MAX_ROWS = 40
HISTORY = 3600              # samples kept per destination
RESOLVE_AGAIN_S = 300.0
RESOLVE_RETRY_S = 15.0
LOCAL_CATEGORIES = (CAT_PRIVATE, CAT_LINK_LOCAL, CAT_LOOPBACK, CAT_CGNAT)


@dataclass
class RowSpec:
    id: str
    host: str
    name: str = ""
    origin: str = ORIGIN_USER
    traced: bool = False
    auto_traced: bool = False
    paused: bool = False
    program: str = ""
    ports: List[str] = field(default_factory=list)
    label: str = ""                       # see RowView
    what: str = ""
    keep: bool = False
    closed_ts: Optional[float] = None
    reopened_ts: Optional[float] = None
    exited: bool = False
    renamed: bool = False

    def to_settings(self) -> dict:
        # a path NetPulse opened by itself is a reaction to trouble, not a choice to keep
        return {"host": self.host, "name": self.name, "traced": self.traced and not self.auto_traced,
                "paused": self.paused}


def row_id(host: str) -> str:
    return "row:" + host.lower()


def shared_prefix(a: List[HopView], b: List[HopView]) -> int:
    """How many leading hops two traced paths have in common. Two silent hops count only when a later hop matches."""
    n = 0
    for x, y in zip(a, b):
        if x.is_target or y.is_target or x.ttl != y.ttl:
            break
        if x.ip and y.ip:
            if x.ip != y.ip:
                break
            n = x.ttl
        elif x.ip or y.ip:
            continue                     # one of them has not answered yet: undecided, a later match settles it
    return n


class _Row:
    def __init__(self, spec: RowSpec):
        self.spec = spec
        self.ip: Optional[str] = spec.host if parse_ip(spec.host) else None
        self.samples: Deque[Sample] = deque(maxlen=HISTORY)
        self.total_sent = 0
        self.ever_ok = False
        self.error = ""
        self.busy = False
        self.resolved_ts = 0.0
        self.engine: Optional[ProbeEngine] = None
        self.snap: Optional[PathSnapshot] = None
        self.shared = 0


class PathSet:
    """Every destination besides the main path. All public methods are safe to call from any thread."""

    def __init__(self, prober: Prober, clock: Callable[[], float] = time.time,
                 interval_fn: Callable[[], float] = lambda: 1.0, timeout_fn: Callable[[], int] = lambda: 1000,
                 resolve_fn: Callable[[str], Optional[str]] = resolve,
                 engine_factory: Optional[Callable[..., ProbeEngine]] = None):
        self.prober = prober
        self.clock = clock
        self.interval_fn = interval_fn
        self.timeout_fn = timeout_fn
        self.resolve_fn = resolve_fn
        self.engine_factory = engine_factory or (
            lambda cfg, **kw: ProbeEngine(prober, cfg, clock=clock, **kw))
        self._rows: Dict[str, _Row] = {}
        self._lock = threading.RLock()
        self._pool: Optional[ThreadPoolExecutor] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ rows
    def specs(self) -> List[RowSpec]:
        with self._lock:
            return [r.spec for r in self._rows.values()]

    def spec(self, rid: str) -> Optional[RowSpec]:
        with self._lock:
            r = self._rows.get(rid)
            return r.spec if r else None

    def add(self, host: str, name: str = "", origin: str = ORIGIN_USER, traced: bool = False, paused: bool = False,
            program: str = "", ports: Optional[List[str]] = None, rid: Optional[str] = None, label: str = "",
            what: str = "") -> Optional[RowSpec]:
        """Add a destination (or return the row that already watches it). None when the list is full."""
        rid = rid or row_id(host)
        with self._lock:
            if rid in self._rows:
                spec = self._rows[rid].spec
                spec.ports = sorted(set(spec.ports) | set(ports or []))
                return spec
            if sum(1 for r in self._rows.values() if r.spec.closed_ts is None) >= MAX_ROWS:
                return None
            spec = RowSpec(rid, host, name or display_name(host), origin, False, False, paused, program,
                           list(ports or []), label, what)
            self._rows[rid] = _Row(spec)
        if traced:
            self.show_hops(rid)
        return spec

    def remove(self, rid: str) -> None:
        with self._lock:
            row = self._rows.pop(rid, None)
        if row and row.engine:
            self._retire(row.engine)

    def set_paused(self, rid: str, paused: bool) -> None:
        with self._lock:
            row = self._rows.get(rid)
            if row:
                row.spec.paused = paused
                if row.engine:
                    row.engine.set_paused(paused or row.spec.closed_ts is not None)

    def close(self, rid: str, ts: float) -> None:
        """The program has no connection here any more (the last sign was at `ts`): keep the history, stop pinging."""
        spec = self.spec(rid)
        if spec is None or spec.closed_ts is not None:
            return
        if spec.auto_traced:                 # opened because of trouble, not because the user asked
            self.hide_hops(rid)
        with self._lock:
            row = self._rows.get(rid)
            if row:
                row.spec.closed_ts = ts
                if row.engine:
                    row.engine.set_paused(True)

    def reopen(self, rid: str) -> None:
        """Connected again: the same row goes on. What was measured before is history and is not judged again."""
        spec = self.spec(rid)
        if spec is None or spec.closed_ts is None:
            return
        if spec.traced and self.traced_count() >= MAX_TRACED:      # its place was taken meanwhile
            self.hide_hops(rid)
        with self._lock:
            row = self._rows.get(rid)
            if row:
                row.spec.closed_ts, row.spec.exited, row.spec.reopened_ts = None, False, self.clock()
                if row.engine:
                    row.engine.set_paused(row.spec.paused)

    def set_keep(self, rid: str, keep: bool) -> None:
        spec = self.spec(rid)
        if spec is not None:
            spec.keep = keep

    def rename(self, rid: str, name: str) -> None:
        with self._lock:
            row = self._rows.get(rid)
            if row:
                s = row.spec
                s.name = name.strip() or (program_title(s.program) if s.program else display_name(s.host))
                s.renamed = bool(name.strip())

    def traced_count(self) -> int:
        with self._lock:
            return 1 + sum(1 for r in self._rows.values() if r.spec.traced and r.spec.closed_ts is None)

    def show_hops(self, rid: str, auto: bool = False) -> str:
        """Promote a row to traced. Returns "" or the reason it cannot be traced."""
        with self._lock:
            row = self._rows.get(rid)
            if row is None:
                return "That row is gone."
            if row.spec.traced:
                return ""
            if row.ip and parse_ip(row.ip).version != 4:
                return "Hops can only be shown for IPv4 addresses. This one is still pinged end to end."
            if self.traced_count() >= MAX_TRACED:
                return f"NetPulse traces {MAX_TRACED} paths at most. Hide another row's hops first."
            if row.spec.closed_ts is not None:
                return "That connection is closed. Its hops can be shown when the program connects again."
            row.spec.traced, row.spec.auto_traced = True, auto
        return ""

    def hide_hops(self, rid: str) -> None:
        with self._lock:
            row = self._rows.get(rid)
            if row is None or not row.spec.traced:
                return
            row.spec.traced = row.spec.auto_traced = False
            eng, row.engine, row.snap, row.shared = row.engine, None, None, 0
            if eng:
                self._take_history(row, eng)
        if eng:
            self._retire(eng)

    @staticmethod
    def _take_history(row: _Row, eng: ProbeEngine) -> None:
        samples = eng.target_samples()
        row.samples = deque(samples, maxlen=HISTORY)
        row.total_sent = max(row.total_sent, len(samples))
        row.ever_ok = row.ever_ok or any(s.ok for s in samples)

    @staticmethod
    def _retire(eng: ProbeEngine) -> None:
        """Stop an engine without making the caller wait for its last round of probes."""
        threading.Thread(target=eng.stop, name="np-row-stop", daemon=True).start()

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="np-row")
        with self._lock:
            engines = [r.engine for r in self._rows.values() if r.engine]
        for e in engines:
            e.start()
        self._thread = threading.Thread(target=self._loop, name="np-rows", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._thread = None
        with self._lock:
            engines = [r.engine for r in self._rows.values() if r.engine]
        for e in engines:
            e.stop()
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self.run_once()
            except Exception:                # one bad row must never stop the others
                pass
            self._stop.wait(max(0.05, self.interval_fn() - (time.monotonic() - t0)))

    # ------------------------------------------------------------------ one cycle
    def run_once(self) -> None:
        """Probe every ping-only row once. With a pool each row runs on its own, so a dead one never slows the rest."""
        with self._lock:
            rows = [r for r in self._rows.values() if not r.spec.paused and r.spec.closed_ts is None and not r.busy]
            for r in rows:
                r.busy = True
        for r in rows:
            if self._pool:
                try:
                    self._pool.submit(self._step, r)
                except RuntimeError:         # shutting down
                    r.busy = False
            else:
                self._step(r)
                if r.engine:
                    r.engine.run_once()

    def _step(self, row: _Row) -> None:
        try:
            self._resolve(row)
            if row.ip is None:
                return
            if row.spec.traced:
                self._ensure_engine(row)
                if row.engine is not None:
                    return                   # the traced engine probes the far end too
            self._ping(row)
        finally:
            row.busy = False

    def _resolve(self, row: _Row) -> None:
        if parse_ip(row.spec.host):
            return
        now = self.clock()
        age = now - row.resolved_ts
        if row.ip is not None and age < RESOLVE_AGAIN_S:
            return
        if row.ip is None and row.resolved_ts and age < RESOLVE_RETRY_S:
            return
        row.resolved_ts = now
        ip = self.resolve_fn(row.spec.host)
        if ip is None:
            if row.ip is None:
                row.error = "no address found for this name"
            return                           # an outage also breaks name lookups: keep the address that worked
        row.error = ""
        if ip != row.ip:
            row.ip = ip
            if row.engine:
                row.engine.set_target(ip)

    def _ensure_engine(self, row: _Row) -> None:
        with self._lock:
            if row.engine is not None or not row.spec.traced or row.ip is None:
                return
            if parse_ip(row.ip).version != 4:
                row.spec.traced = row.spec.auto_traced = False
                row.error = "hops can only be shown for IPv4 addresses"
                return
            cfg = ProbeConfig(target=row.ip, interval_s=self.interval_fn(), timeout_ms=self.timeout_fn(),
                              history=HISTORY, dish_lan_ip="")

            def keep(snap, r=row):
                r.snap = snap

            eng = self.engine_factory(cfg, on_snapshot=keep, skip_fn=lambda ttl, r=row: ttl <= r.shared)
            eng.seed_target(row.samples)
            row.engine = eng
            if self._thread is not None:
                eng.start()

    def _ping(self, row: _Row) -> None:
        ts = self.clock()
        ip = row.ip
        try:
            r = self.prober.echo(ip, 128, self.timeout_fn())
            s = Sample(ts, bool(r.ok and r.reached), r.rtt_ms if r.ok and r.reached else None, r.address, r.status)
        except Exception as exc:
            s = Sample(ts, False, None, None, f"error:{exc.__class__.__name__}")
        with self._lock:
            row.samples.append(s)
            row.total_sent += 1
            row.ever_ok = row.ever_ok or s.ok

    def apply_timing(self) -> None:
        with self._lock:
            for r in self._rows.values():
                if r.engine:
                    r.engine.cfg.interval_s = self.interval_fn()
                    r.engine.cfg.timeout_ms = self.timeout_fn()

    # ------------------------------------------------------------------ views
    def views(self, main: PathSnapshot) -> List[RowView]:
        """The main path followed by every other destination, with shared hops filled in from the main path."""
        main_hops = [h for h in main.hops if h.ttl >= 1]
        tgt = next((h for h in main_hops if h.is_target), None)
        out = [RowView(ROW_MAIN, main.target, display_name(main.target), main.target, ORIGIN_MAIN, traced=True,
                       hops=main_hops, target=tgt, shared=len(main_hops),
                       local=classify_ip(main.target) in LOCAL_CATEGORIES)]
        by_ttl = {h.ttl: h for h in main_hops}
        with self._lock:
            many = Counter(s.program.lower() for s in (r.spec for r in self._rows.values()) if s.program)
            for r in self._rows.values():
                s = r.spec
                name = s.name                # a program with several servers: say which one
                if s.label and not s.renamed and many[s.program.lower()] > 1:
                    name = f"{name} ({s.label})"
                v = RowView(s.id, s.host, name, r.ip, s.origin, s.traced, s.auto_traced, s.paused,
                            bool(r.ip) and classify_ip(r.ip) in LOCAL_CATEGORIES, s.program, list(s.ports),
                            error=r.error, label="" if s.renamed else s.label, what=s.what, keep=s.keep,
                            closed_ts=s.closed_ts, exited=s.exited)
                if s.traced and r.snap is not None and r.snap.target == r.ip:
                    hops = [h for h in r.snap.hops if h.ttl >= 1]
                    r.shared = shared_prefix(main_hops, hops)
                    v.shared = r.shared
                    v.hops = [by_ttl[h.ttl] if h.ttl <= r.shared and h.ttl in by_ttl else h for h in hops]
                    v.target = next((h for h in hops if h.is_target), None)
                if v.target is None:
                    v.target = HopView(ttl=0, ip=r.ip or s.host, segment=SEG_INTERNET, is_target=True,
                                       samples=list(r.samples), ever_ok=r.ever_ok, total_sent=r.total_sent)
                v.target.paused = s.paused
                for h in [h for h in v.hops if h.ttl > v.shared] + [v.target]:
                    h.closed, h.judge_from = v.closed, s.reopened_ts
                out.append(v)
        return out


def trunk_length(rows: List[RowView], handoff_ttl: Optional[int] = None) -> int:
    """How many leading hops to draw once. With several traced paths: what all of them share. With one: the hops up
    to the provider's hand-off (or the first internet hop), because nothing is known yet about where others branch."""
    if not rows or not rows[0].hops:
        return 0
    main = rows[0].hops
    routers = [h for h in main if not h.is_target]
    if not routers:
        return 0
    others = [r.shared for r in rows[1:] if r.mapped and not r.local and not r.closed and r.shared >= 1]
    if others:
        return min(min(others), routers[-1].ttl)
    if handoff_ttl:
        return min(handoff_ttl, routers[-1].ttl)
    first_net = next((h.ttl for h in routers if h.segment == SEG_INTERNET and h.ip), routers[-1].ttl)
    return first_net


def find_handoff(hops: List[HopView]) -> Optional[int]:
    """The first hop owned by a network other than your provider's. Needs the owners (ASN) of the hops."""
    isp = None
    for h in hops:
        if h.ttl < 1 or not h.asn or h.is_target:
            continue
        if isp is None:
            isp = h.asn
        elif h.asn != isp:
            return h.ttl
    return None
