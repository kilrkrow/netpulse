"""The simple view's words (Qt-free). Roads are paths, cars are pings, the garage is the router, the sky bridge is the
satellite link. Everything here is derived from the same verdict the technical view shows; nothing is judged again."""

from __future__ import annotations

from typing import List, Optional, Tuple

from core.rc.actions import HOP, PC, ROW, SEGMENT, TRUNK, PathObject
from core.rc.crosspath import RowState, far_state
from core.rc.model import (KIND_DEGRADED, KIND_HEALTHY, KIND_MEASURING, KIND_OUTAGE, ORIGIN_PROGRAM, SEG_DISH,
                           SEG_GATEWAY, SEG_PC, PathSnapshot, RowView, Verdict)
from core.rc.verdict import STATE_DOWN, STATE_LOSSY, STATE_MEASURING, STATE_SILENT

CLEAR, LOSSY, SLOW, CLOSED, MUTE, CUT, PAUSED, WAITING, UNUSED = ("clear", "lossy", "slow", "closed", "mute", "cut", "paused",
                                                                 "waiting", "unused")


def one_in(loss_pct: float) -> str:
    """'1 in 6', or '9 in 10' when most are lost."""
    if loss_pct >= 50:
        return f"{max(5, min(9, round(loss_pct / 10)))} in 10"
    return f"1 in {max(2, round(100.0 / max(loss_pct, 1.0)))}"


def road_state(row: RowView) -> Tuple[str, str]:
    """(state, the few words under its building)."""
    if row.closed:
        return UNUSED, "program not running" if row.exited else "not in use now"
    if row.paused:
        return PAUSED, "paused"
    if row.cut_ttl is not None and not row.local:
        return CUT, "cannot be reached now"
    st: RowState = far_state(row)
    if st.a is None or st.state == STATE_MEASURING:
        return WAITING, "first cars on their way"
    if st.state == STATE_SILENT:
        return MUTE, "will not say, still open"
    if st.state == STATE_DOWN:
        return CLOSED, "no cars arrive"
    if st.state == STATE_LOSSY:
        return LOSSY, f"{one_in(st.a.stats.loss_pct)} cars lost"
    if st.slow:
        return SLOW, "slow traffic"
    return CLEAR, "clear"


def has_bridge(snap: PathSnapshot) -> bool:
    return any(h.segment == SEG_DISH and h.ip for h in snap.hops)


def provider(snap: PathSnapshot) -> str:
    return snap.segment_labels.get(SEG_DISH, "").title()


def _place(snap: PathSnapshot, seg: Optional[str]) -> str:
    if seg == SEG_PC:
        return "your own driveway"
    if seg == SEG_GATEWAY:
        return "your garage"
    if seg == SEG_DISH:
        return "the sky bridge"
    return "the freeway"


def simple_verdict(v: Verdict, snap: PathSnapshot) -> Tuple[str, str]:
    """(headline, explanation) in the words of the city."""
    if v.kind == KIND_MEASURING:
        return "Sending out the first cars...", "NetPulse needs a few seconds to see which roads are open."
    row = snap.row(v.row_id) if v.row_id else None
    if row is not None:
        state, _ = road_state(row)
        st = far_state(row)
        others = sum(1 for r in snap.rows[1:] if r.id != row.id and far_state(r).bad)
        place = row.name.split(" (")[0]
        whose = "the company that runs it" if row.origin != ORIGIN_PROGRAM else "the company behind that program"
        if row.local:
            return (f"{place} is in trouble, and it is inside your own home.",
                    "The roads outside are clear. The trouble is between this PC and that device.")
        tail = f"They get lost on the last stretch, which {whose} looks after. There is nothing to fix at home."
        if state == CLOSED:
            head = f"The road to {place} is closed. Your own roads are clear."
            text = f"None of the cars you send there arrive. {tail}"
        elif state == SLOW:
            head = f"Traffic to {place} is slow. Your own roads are clear."
            text = "Cars arrive, but they take much longer than usual. The jam is past your own roads. " \
                   "There is nothing to fix at home."
        else:
            head = f"The road near {place} is dropping cars. Your own roads are clear."
            text = f"About {one_in(st.a.stats.loss_pct if st.a else 20)} of the cars you send there never arrive. {tail}"
        if others:
            text += f" {others} more road{'s have' if others > 1 else ' has'} trouble too."
        return head, text
    if v.kind == KIND_HEALTHY:
        return "All roads are clear.", "Every car you send arrives, and quickly."
    place = _place(snap, v.segment)
    if v.kind == KIND_OUTAGE:
        if v.segment == SEG_PC or v.ttl == 0:
            return ("This PC has no road out.", "Check the network cable or the Wi-Fi on this PC.")
        if v.segment == SEG_GATEWAY:
            return ("Your garage is not answering, so no car can leave.",
                    "The garage is your router. Check that it has power, then the cable or Wi-Fi between it and this PC.")
        if v.segment == SEG_DISH:
            who = provider(snap)
            return ("The sky bridge is closed. Your garage is fine.",
                    f"Cars reach your garage but cannot cross{' to ' + who if who else ''}. Look at the dish: is something "
                    "in its way, does it have power? If both are fine, wait: the bridge itself is out.")
        return ("The freeway is closed past your provider.",
                "Your garage and the way out of town are fine. The trouble is further out, so waiting is all you can do. "
                "If it lasts, tell your provider.")
    if v.kind == KIND_DEGRADED:
        slow = "slow" in v.headline.lower() or "latency" in (v.rule or "")
        verb = "has a traffic jam" if slow else "is dropping cars"
        fix = {SEG_GATEWAY: "Move closer to the router, or use a cable, and see if it clears.",
               SEG_DISH: "Look at the dish: something may be in its way, or the weather is heavy."}.get(
            v.segment, "It is past your own roads, so there is little to do at home. Tell your provider if it lasts.")
        return f"{place[0].upper() + place[1:]} {verb}.", f"Every trip goes that way, so all of them feel it. {fix}"
    return ("Cars are not coming back, and it is hard to say where they stop.",
            "Too few signposts answer to point at one road. Restart the router first; if that does not help, ask your "
            "provider.")


