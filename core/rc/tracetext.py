"""Traceroute, folded into the path (Qt-free): a one-shot trace, and any path as the text a support desk expects."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from core.rc.model import RowView
from core.rc.probe import Prober

TRIES = 3
MAX_HOPS = 30


@dataclass
class TraceHop:
    ttl: int
    rtts: List[Optional[float]] = field(default_factory=list)      # one per try, None = no answer
    ip: Optional[str] = None
    reached: bool = False


@dataclass
class Trace:
    host: str
    ip: str
    hops: List[TraceHop] = field(default_factory=list)
    complete: bool = False
    note: str = ""


def _ms(v: Optional[float]) -> str:
    if v is None:
        return "    *   "
    return "   <1 ms" if v < 0.5 else f"{v:>5.0f} ms"


def format_trace(t: Trace) -> str:
    """Laid out like Windows tracert, so it can be pasted into a support ticket as is."""
    name = f"{t.host} [{t.ip}]" if t.host != t.ip else t.ip
    out = [f"Tracing route to {name}", f"over a maximum of {MAX_HOPS} hops:", ""]
    for h in t.hops:
        cols = (h.rtts + [None] * TRIES)[:TRIES]
        tail = h.ip or ""
        if all(c is None for c in cols):
            tail = "Request timed out."
        out.append(f"{h.ttl:>3} " + " ".join(_ms(c) for c in cols) + f"  {tail}".rstrip())
    out.append("")
    if t.note:
        out.append(t.note)
    elif t.complete:
        out.append("Trace complete.")
    return "\n".join(out).rstrip() + "\n"


def trace_from_row(row: RowView, host: str = "") -> Optional[Trace]:
    """The path already on screen as a trace: the last three probes of every hop. None for a ping-only row."""
    if not row.mapped:
        return None
    t = Trace(host or row.host, row.ip or row.host)
    for h in row.hops:
        last = h.samples[-TRIES:]
        hop = TraceHop(h.ttl, [s.rtt_ms if s.ok else None for s in last], h.ip, h.is_target)
        t.hops.append(hop)
    end = t.hops[-1]
    t.complete = end.reached and any(r is not None for r in end.rtts)
    if not t.complete:
        t.note = "The destination did not answer the last probes."
    return t


def run_trace(prober: Prober, host: str, ip: str, on_hop: Optional[Callable[[Trace], None]] = None,
              stop: Optional[threading.Event] = None, timeout_ms: int = 1000, max_hops: int = MAX_HOPS) -> Trace:
    """Discover the route again right now: three probes per hop, several hops at a time, reported in order."""
    t = Trace(host, ip)
    stop = stop or threading.Event()

    def probe(ttl: int) -> TraceHop:
        hop = TraceHop(ttl)
        for _ in range(TRIES):
            if stop.is_set():
                break
            try:
                r = prober.echo(ip, ttl, timeout_ms)
            except Exception:
                hop.rtts.append(None)
                continue
            hop.rtts.append(r.rtt_ms if r.ok else None)
            if r.ok and r.address:
                hop.ip = r.address
                hop.reached = hop.reached or r.reached
        return hop

    batch = 6
    with ThreadPoolExecutor(max_workers=batch, thread_name_prefix="np-trace") as ex:
        for first in range(1, max_hops + 1, batch):
            for hop in ex.map(probe, range(first, min(first + batch, max_hops + 1))):
                if stop.is_set():
                    t.note = "Trace stopped."
                    return t
                t.hops.append(hop)
                if on_hop:
                    on_hop(t)
                if hop.reached:
                    t.complete = True
                    return t
    while len(t.hops) > 1 and t.hops[-1].ip is None and t.hops[-2].ip is None:
        t.hops.pop()                     # a long tail of unanswered hops says no more than one does
    t.note = "The destination did not answer. It may ignore pings."
    return t
