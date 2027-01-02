"""What can be done with each thing in the path (Qt-free).

Every visible thing is an object: this PC, a hop, a segment (a collapsed run of hops), a destination row, the shared trunk.
Its verbs are defined once, here, with a technical and a plain label. The right-click menu, the inspector buttons and the
simple view all read this list, so a view never has its own idea of what is possible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Optional

from core.rc.ipclass import lookup_allowed
from core.rc.model import ORIGIN_MAIN, SEG_DISH, HopView, PathSnapshot, RowView

PC, HOP, SEGMENT, ROW, TRUNK = "pc", "hop", "segment", "row", "trunk"


@dataclass
class PathObject:
    """One thing on screen. `key` is stable across snapshots, so a selection survives every update."""

    kind: str
    key: str
    row: Optional[RowView] = None
    hops: List[HopView] = field(default_factory=list)
    segment: str = ""
    expanded: bool = False

    @property
    def hop(self) -> Optional[HopView]:
        return self.hops[0] if self.hops else None

    @property
    def ip(self) -> Optional[str]:
        if self.kind == ROW and self.row is not None:
            return self.row.ip
        return self.hop.ip if self.kind in (HOP, PC) and self.hop else None


@dataclass(frozen=True)
class Verb:
    id: str
    label: Callable[[PathObject], str]
    simple: str                              # the same verb in the words of the simple view
    kinds: tuple
    when: Callable[[PathObject], bool] = lambda o: True        # shown at all
    enabled: Callable[[PathObject], bool] = lambda o: True
    hint: str = ""                           # quiet text at the right of the menu line
    group: int = 0                           # a separator goes between groups
    button: str = ""                         # short label in the inspector; empty = menu only


def _t(text: str) -> Callable[[PathObject], str]:
    return lambda o: text


def _router(o: PathObject) -> bool:
    return o.hop is not None and o.hop.ttl >= 1 and not o.hop.is_target


def _mine(o: PathObject) -> bool:
    return o.row is not None and o.row.origin != ORIGIN_MAIN


VERBS: List[Verb] = [
    # ---- this PC
    Verb("local", _t("Show local addresses and DNS"), "Show my home address", (PC,), button="Local addresses"),
    Verb("public", _t("Find my public address"), "What do others see?", (PC,), button="Find public address"),
    # ---- row
    Verb("toggle_hops", lambda o: "Hide hops" if o.row.traced else "Show hops", "Show every signpost on this road",
         (ROW,), enabled=lambda o: _mine(o) and (o.row.traced or not o.row.closed), button="Show hops"),
    Verb("lookup_host", _t("Look up host"), "Who looks after this road?", (ROW,), lambda o: bool(o.row.ip or o.row.host),
         hint="DNS, WHOIS", button="Full lookup"),
    Verb("connections", _t("Show connections and ports"), "What is talking to it?", (ROW,),
         lambda o: bool(o.row.program), button="Show ports"),
    Verb("trace", _t("Trace now"), "Check the whole route again", (ROW,), lambda o: bool(o.row.ip), hint="one-shot",
         group=1, button="Trace now"),
    Verb("copy_trace", _t("Copy as traceroute text"), "Copy details for support", (ROW,), lambda o: bool(o.row.ip),
         group=1, button="Copy as traceroute text"),
    Verb("export", _t("Export CSV"), "Save the measurements", (ROW,), group=1, button="Export CSV"),
    Verb("alert", lambda o: {ROW: "Alert me about this path", HOP: "Alert me about this hop"}.get(
         o.kind, "Alert me about this stretch"), "Tell me when it changes", (ROW, HOP, SEGMENT),
         lambda o: o.kind == ROW or any(h.ip and not h.is_target for h in o.hops), group=2,
         button="Alert me"),
    Verb("pause_row", lambda o: "Resume row" if o.row.paused else "Pause row", "Stop sending cars here", (ROW,),
         enabled=lambda o: _mine(o) and not o.row.closed, group=2, button="Pause row"),
    Verb("keep_row", lambda o: "Unpin" if o.row.keep else "Pin (keep it in view when closed)", "Always show this road",
         (ROW,), lambda o: bool(o.row.program), group=2),
    Verb("rename_row", _t("Rename"), "Give it another name", (ROW,), enabled=_mine, group=2),
    Verb("copy_address", _t("Copy address"), "Copy its address", (ROW, HOP), lambda o: bool(o.ip), group=2),
    Verb("remove_row", _t("Remove"), "Take it off the map", (ROW,), enabled=_mine, group=2),
    # ---- hop
    Verb("lookup_hop", _t("Full lookup"), "Who looks after this signpost?", (HOP,),
         lambda o: bool(o.ip) and lookup_allowed(o.ip), group=0, button="Full lookup"),
    Verb("pause_hop", lambda o: "Resume pinging" if o.hop.paused else "Pause pinging", "Stop asking this signpost",
         (HOP,), _router, hint="double-click", group=0, button="Pause pinging"),
    Verb("watch_hop", _t("Watch on its own row"), "Keep an eye on this signpost", (HOP,),
         lambda o: _router(o) and bool(o.ip), group=1, button="Watch on its own row"),
    Verb("label", _t("Label as"), "This is my...", (HOP,), _router, group=1),
    # ---- segment
    Verb("expand", lambda o: "Collapse hops" if o.expanded else "Expand hops", "Show every signpost", (SEGMENT,),
         button="Expand hops"),
    Verb("who_runs", _t("Who runs this stretch"), "Who looks after this road?", (SEGMENT, TRUNK),
         button="Who runs this stretch"),
    Verb("rename_segment", _t("Rename"), "Give it another name", (SEGMENT,), lambda o: o.segment == SEG_DISH,
         button="Rename"),
    # ---- trunk
    Verb("explain_trunk", _t("What is the shared trunk?"), "Why do all trips start the same way?", (TRUNK,),
         button="Explain"),
]


def verbs_for(obj: PathObject) -> List[Verb]:
    return sorted((v for v in VERBS if obj.kind in v.kinds and v.when(obj)), key=lambda v: v.group)


def verb(vid: str) -> Verb:
    return next(v for v in VERBS if v.id == vid)


def find_object(key: str, snap: PathSnapshot) -> Optional[PathObject]:
    """The object behind a key in this snapshot, or None when it is gone (a removed row, a shorter path)."""
    kind, _, rest = key.partition("|")
    if kind == PC:
        return PathObject(PC, key, hops=[h for h in snap.hops if h.ttl == 0])
    if kind == TRUNK:
        return PathObject(TRUNK, key, hops=[h for h in snap.hops if 1 <= h.ttl <= snap.trunk])
    rid, _, span = rest.partition("|")
    row = snap.row(rid)
    if row is None:
        return None
    if kind == ROW:
        return PathObject(ROW, key, row, row.hops)
    try:
        a, _, b = span.partition("-")
        lo, hi = int(a), int(b or a)
    except ValueError:
        return None
    hops = [h for h in row.hops if lo <= h.ttl <= hi]
    if not hops:
        return None
    return PathObject(kind, key, row, hops, hops[0].segment)


def pc_key() -> str:
    return PC + "|"


def trunk_key() -> str:
    return TRUNK + "|"


def row_key(rid: str) -> str:
    return f"{ROW}|{rid}"


def hop_key(rid: str, ttl: int) -> str:
    return f"{HOP}|{rid}|{ttl}"


def segment_key(rid: str, lo: int, hi: int) -> str:
    return f"{SEGMENT}|{rid}|{lo}-{hi}"
