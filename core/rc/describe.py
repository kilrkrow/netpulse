"""The facts the inspector and the detail panel show about an object (Qt-free)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from core.rc.actions import HOP, PC, ROW, SEGMENT, TRUNK, PathObject
from core.rc.ipclass import CAT_CGNAT, CAT_PRIVATE, classify_ip, lookup_allowed
from core.rc.model import (KIND_OUTAGE, ORIGIN_DNS, ORIGIN_MAIN, ORIGIN_PROGRAM, SEGMENT_NAMES, HopView, PathSnapshot,
                           Sample, Verdict)
from core.rc.outages import fmt_time
from core.rc.rowgroups import ago, not_running

COUNTRIES = {"US": "United States", "DE": "Germany", "NL": "Netherlands", "GB": "United Kingdom", "FR": "France",
             "CA": "Canada", "AU": "Australia", "JP": "Japan", "SG": "Singapore", "SE": "Sweden", "CH": "Switzerland",
             "IE": "Ireland", "BR": "Brazil", "IN": "India", "KR": "South Korea", "PL": "Poland", "ES": "Spain",
             "IT": "Italy", "FI": "Finland", "AT": "Austria", "BE": "Belgium", "DK": "Denmark", "NO": "Norway",
             "CZ": "Czechia", "HK": "Hong Kong", "TW": "Taiwan", "CN": "China", "MX": "Mexico", "ZA": "South Africa",
             "NZ": "New Zealand", "RO": "Romania", "RU": "Russia", "UA": "Ukraine", "TR": "Turkey"}


@dataclass
class Trace:
    """What the detail panel plots for an object."""

    title: str
    hop: Optional[HopView] = None          # whose samples the readouts come from
    segment: str = ""
    label: str = ""                        # name in the legend
    compare: Optional[HopView] = None
    compare_label: str = ""
    cut: bool = False
    other: List[Tuple[str, List[Sample]]] = field(default_factory=list)


def seg_title(snap: PathSnapshot, seg: str) -> str:
    return snap.segment_name(seg).title() if seg in SEGMENT_NAMES else "Unmapped"


def telling_hop(o: PathObject, v: Optional[Verdict]) -> Optional[HopView]:
    """The hop that speaks for a stretch: the one in trouble, else the furthest that answers."""
    for h in o.hops:
        if v is not None and v.ttl == h.ttl and v.kind in ("outage", "degraded"):
            return h
    answering = [h for h in o.hops if h.ever_ok]
    return answering[-1] if answering else (o.hops[-1] if o.hops else None)


def trace_of(o: PathObject, snap: PathSnapshot, v: Optional[Verdict]) -> Trace:
    main = snap.rows[0] if snap.rows else None
    gw = next((h for h in snap.hops if h.ttl == 1), None)
    if o.kind == PC:
        return Trace("THIS PC")
    if o.kind == ROW:
        r = o.row
        t = Trace(f"{r.name.upper()}   {r.ip or r.host}", r.target, "internet", r.name)
        if main is not None and r.id != main.id:
            t.compare, t.compare_label = main.target, main.name
        elif gw is not None and not gw.is_target:
            t.compare, t.compare_label = gw, "your router"
        t.cut = bool(r.cut_ttl is not None)
        return t
    if o.kind in (SEGMENT, TRUNK):
        h = telling_hop(o, v)
        if h is None:
            return Trace("SHARED TRUNK")
        span = f"HOPS {o.hops[0].ttl}-{o.hops[-1].ttl}" if len(o.hops) > 1 else f"HOP {o.hops[0].ttl}"
        name = "Shared trunk" if o.kind == TRUNK else seg_title(snap, h.segment)
        t = Trace(f"{name.upper()}   {span}", h, h.segment, name)
    else:
        h = o.hop
        name = o.row.name if h.is_target and o.row else f"Hop {h.ttl}"
        t = Trace(f"HOP {h.ttl}   {h.ip or 'NO ADDRESS'}   {seg_title(snap, h.segment).upper()}", h, h.segment, name)
    on_row = o.row is not None and main is not None and o.row.id != main.id and h.ttl > snap.trunk
    far = o.row.target if on_row else (main.target if main else None)
    if v is not None and v.cut_ttl is not None and gw is not None and h.ttl > 1:
        t.compare, t.compare_label = gw, "your gateway, still answering" if v.cut_ttl > 1 else "your gateway"
    elif far is not None and far is not h:
        t.compare, t.compare_label = far, (o.row.name if on_row else main.name)
    t.cut = v is not None and v.cut_ttl is not None and h.ttl > v.cut_ttl
    return t


def owner_line(ctl, h: HopView) -> str:
    name = ctl.owner_name(h.ip) if h.ip else ""
    return " ".join(x for x in (f"AS{h.asn} " if h.asn else "", name.rsplit(",", 1)[0].strip()) if x)


def _kind_of(ip: str) -> str:
    return {CAT_CGNAT: " (carrier-grade NAT)", CAT_PRIVATE: " (your network)"}.get(classify_ip(ip), "")


def inspector_title(o: PathObject, snap: PathSnapshot) -> str:
    if o.kind == PC:
        return "THIS PC"
    if o.kind == TRUNK:
        return "SHARED TRUNK"
    if o.kind == SEGMENT:
        h = next((x for x in o.hops if x.ip), o.hops[0])
        return f"{seg_title(snap, h.segment).upper()} SEGMENT"
    if o.kind == HOP:
        return f"HOP {o.hop.ttl}"
    return o.row.name.upper()


def facts_of(o: PathObject, snap: PathSnapshot, v: Optional[Verdict], ctl) -> List[Tuple[str, str]]:
    """Caption / value pairs. Owners come from the local cache only: looking at an object sends nothing."""
    out: List[Tuple[str, str]] = []
    if o.kind == PC:
        out = [("ADDRESS", (o.hop.ip if o.hop and o.hop.ip else "not known")), ("GATEWAY", snap.gateway_ip or "none"),
               ("DNS SERVERS", ", ".join(ctl.dns_list()) or "not known"),
               ("PUBLIC ADDRESS", ctl.public_ip or "not looked up yet")]
        return out
    if o.kind in (SEGMENT, TRUNK):
        first = next((h for h in o.hops if h.ip), None)
        last = next((h for h in reversed(o.hops) if h.ip), None)
        out.append(("FIRST HOP", f"{first.ip}{_kind_of(first.ip)}" if first else "no address"))
        if last is not None and last is not first:
            out.append(("LAST HOP", f"{last.ip}{_kind_of(last.ip)}"))
        if o.kind == SEGMENT:
            owners = [owner_line(ctl, h) for h in o.hops if h.ip]
            owner = next((x for x in owners if x), "") or seg_title(snap, (first or o.hops[0]).segment)
            out.append(("OWNER", owner))
        for h in o.hops:
            if not h.ever_ok and h.total_sent >= 8 and not h.paused:
                out.append((f"HOP {h.ttl}", "Ignores pings. That is normal and not a fault."))
        if v is not None and v.kind == KIND_OUTAGE and any(h.ttl == v.ttl for h in o.hops):
            bad = next(h for h in o.hops if h.ttl == v.ttl)
            good = next((s.ts for s in reversed(bad.samples) if s.ok), None)
            if good:
                out.append(("LAST GOOD", fmt_time(good)[11:]))
            if v.since_ts and v.disconnect:
                out.append(("OUTAGE LOG", f"Recording since {fmt_time(v.since_ts)[11:]}"))
        if o.kind == TRUNK:
            out.append(("SHARED BY", ", ".join(r.name for r in snap.rows if r.traced and not r.closed)))
        return out[:7]
    h = o.hop if o.kind == HOP else o.row.target
    ip = o.ip
    if o.kind == ROW and o.row.host not in (ip, o.row.name):
        out.append(("HOST", o.row.host))
    out.append(("ADDRESS", (ip + _kind_of(ip)) if ip else (o.row.error if o.kind == ROW and o.row.error
                                                          else "This hop does not say its address.")))
    if ip:
        rep = ctl.quick_facts(ip)
        owner = " ".join(x for x in (f"AS{rep.asn} " if rep.asn else "", rep.asn_name.rsplit(",", 1)[0].strip()) if x)
        if owner:
            out.append(("OWNER", owner))
        elif lookup_allowed(ip):
            out.append(("OWNER", "Not looked up yet. Press Full lookup."))
        if rep.country:
            out.append(("REGISTERED IN", COUNTRIES.get(rep.country.upper(), rep.country.upper())))
        if rep.rdns:
            out.append(("REVERSE DNS", rep.rdns))
    if o.kind == HOP:
        where = seg_title(snap, h.segment)
        out.append(("PART OF", where + (" (your label)" if h.label_source == "override" else "")))
        if h.ttl == snap.handoff_ttl:
            out.append(("HAND-OFF", "Your provider passes your traffic on to the internet here."))
        if h.paused:
            out.append(("PAUSED", "This hop is not being pinged."))
        elif not h.ever_ok and h.total_sent >= 8:
            out.append(("PINGS", "Ignored. That is normal for a router and not a fault."))
        return out
    r = o.row
    if r.origin == ORIGIN_PROGRAM and r.program:
        srv = ctl.programs.servers_of(r.program).get(r.host)
        n = srv.count if srv else 0
        text = r.program + (f", {n} connection{'s' if n != 1 else ''}" if n else "")
        if r.ports:
            text += ", " + ", ".join(r.ports[:3]) if ctl.settings.value.show_ports else " (ports hidden)"
        out.append(("PROGRAM", text))
        if r.closed:
            why = f"{not_running(r.program)}." if r.exited else "Not pinged until the program connects again."
            out.append(("CLOSED", f"{ago(snap.ts - r.closed_ts).capitalize()}. {why}"))
    elif r.origin == ORIGIN_DNS:
        out.append(("WATCHED", "By default: this PC asks it for every name."))
    elif r.origin == ORIGIN_MAIN:
        out.append(("ROLE", "Your connection is judged by this path. Change it in Settings."))
    if r.auto_traced:
        out.append(("TRACED", "Automatically, when it started having trouble"))
    elif r.traced:
        out.append(("TRACED", f"{len(r.hops)} hops, {r.shared} shared" if r.mapped and r.id != "main" else
                    f"{len(r.hops)} hops" if r.mapped else "Mapping the route..."))
    else:
        out.append(("MODE", "End-to-end ping only"))
    return out
