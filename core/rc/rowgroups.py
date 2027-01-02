"""The order and grouping of the destination rows, the same in every view (Qt-free).

Rows of one program stand together under a heading. Rows that have been closed for a while are folded into one line per
program, which opens on a click. Rows the user pinned or whose hops the user asked for are never folded.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Collection, Dict, List, Optional

from core.rc.model import ORIGIN_DNS, ROW_MAIN, RowView
from core.rc.names import program_title

FOLD_S = 600.0              # a closed row is folded away after this long
GROUP, ROW, FOLD = "group", "row", "fold"


@dataclass
class Line:
    kind: str
    key: str = ""                         # fold lines: what opening this one is remembered as
    row: Optional[RowView] = None
    text: str = ""
    note: str = ""
    grouped: bool = False                 # rows: stands under a heading, so the program need not be named again
    opened: bool = False


def program_key(program: str) -> str:
    p = program.strip().lower()
    return p[:-4] if p.endswith(".exe") else p


def fold_key(program: str) -> str:
    return f"{FOLD}|{program_key(program)}"


def ago(seconds: float) -> str:
    m = int(max(0.0, seconds) // 60)
    if m < 1:
        return "just now"
    return f"{m} min ago" if m < 60 else f"{m // 60} h {m % 60} min ago" if m % 60 else f"{m // 60} h ago"


def closed_text(row: RowView, now: float) -> str:
    return f"closed {ago(now - row.closed_ts)}"


def not_running(program: str) -> str:
    return f"{program_title(program)} isn't running"


def stale(row: RowView) -> bool:
    """Closed, and the user did not ask to keep it in view by pinning it or showing its hops."""
    return row.closed and not row.keep and not (row.traced and not row.auto_traced)


def foldable(row: RowView, now: float) -> bool:
    return stale(row) and now - row.closed_ts > FOLD_S


def short_name(row: RowView, grouped: bool) -> str:
    return row.label or row.name if grouped else row.name


def _rank(row: RowView) -> tuple:
    return row.id != ROW_MAIN, not row.traced, row.origin == ORIGIN_DNS


def arrange(rows: List[RowView], now: float, opened: Collection[str] = (), hide: bool = False) -> List[Line]:
    """What to show from top to bottom: single rows, then the programs with a heading (nothing else may follow under a
    heading it does not belong to). A row keeps its place in its group when it closes. `hide` leaves stale rows out."""
    blocks: Dict[str, List[RowView]] = {}
    for r in rows:
        blocks.setdefault("p:" + program_key(r.program) if r.program else r.id, []).append(r)
    out: List[Line] = []

    def headed(block: List[RowView]) -> bool:
        return bool(block[0].program) and (len(block) > 1 or any(foldable(r, now) for r in block))

    for block in sorted(blocks.values(), key=lambda b: (headed(b), min(_rank(r) for r in b))):
        block = sorted(block, key=_rank)
        program = block[0].program
        old = [r for r in block if foldable(r, now)]
        shown = [r for r in block if r not in old and not (hide and stale(r))]
        head = headed(block)
        if hide:
            old = []
            if not shown:
                continue
        if head:
            n, c = sum(1 for r in block if not r.closed), sum(1 for r in block if r.closed)
            if all(r.exited for r in block):
                out.append(Line(GROUP, text=not_running(program)))
            else:
                out.append(Line(GROUP, text=program_title(program), note=f"{n} open" + (f", {c} closed" if c else "")
                                + (" (hidden)" if len(shown) < len(block) and hide else "")))
        out += [Line(ROW, row=r, grouped=head) for r in shown]
        if old:
            key = fold_key(program)
            is_open = key in opened
            old.sort(key=lambda r: -r.closed_ts)
            out.append(Line(FOLD, key, row=old[0], text=f"{len(old)} closed", opened=is_open))
            if is_open:
                out += [Line(ROW, row=r, grouped=head) for r in old]
    return out
