"""The verdict across every path (Qt-free). The main path is judged by core/rc/verdict.py; this module compares it with
the other destinations:

  * trouble on hops everything shares       -> your side; the other paths confirm it
  * one destination in trouble, others fine -> that destination's side; your connection is fine
  * a destination that never answers pings  -> says nothing either way, never "down"

Rows on your own network (a router that is also the DNS server, say) prove nothing about the internet link, so they are
never used as evidence that the connection works.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import List, Optional

from core.rc.model import (CONF_HIGH, CONF_LOW, CONF_MEDIUM, KIND_DEGRADED, KIND_HEALTHY, KIND_MEASURING, KIND_OUTAGE,
                           KIND_UNKNOWN, ORIGIN_DNS, ORIGIN_MAIN, ORIGIN_PROGRAM, SEG_DISH, SEG_GATEWAY, SEG_INTERNET,
                           SEG_PC, STATUS_FAIL, STATUS_INFO, STATUS_OK, STATUS_WARN, Evidence, HopView, PathSnapshot,
                           RowView, Verdict)
from core.rc.verdict import (STATE_DOWN, STATE_LOSSY, STATE_MEASURING, STATE_OK, STATE_SILENT, HopAssessment,
                             VerdictConfig, VerdictEngine, assess_hop)

SOURCE = "paths"


@dataclass
class RowState:
    row: RowView
    a: Optional[HopAssessment]
    verdict: Optional[Verdict] = None       # traced rows: where on the path

    @property
    def state(self) -> str:
        if self.a is None or (self.a.state == STATE_DOWN and not self.a.hop.ever_ok):
            return STATE_SILENT             # never answered once: no information, not "down"
        return self.a.state

    @property
    def slow(self) -> bool:
        return bool(self.a and self.a.elevated and self.state == STATE_OK)

    @property
    def bad(self) -> bool:
        return self.state in (STATE_DOWN, STATE_LOSSY) or self.slow

    @property
    def good(self) -> bool:
        return self.state == STATE_OK and not self.slow and self.a.stats.consec_fail < 2


def far_state(row: RowView, cfg: Optional[VerdictConfig] = None) -> RowState:
    """How the far end of a row is doing, whatever is known about the hops."""
    if row.target is None or (row.paused and row.origin != ORIGIN_MAIN):
        return RowState(row, None)
    return RowState(row, assess_hop(row.target, cfg or VerdictConfig()))


def title(row: RowView) -> str:
    if row.origin != ORIGIN_PROGRAM:
        return row.name
    base, _, label = row.name.partition(" (")            # "Ember Reach (login)", when a program uses several servers
    return f"{base}'s server" + (f" ({label}" if label else "")


def _in_sentence(text: str) -> str:
    return "your" + text[4:] if text.startswith("Your ") else text


def _names(rows: List[RowView], limit: int = 4) -> str:
    n = [_in_sentence(r.name) for r in rows[:limit]]
    if len(rows) > limit:
        n.append(f"{len(rows) - limit} more")
    return n[0] if len(n) == 1 else ", ".join(n[:-1]) + " and " + n[-1]


def _where(hop: HopView) -> str:
    return f"hop {hop.ttl}" + (f" ({hop.ip})" if hop.ip else "")


def judge_rows(snap: PathSnapshot, engine: VerdictEngine) -> List[RowState]:
    """Assess every row besides the main one and record where its own trouble starts."""
    out = []
    for row in snap.rows[1:]:
        st = far_state(row, engine.cfg)
        if row.mapped and st.bad:
            sub = PathSnapshot(ts=snap.ts, target=row.ip or row.host,
                               hops=[h for h in snap.hops if h.ttl == 0] + row.hops, gateway_ip=snap.gateway_ip,
                               source_ip=snap.source_ip, mapped=True, segment_labels=snap.segment_labels)
            st.verdict = engine.evaluate(sub)
            row.fault_ttl = st.verdict.ttl
            if st.verdict.kind == KIND_OUTAGE and st.verdict.ttl is not None:
                row.cut_ttl = st.verdict.ttl
        out.append(st)
    return out


def _beyond_is_dead(snap: PathSnapshot, ttl: int, states: List[RowState], cfg: VerdictConfig) -> bool:
    """True when nothing past this hop answers on any path. One reply from further on means it is only a quiet router."""
    for h in snap.hops:
        if h.ttl > ttl and h.samples and not h.paused and h.stats(cfg.down_n).recv:
            return False
    for s in states:
        if s.row.local or s.row.paused or s.row.target is None:
            continue
        if s.row.target.samples and s.row.target.stats(cfg.down_n).recv:
            return False
        if any(h.ttl > ttl and h.samples and h.stats(cfg.down_n).recv for h in s.row.hops):
            return False
    return True


def _silent_note(states: List[RowState]) -> List[Evidence]:
    quiet = [s.row for s in states if s.state == STATE_SILENT and not s.row.paused and s.row.target is not None
             and s.row.target.total_sent >= 8]
    if not quiet:
        return []
    verb = "does" if len(quiet) == 1 else "do"
    says = "it says" if len(quiet) == 1 else "they say"
    return [Evidence(SOURCE, "silent-row", f"{_names(quiet)} {verb} not answer pings, so {says} nothing either way. "
                     "That is not a fault.", STATUS_INFO)]


def _trouble(st: RowState) -> str:
    if st.state == STATE_DOWN:
        return "stopped answering"
    if st.state == STATE_LOSSY:
        return "is losing packets"
    return "is answering slowly"


def _row_evidence(st: RowState) -> Evidence:
    a, row = st.a, st.row
    fault = next((h for h in row.hops if h.ttl == row.fault_ttl), None) if row.fault_ttl else None
    kind = "fail" if st.state == STATE_DOWN else "warn"
    if st.state == STATE_DOWN:
        text = f"{row.name} ({row.ip}): not answering. Last {a.stats.consec_fail} probes failed."
        if fault is not None and not fault.is_target:
            text = f"{row.name} {_where(fault)}: not answering, and nothing after it does either."
    elif st.state == STATE_LOSSY:
        text = f"{row.name} ({row.ip}): {a.stats.loss_pct:.0f}% of the last {a.stats.sent} probes lost."
        if fault is not None and not fault.is_target:
            text = (f"{row.name} {_where(fault)}: {fault.stats(a.stats.sent).loss_pct:.0f}% of the last {a.stats.sent} "
                    "probes lost, and the loss continues to the far end.")
    else:
        text = f"{row.name} ({row.ip}): slow, about {a.recent_median_ms:.0f} ms"
        text += f" (normally {a.baseline_ms:.0f} ms)." if a.baseline_ms is not None else "."
    return Evidence(SOURCE, "row-trouble", text, {"fail": STATUS_FAIL, "warn": STATUS_WARN}[kind], SEG_INTERNET,
                    row.fault_ttl, {"row": row.id})


def combine(snap: PathSnapshot, base: Verdict, engine: VerdictEngine) -> Verdict:
    """The verdict for everything on screen, from the main path's verdict and the other rows."""
    cfg = engine.cfg
    states = judge_rows(snap, engine)
    main = snap.rows[0] if snap.rows else None
    wide = [s for s in states if not s.row.local and s.state not in (STATE_SILENT, STATE_MEASURING)]
    good = [s for s in wide if s.good]
    bad = [s for s in states if s.bad]
    v = replace(base, evidence=list(base.evidence), compared=1 + len(wide))

    if main is not None:
        main.fault_ttl = base.ttl if base.kind in (KIND_OUTAGE, KIND_DEGRADED) else None
    if main is None or not snap.route_ok:
        if not snap.route_ok:
            v.cut_ttl = 0
        return v

    main_st = far_state(main, cfg)
    main_bad = base.kind in (KIND_OUTAGE, KIND_DEGRADED) or (base.kind == KIND_UNKNOWN and base.disconnect)

    # ---- the main path is in trouble
    if main_bad:
        on_trunk = base.ttl is not None and base.ttl <= snap.trunk
        if good and not (on_trunk and base.kind == KIND_DEGRADED and len(good) < len([s for s in wide if s.bad])):
            return _destination_only(snap, v, [RowState(main, main_st.a, base)] + [s for s in bad if not s.row.local],
                                     good, states, cfg)
        if base.kind == KIND_OUTAGE and base.ttl is not None and not _target_only(base, main) \
                and _beyond_is_dead(snap, base.ttl, states, cfg):
            v.cut_ttl = base.ttl
            for s in states:
                if not s.row.local:
                    s.row.cut_ttl = base.ttl
            main.cut_ttl = base.ttl
        bad_wide = [s for s in wide if s.bad]
        if bad_wide:
            n = 1 + len(bad_wide)
            what = "stopped answering" if base.kind == KIND_OUTAGE else "show the same trouble"
            v.confidence = CONF_HIGH if base.confidence != CONF_LOW else CONF_MEDIUM
            v.evidence.insert(min(1, len(v.evidence)), Evidence(
                SOURCE, "all-paths", f"{n} of {1 + len(wide)} paths that answer pings {what}, so the trouble is on the "
                "part they share.", STATUS_FAIL if base.kind == KIND_OUTAGE else STATUS_WARN))
        if v.cut_ttl is not None:
            v.evidence = [e for e in v.evidence if not (e.kind == "hop-state" and e.ttl and e.ttl > v.cut_ttl)]
            name = _place(snap, base)
            v.evidence.insert(min(2, len(v.evidence)), Evidence(
                SOURCE, "cut-off", f"Everything past {name} is greyed out: cut off by this break, not faulty itself.",
                STATUS_INFO))
        return v

    # ---- the main path is fine (or not judged yet)
    remote_bad = [s for s in bad if not s.row.local]
    if base.kind == KIND_HEALTHY and remote_bad:
        return _destination_only(snap, v, remote_bad, [RowState(main, main_st.a)] + good, states, cfg)
    if base.kind == KIND_HEALTHY and bad:                  # something on this network, e.g. the router's DNS service
        st = bad[0]
        v.kind, v.row_id, v.rule = KIND_DEGRADED, st.row.id, "local-row"
        v.headline = f"{st.row.name} {_trouble(st)}. Your internet connection is fine."
        v.explanation = (f"{st.row.ip} is on your own network, so the trouble is between this PC and that device. "
                         "Everything NetPulse watches on the internet answers normally.")
        v.confidence, v.since_ts, v.ttl, v.segment = CONF_MEDIUM, st.a.stats.first_fail_ts, None, None
        v.evidence.insert(0, _row_evidence(st))
        return v
    if base.kind == KIND_HEALTHY and wide:
        v.explanation = base.explanation + f" All {1 + len(wide)} destinations that answer pings are reachable."
    at = next((i for i, e in enumerate(v.evidence) if e.status == STATUS_OK), len(v.evidence))
    v.evidence[at:at] = _silent_note(states)
    return v