def road_text(o: Optional[PathObject], snap: PathSnapshot, v: Verdict) -> Tuple[str, str]:
    """Title and a sentence or two about the thing that was clicked."""
    if o is None:
        return "YOUR CITY", "Click a building or a place to hear about the road there."
    bridge = has_bridge(snap)
    way = "cross the sky bridge and join the freeway" if bridge else "and join the freeway"
    if o.kind == PC:
        return "YOUR HOUSE", "This is your PC. Every car starts here, and comes back here with its answer."
    if o.kind == ROW or (o.kind == HOP and o.hop.is_target):
        row = o.row
        state, _ = road_state(row)
        t = f"ROAD TO {row.name.upper()}"
        start = f"Your cars leave home, {way} without trouble. " if v.cut_ttl is None and (
            v.row_id or v.kind == KIND_HEALTHY) else ""
        start = start.replace("home, and", "home and")
        if state == CLEAR:
            return t, start + "They all arrive."
        if state == LOSSY:
            feel = " In a game or a call that feels like stutter or rubber-banding." if row.program else ""
            return t, start + f"At the {row.name} exit some of them vanish.{feel}"
        if state == CLOSED:
            return t, start + "Nothing gets through on the last stretch."
        if state == SLOW:
            return t, start + "They arrive late: the last stretch is jammed."
        if state == MUTE:
            return t, "This place never says whether a car arrived. That is its choice, not a fault: the road is most likely open."
        if state == CUT:
            return t, "Nobody can tell right now. The road is closed earlier on, so no car gets that far."
        if state == UNUSED:
            return t, "Nobody drives there right now, so NetPulse sends no cars either. It starts again by itself."
        if state == PAUSED:
            return t, "You asked NetPulse not to send cars here."
        return t, "The first cars are on their way."
    h = o.hop
    seg = next((x.segment for x in o.hops if x.ip), h.segment if h else "")
    here = v.ttl is not None and any(x.ttl == v.ttl for x in o.hops) and v.row_id is None \
        and v.kind in (KIND_OUTAGE, KIND_DEGRADED)
    if o.kind == TRUNK:
        return "ROADS EVERYONE SHARES", "Every trip starts on these roads. Trouble here hits every place at once."
    bad = " This is where the trouble starts." if here else ""
    if seg == SEG_GATEWAY:
        return "GARAGE", "This is your router. Every car has to pass through it to leave home." + bad
    if seg == SEG_DISH:
        who = provider(snap)
        return "SKY BRIDGE", (f"This is the satellite link{' of ' + who if who else ''}: cars ride a cable car over to the "
                              "freeway." + bad)
    return "SIGNPOST", "One of the crossings on the way. Some never answer, but they still point the way." + bad


def simple_buttons(o: Optional[PathObject]) -> List[str]:
    """The few verbs worth a button here. All others stay in the right-click menu."""
    if o is None:
        return []
    if o.kind == ROW:
        return ["lookup_host", "alert", "copy_trace"]
    return {PC: ["local", "public"], SEGMENT: ["who_runs"], TRUNK: ["who_runs"], HOP: ["lookup_hop"]}.get(o.kind, [])