def _target_only(base: Verdict, main: RowView) -> bool:
    return main.target is not None and base.ttl == main.target.ttl


def _place(snap: PathSnapshot, v: Verdict) -> str:
    if v.segment == SEG_GATEWAY:
        return "your router"
    if v.segment == SEG_DISH:
        return snap.segment_name(SEG_DISH).title()
    return f"hop {v.ttl}"


def _destination_only(snap: PathSnapshot, v: Verdict, bad: List[RowState], good: List[RowState],
                      states: List[RowState], cfg: VerdictConfig) -> Verdict:
    """Others get through, so the trouble belongs to the destination(s), not to this connection."""
    order = {STATE_DOWN: 0, STATE_LOSSY: 1, STATE_OK: 2}
    bad = sorted([b for b in bad if b.a is not None], key=lambda s: order.get(s.state, 3))
    if not bad:
        return v
    st = bad[0]
    row = st.row
    v.kind, v.rule, v.row_id, v.disconnect = KIND_DEGRADED, "destination", row.id, False
    v.segment, v.ttl = SEG_INTERNET, row.fault_ttl
    v.cut_ttl = None
    v.since_ts = st.a.stats.first_fail_ts if st.state == STATE_DOWN else _loss_since(row.target)
    fault = next((h for h in row.hops if h.ttl == row.fault_ttl), None) if row.fault_ttl else None
    located = fault is not None and not fault.is_target and fault.ttl > snap.trunk
    if len(bad) == 1:
        v.headline = f"{title(row)} {_trouble(st)}. Your connection is fine."
    else:
        v.headline = f"{_names([b.row for b in bad], 3)} are in trouble. Your connection is fine."
    thing = {STATE_DOWN: "The break", STATE_LOSSY: "The loss"}.get(st.state, "The delay")
    if located:
        where = f"{thing} starts at hop {fault.ttl}, past the hops your paths share."
    elif row.mapped:
        where = f"{thing} only shows at the far end, past everything your paths share."
    else:
        where = f"{thing} is somewhere past the part your paths share."
    others = _names([g.row for g in good], 3)
    via = f"your router, {_isp(snap)} " if any(h.segment == SEG_DISH for h in snap.hops) else "your router and provider "
    v.explanation = (f"{where} {others[0].upper() + others[1:]} cross{'es' if len(good) == 1 else ''} {via}"
                     "without trouble, so there is nothing to fix on your side.")
    v.confidence = CONF_HIGH if len(good) >= 2 and (located or st.state == STATE_DOWN) else CONF_MEDIUM
    lines = [_row_evidence(b) for b in bad]
    if snap.trunk:
        span = "hop 1" if snap.trunk == 1 else f"hops 1 to {snap.trunk}"
        lines.append(Evidence(SOURCE, "trunk-ok", f"Shared trunk ({span}): no trouble. "
                              f"{_names([g.row for g in good], 5)} answer{'s' if len(good) == 1 else ''} normally.",
                              STATUS_OK))
    lines += _silent_note(states)
    v.evidence = lines + [e for e in v.evidence if e.status == STATUS_OK or e.kind == "hop-state"]
    return v


def _isp(snap: PathSnapshot) -> str:
    name = snap.segment_labels.get(SEG_DISH)
    return f"{name.title()} link and provider" if name else "dish and provider"


def _loss_since(h: Optional[HopView]) -> Optional[float]:
    """When the present stretch of loss began: the first lost probe after the last clean minute."""
    if h is None:
        return None
    start, last = None, None
    for s in h.samples:
        if s.ok:
            continue
        if last is None or s.ts - last > 60.0:
            start = s.ts
        last = s.ts
    return start


def promotable(states_snap: PathSnapshot, v: Verdict, cfg: Optional[VerdictConfig] = None) -> List[str]:
    """Ping-only rows that are failing on their own and deserve a look at their hops."""
    if v.rule != "destination" and v.kind != KIND_HEALTHY:
        return []                         # the whole connection is in trouble: tracing each row would add nothing
    return [r.id for r in states_snap.rows[1:]
            if not r.traced and not r.paused and not r.local and r.ip and far_state(r, cfg).bad]
