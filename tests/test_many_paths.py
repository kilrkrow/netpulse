"""Many destinations at once: shared trunk, cross-path verdict, rows, programs, trace text. No Qt, no network."""

import socket
import struct

import pytest

from core.rc import conns as C
from core.rc.actions import (HOP, PC, ROW, SEGMENT, TRUNK, VERBS, find_object, hop_key, pc_key, row_key, segment_key,
                             trunk_key, verbs_for)
from core.rc.conns import Conn, ConnSource, group_servers, same_program
from core.rc.crosspath import far_state, promotable
from core.rc.db import Database
from core.rc.describe import facts_of, inspector_title, trace_of
from core.rc.model import (KIND_DEGRADED, KIND_HEALTHY, KIND_OUTAGE, SEG_DISH, SEG_INTERNET, HopView,
                           PathSnapshot, Sample)
from core.rc.multipath import MAX_ROWS, MAX_TRACED, PathSet, find_handoff, shared_prefix
from core.rc.names import clean_host, program_title
from core.rc.progwatch import MAX_CLOSED, MAX_SERVERS, Limits, ProgramWatcher, server_label
from core.rc.rowgroups import FOLD_S, ago, arrange
from core.rc.settings import SettingsStore
from core.rc.sim import SIM_GAME, resolve_scenario
from core.rc.simple_text import road_state, road_text, simple_verdict
from core.rc.simrun import build_sim_controller
from core.rc.tracetext import format_trace, run_trace, trace_from_row
from core.rc.udptrace import STALE_S, UdpTable, parse_udp

GAME = f"row:{SIM_GAME}"


@pytest.fixture
def world(tmp_path):
    made = []

    def build(name):
        db = Database(str(tmp_path / f"{name}.db"))
        c = build_sim_controller(resolve_scenario(name), SettingsStore(str(tmp_path / f"{name}.json")), db, "test")
        made.append((c, db))
        return c
    yield build
    for c, db in made:
        c.stop()
        db.close()


# ---------------------------------------------------------------------------------------------- the verdict
def test_one_bad_server_is_not_your_connection(world):
    c = world("game-loss")
    v, s = c.verdict, c.snapshot
    assert v.kind == KIND_DEGRADED and v.row_id == GAME and v.confidence == "high"
    assert v.headline == "Ember Reach's server is losing packets. Your connection is fine."
    assert v.cut_ttl is None and not v.disconnect
    row = s.row(GAME)
    assert row.traced and row.auto_traced and row.fault_ttl == 7        # traced by itself when the trouble began
    assert s.trunk == 5 and s.handoff_ttl == 5
    assert all(r.cut_ttl is None for r in s.rows)
    quiet = [e for e in v.evidence if "files.example.net" in e.text]
    assert quiet and "not a fault" in quiet[0].text


def test_a_starlink_drop_cuts_everything_behind_it(world):
    c = world("starlink-drop")
    v, s = c.verdict, c.snapshot
    assert v.kind == KIND_OUTAGE and v.segment == SEG_DISH and v.ttl == v.cut_ttl == 2
    assert all(r.cut_ttl == 2 for r in s.rows if not r.local)
    assert any("greyed out" in e.text for e in v.evidence)
    assert not [r for r in s.rows if r.auto_traced], "a dead connection must not start traces"


def test_healthy_world(world):
    c = world("many-paths")
    assert c.verdict.kind == KIND_HEALTHY and c.verdict.cut_ttl is None
    assert promotable(c.snapshot, c.verdict) == []


def test_reports_are_ascii(world):
    for name in ("game-loss", "starlink-drop", "many-paths"):
        assert world(name).report_text().isascii()


# ---------------------------------------------------------------------------------------------- trunk
def hops(*ips, target=True):
    out = [HopView(ttl=i, ip=ip, segment=SEG_INTERNET) for i, ip in enumerate(ips, 1)]
    out[-1].is_target = target
    return out


def test_shared_prefix():
    a = hops("10.0.0.1", "100.64.0.1", None, "198.51.100.2", "1.1.1.1")
    assert shared_prefix(a, hops("10.0.0.1", "100.64.0.1", None, "198.51.100.2", "198.51.100.9", "8.8.8.8")) == 4
    assert shared_prefix(a, hops("10.0.0.1", "100.64.0.1", None, "198.51.100.7", "8.8.8.8")) == 2     # silence proves nothing
    assert shared_prefix(a, hops("10.9.9.9", "100.64.0.1", "8.8.8.8")) == 0
    assert shared_prefix(a, hops("10.0.0.1")) == 0                                                    # a target is no trunk


def test_handoff_is_the_first_change_of_owner():
    hs = hops("10.0.0.1", "100.64.0.1", "198.51.100.1", "203.0.113.1", "1.1.1.1")
    for h, asn in zip(hs, (None, 14593, 14593, 174, 13335)):
        h.asn = asn
    assert find_handoff(hs) == 4
    for h in hs:
        h.asn = None
    assert find_handoff(hs) is None


# ---------------------------------------------------------------------------------------------- rows
class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


def path_set(**kw):
    return PathSet(None, clock=Clock(), **kw)


def test_row_limits_and_duplicates():
    ps = path_set()
    a = ps.add("192.0.2.1")
    assert ps.add("192.0.2.1") is a and len(ps.specs()) == 1
    for i in range(2, MAX_ROWS + 1):
        assert ps.add(f"192.0.2.{i}")
    assert ps.add("198.51.100.1") is None
    ids = [s.id for s in ps.specs()]
    assert [ps.show_hops(i) for i in ids[:MAX_TRACED - 1]] == [""] * (MAX_TRACED - 1)       # the main path is the fifth
    assert "at most" in ps.show_hops(ids[MAX_TRACED])
    ps.hide_hops(ids[0])
    assert ps.show_hops(ids[MAX_TRACED]) == ""


def test_ipv6_rows_are_pinged_but_not_traced():
    ps = path_set()
    s = ps.add("2001:db8::1")
    assert "IPv4" in ps.show_hops(s.id) and not s.traced


def test_an_automatic_trace_is_not_saved_as_a_choice():
    ps = path_set()
    s = ps.add("192.0.2.1")
    ps.show_hops(s.id, auto=True)
    assert s.traced and s.to_settings()["traced"] is False


def test_rows_survive_a_restart(world):
    c = world("many-paths")
    c.paths.add("192.0.2.200", "Extra")
    c.save_rows()
    again = SettingsStore(c.settings.path)
    assert "192.0.2.200" in [r["host"] for r in again.value.rows]
    assert not [r for r in again.value.rows if r["host"] == SIM_GAME], "rows of a program come from the program"


# ---------------------------------------------------------------------------------------------- what was typed
@pytest.mark.parametrize("text,want", [
    ("  Example.COM ", "example.com"), ("https://example.com/a?b=1", "example.com"), ("example.com:443", "example.com"),
    ("1.1.1.1", "1.1.1.1"), ("1.1.1.1:53", "1.1.1.1"), ("[2001:db8::1]:443", "2001:db8::1"), ("2001:DB8::1", "2001:db8::1"),
    ("user@example.com", "example.com"), ("Ember Reach", None), ("1.2.3", None), ("999.1.1.1", None), ("-x.com", None),
    ("", None), ("a" * 300, None), ("exa mple.com", None)])
def test_clean_host(text, want):
    assert clean_host(text) == want


def test_program_names():
    assert program_title("EmberReach.exe") == "Ember Reach" and program_title("steam.exe") == "steam"
    assert same_program("EmberReach", "emberreach.EXE") and not same_program("a.exe", "b.exe")
    assert server_label("login.example.net") == "login" and server_label("ec2-203-0-113-5.compute.example") == ""


# ---------------------------------------------------------------------------------------------- program connections
def test_servers_are_grouped_by_address_and_local_ends_left_out():
    cs = [Conn(7, "203.0.113.5", 443, "TCP", 50000, 100.0), Conn(7, "203.0.113.5", 443, "TCP", 50001, 50.0),
          Conn(7, "127.0.0.1", 80, "TCP", 50002, 1.0), Conn(7, "0.0.0.0", 0, "TCP", 1, 1.0),
          Conn(7, "203.0.113.9", 27015, "UDP", 50003, 200.0)]
    out = group_servers(cs)
    assert [s.ip for s in out] == ["203.0.113.9", "203.0.113.5"]            # game traffic first
    assert out[1].count == 2 and out[1].opened_ts == 50.0 and out[1].ports == ["443 TCP"]


class FakeSource(ConnSource):
    def __init__(self):
        self.now = []
        super().__init__(tcp=lambda: list(self.now), procs=lambda: [(7, "Game.exe"), (8, "other.exe")], sockets=list, windows=set)


def test_only_the_chosen_programs_connections():
    src = FakeSource()
    src.now = [Conn(7, "203.0.113.5", 443, "TCP", 1, 1.0), Conn(8, "203.0.113.6", 443, "TCP", 1, 1.0)]
    assert [s.ip for s in src.servers("game")] == ["203.0.113.5"]
    assert src.servers("missing.exe") == [] and src.running("GAME.EXE") and not src.running("missing")


def watcher():
    ps, src = path_set(), FakeSource()
    return ps, src, ProgramWatcher(ps, src, clock=ps.clock, name_fn=lambda ip: "login.example.net")


def tcp(*ips, pid=7):
    return [Conn(pid, ip, 443, "TCP", 1, 1.0) for ip in ips]


def watched(ips=("203.0.113.5", "203.0.113.6")):
    ps, src, w = watcher()
    src.now = tcp(*ips)
    w.watch("Game.exe", src.servers("Game.exe"))
    return ps, src, w


def later(ps, w, seconds, step=2.0):
    end = ps.clock.t + seconds
    while ps.clock.t < end:
        ps.clock.t += step
        w.run_once()


MAIN = PathSnapshot(0.0, "1.1.1.1", [HopView(1, "192.168.1.1", "gateway"), HopView(2, "1.1.1.1", "internet", is_target=True)])


def views(ps):
    MAIN.ts = ps.clock.t
    return {v.host: v for v in ps.views(MAIN)[1:]}


def test_a_closed_connection_keeps_its_row_but_is_not_pinged():
    ps, src, w = watched()
    a, b = [ps.spec(w.row_id("Game.exe", f"203.0.113.{i}")) for i in (5, 6)]
    ps.run_once()
    src.now = tcp("203.0.113.6")
    later(ps, w, 8)
    assert a.closed_ts is None, "a program that reconnects right away does not flicker"
    t = ps.clock.t - 8
    later(ps, w, 6)
    assert a.closed_ts == t and b.closed_ts is None and not a.exited
    ps.run_once()
    v = views(ps)
    assert (v[a.host].target.total_sent, v[b.host].target.total_sent) == (1, 2)
    later(ps, w, 3600, 60)
    assert a.id in {s.id for s in ps.specs()}, "history is kept until the user or newer rows push it out"
    src.now = tcp("203.0.113.5", "203.0.113.6")
    w.run_once()
    assert a.closed_ts is None and ps.spec(a.id) is a and len(views(ps)[a.host].target.samples) == 1
    ps.run_once()
    assert len(views(ps)[a.host].target.samples) == 2


def test_names_stay_apart_when_rows_come_and_go():
    ps, src, w = watcher()
    w.name_fn = lambda ip: {"203.0.113.5": "login.example.net", "203.0.113.6": "login.example.org"}.get(ip, "")
    src.now = tcp("203.0.113.5")
    w.watch("Game.exe", src.servers("Game.exe"))
    assert views(ps)["203.0.113.5"].name == "Game", "one server needs no label"
    for i in range(6, 12):
        src.now = tcp(f"203.0.113.{i}")
        later(ps, w, 20)
    names = [v.name for v in views(ps).values()]
    assert names[:3] == ["Game (login)", "Game (login 203.0.113.6)", "Game (203.0.113.7)"] and len(set(names)) == 7
    ps.rename(w.row_id("Game.exe", "203.0.113.7"), "My match")
    assert views(ps)["203.0.113.7"].name == "My match"


def test_closing_the_program_closes_all_its_rows_at_once():
    ps, src, w = watched()
    src._procs = lambda: [(8, "other.exe")]
    ps.clock.t += 2
    w.run_once()
    assert all(v.closed and v.exited for v in views(ps).values())
    assert [(x.kind, x.text) for x in arrange(list(views(ps).values()), ps.clock.t)][0] == ("group", "Game isn't running")
    src._procs = lambda: []                                          # Windows gave no list: no conclusion
    w.run_once()
    src._procs, src.now = (lambda: [(9, "Game.exe")]), []
    ps.clock.t += 2
    w.run_once()
    assert all(v.closed and not v.exited for v in views(ps).values()), "started again, but not connected yet"
    src.now = tcp("203.0.113.5", pid=9)
    w.run_once()
    assert [v.closed for v in views(ps).values()] == [False, True]


def udp_world():
    ps, src, w = watcher()
    table = UdpTable(clock=ps.clock)
    src.udp = table
    ports = [(7, 50000)]
    src._sockets = lambda: list(ports)

    def hear():
        table.feed('{"pid": 7, "ip": "203.0.113.9", "port": 27015, "lport": 50000}')
    hear()
    w.watch("Game.exe", src.servers("Game.exe"))
    return ps, src, w, ports, hear, ps.spec(w.row_id("Game.exe", "203.0.113.9"))


def test_udp_counts_as_closed_after_a_minute_of_silence():
    ps, src, w, ports, hear, spec = udp_world()
    ports.clear()
    t = ps.clock.t
    later(ps, w, 58)
    assert spec.closed_ts is None
    later(ps, w, 6)
    assert spec.closed_ts == t


def test_a_quiet_spell_on_an_open_udp_port_does_not_flicker():
    ps, src, w, ports, hear, spec = udp_world()
    changes = []
    for _ in range(12):                                             # a packet every 150 s on a port that stays open
        later(ps, w, 150)
        changes.append(spec.closed_ts)
        hear()
    assert changes == [None] * 12
    ports.clear()                                                   # like DNS: a new port for every question
    shut = 0
    for _ in range(12):
        later(ps, w, 150)
        shut += spec.closed_ts is not None
        hear()
        w.run_once()
        assert spec.closed_ts is None
    assert shut <= 2, "each return makes NetPulse more patient"


def test_without_the_udp_helper_the_port_decides():
    ps, src, w, ports, hear, spec = udp_world()
    src.udp = None                                                  # the helper stopped: silence says nothing now
    later(ps, w, 900, 30)
    assert spec.closed_ts is None
    ports.clear()
    later(ps, w, 30)
    assert spec.closed_ts is not None


def test_closed_rows_leave_the_verdict_and_are_judged_afresh_when_they_return():
    ps, src, w = watched()
    bad = ps._rows[w.row_id("Game.exe", "203.0.113.5")]
    t = ps.clock.t
    for i in range(60):
        bad.samples.append(Sample(t - 60 + i, i < 40, 20.0 if i < 40 else None))
    bad.ever_ok, bad.total_sent = True, 60
    row = views(ps)["203.0.113.5"]
    assert far_state(row).bad
    src.now = tcp("203.0.113.6")
    later(ps, w, 20)
    row = views(ps)["203.0.113.5"]
    assert row.closed and far_state(row).a is None
    src.now = tcp("203.0.113.5", "203.0.113.6")
    w.run_once()
    row = views(ps)["203.0.113.5"]
    assert not row.closed and not far_state(row).bad and len(row.target.samples) == 60, "old losses are not news"


def test_closed_rows_give_way_but_pinned_and_traced_ones_stay():
    ps, src, w = watched(["203.0.113.1", "203.0.113.2", "203.0.113.3"])
    ps.set_keep(w.row_id("Game.exe", "203.0.113.1"), True)
    assert ps.show_hops(w.row_id("Game.exe", "203.0.113.2")) == ""
    for i in range(10, 50):
        src.now = tcp(f"203.0.113.{i}")
        later(ps, w, 20, 5)
    left = {s.host for s in ps.specs()}
    assert {"203.0.113.1", "203.0.113.2"} <= left and "203.0.113.3" not in left
    assert len(left) <= MAX_CLOSED + 4 and ps.traced_count() == 1, "a closed trace does not use up a place"
    assert ps.show_hops(w.row_id("Game.exe", "203.0.113.40")) != ""


def test_stale_rows_are_removed_when_the_user_wants_that():
    ps, src, w = watched([f"203.0.113.{i}" for i in range(1, 5)])
    w.limits_fn = lambda: Limits(tcp_s=30, remove_s=120)
    ps.set_keep(w.row_id("Game.exe", "203.0.113.1"), True)
    ps.show_hops(w.row_id("Game.exe", "203.0.113.2"))
    src.now = tcp("203.0.113.4")
    later(ps, w, 28)
    assert not any(s.closed_ts for s in ps.specs())
    later(ps, w, 80)
    assert len(ps.specs()) == 4
    later(ps, w, 20)
    assert {s.host[-1] for s in ps.specs()} == {"1", "2", "4"}, "pinned and traced rows stay"
    src.now = tcp("203.0.113.3", "203.0.113.4")
    w.run_once()
    assert ps.spec(w.row_id("Game.exe", "203.0.113.3")).closed_ts is None, "removed, not banned"


def test_hiding_stale_rows():
    ps, src, w = watched([f"203.0.113.{i}" for i in range(1, 4)])
    ps.set_keep(w.row_id("Game.exe", "203.0.113.1"), True)
    src.now = tcp("203.0.113.3")
    later(ps, w, 20)
    lines = arrange(ps.views(MAIN), ps.clock.t + FOLD_S, hide=True)
    assert [x.row.host[-1] for x in lines if x.kind == "row"][1:] == ["1", "3"] and lines[1].note.endswith("(hidden)")
    ps.set_keep(w.row_id("Game.exe", "203.0.113.1"), False)
    src.now = []
    later(ps, w, 20)
    assert len(arrange(ps.views(MAIN), ps.clock.t, hide=True)) == 1, "nothing left to head"


def test_old_closed_rows_fold_into_one_line():
    ps, src, w = watched([f"203.0.113.{i}" for i in range(1, 6)])
    ps.set_keep(w.row_id("Game.exe", "203.0.113.1"), True)
    src.now = tcp("203.0.113.5")
    later(ps, w, 60)
    rows = ps.views(MAIN)
    lines = arrange(rows, ps.clock.t)
    assert [x.kind for x in lines] == ["row", "group"] + ["row"] * 5 and lines[1].note == "1 open, 4 closed"
    now = ps.clock.t + FOLD_S
    lines = arrange(rows, now)
    assert [x.kind for x in lines] == ["row", "group", "row", "row", "fold"] and lines[-1].text == "3 closed"
    assert len(arrange(rows, now, {lines[-1].key})) == 8
    assert [ago(s) for s in (5, 120, 3600, 7500)] == ["just now", "2 min ago", "1 h ago", "2 h 5 min ago"]


def test_a_removed_server_stays_away_and_unticked_ones_are_never_added():
    ps, src, w = watcher()
    src.now = [Conn(7, f"203.0.113.{i}", 443, "TCP", 1, 1.0) for i in (5, 6, 7)]
    found = src.servers("Game.exe")
    w.watch("Game.exe", found[:2], skip=["203.0.113.7"])
    w.run_once()
    assert len(ps.specs()) == 2
    ps.remove(w.row_id("Game.exe", "203.0.113.6"))
    w.skip("Game.exe", "203.0.113.6")
    w.run_once()
    assert [s.host for s in ps.specs()] == ["203.0.113.5"]
    saved = w.to_settings()
    assert saved == [{"program": "Game.exe", "skip": ["203.0.113.6", "203.0.113.7"]}]
    w.forget("game")
    assert ps.specs() == [] and w.programs() == []


def test_a_program_is_kept_to_a_dozen_rows():
    ps, src, w = watcher()
    src.now = [Conn(7, f"203.0.113.{i}", 443, "TCP", 1, 1.0) for i in range(1, 40)]
    w.watch("Game.exe", src.servers("Game.exe"))
    assert len(ps.specs()) == MAX_SERVERS


def test_without_keep_watching_nothing_new_is_added():
    ps, src, w = watcher()
    src.now = [Conn(7, "203.0.113.5", 443, "TCP", 1, 1.0)]
    w.watch("Game.exe", src.servers("Game.exe"), keep=False)
    src.now.append(Conn(7, "203.0.113.6", 443, "TCP", 1, 1.0))
    w.run_once()
    assert [s.host for s in ps.specs()] == ["203.0.113.5"] and w.to_settings() == []


# ---------------------------------------------------------------------------------------------- UDP events
def udp_event(pid, dst, src, dport, sport, fam=socket.AF_INET):
    return struct.pack("<II", pid, 100) + socket.inet_pton(fam, dst) + socket.inet_pton(fam, src) \
        + struct.pack(">HH", dport, sport) + b"\0" * 8


def test_udp_events_name_the_remote_end():
    def local(ip):
        return ip in ("192.168.1.20", "2001:db8::20")
    want = (42, "203.0.113.50", 27015, 50200)
    assert parse_udp(42, udp_event(42, "203.0.113.50", "192.168.1.20", 27015, 50200), local) == want
    assert parse_udp(43, udp_event(42, "192.168.1.20", "203.0.113.50", 50200, 27015), local) == want
    assert parse_udp(58, udp_event(9, "2001:db8:1::5", "2001:db8::20", 3478, 4000, socket.AF_INET6), local) == \
        (9, "2001:db8:1::5", 3478, 4000)
    assert parse_udp(42, udp_event(42, "239.255.255.250", "192.168.1.20", 1900, 5), local) is None      # multicast
    assert parse_udp(42, b"\0" * 10, local) is None and parse_udp(10, b"\0" * 64, local) is None


def test_udp_table_ignores_rubbish_and_forgets():
    clk = Clock()
    t = UdpTable(clk)
    t.feed('{"pid": 7, "ip": "203.0.113.50", "port": 27015, "lport": 50200}')
    for bad in ("", "{", "[]", "{}", '{"ready": true}', '{"pid": "x", "ip": 1, "port": 2, "lport": 3}',
                '{"pid": 1, "ip": "not an address", "port": 2, "lport": 3}'):
        t.feed(bad)
    assert [(c.ip, c.port, c.proto) for c in t.conns()] == [("203.0.113.50", 27015, "UDP")]
    clk.t += STALE_S + 1
    assert t.conns() == []


def test_the_tcp_table_reader_matches_this_system():
    """On Windows a real connection of this process must be found; elsewhere the table is empty, never an error."""
    import os
    import sys
    srv = socket.create_server(("127.0.0.1", 0))
    cli = socket.create_connection(srv.getsockname())
    try:
        found = C.tcp_connections()
        procs = {p[0]: p[1] for p in C.processes()}
        if sys.platform != "win32":
            assert found == []
            return
        port = srv.getsockname()[1]
        mine = [c for c in found if c.pid == os.getpid() and c.port == port and c.ip == "127.0.0.1"]
        assert mine and mine[0].local_port == cli.getsockname()[1] and mine[0].proto == "TCP"
        import time
        assert abs(mine[0].opened_ts - time.time()) < 60
        assert procs[os.getpid()].lower().startswith("py")
        assert any(p.servers >= 0 for p in ConnSource().overview())
    finally:
        cli.close()
        srv.close()


# ---------------------------------------------------------------------------------------------- traceroute text
def test_trace_text_looks_like_tracert(world):
    c = world("game-loss")
    text = format_trace(trace_from_row(c.snapshot.row(GAME), "fra-07.match.example.net"))
    lines = text.splitlines()
    assert lines[0] == f"Tracing route to fra-07.match.example.net [{SIM_GAME}]"
    assert lines[1] == "over a maximum of 30 hops:"
    assert len([x for x in lines if x[:3].strip().isdigit()]) == 8
    assert any(x.endswith("Request timed out.") for x in lines)
    assert trace_from_row(c.snapshot.row("row:192.0.2.24")) is None


def test_a_fresh_trace(world):
    c = world("game-loss")
    seen = []
    t = run_trace(c.engine.prober, SIM_GAME, SIM_GAME, lambda x: seen.append(len(x.hops)))
    assert t.complete and t.hops[-1].ip == SIM_GAME and seen == list(range(1, len(t.hops) + 1))
    assert len(t.hops) == 8 and t.hops[2].ip is None
    dead = run_trace(c.engine.prober, "192.0.2.80", "192.0.2.80")
    assert not dead.complete and "may ignore pings" in dead.note


# ---------------------------------------------------------------------------------------------- what can be clicked
def test_every_kind_of_object_has_actions_and_facts(world):
    c = world("game-loss")
    s, v = c.snapshot, c.verdict
    for key, kind in ((pc_key(), PC), (trunk_key(), TRUNK), (row_key(GAME), ROW), (hop_key(GAME, 7), HOP),
                      (segment_key(GAME, 2, 4), SEGMENT)):
        o = find_object(key, s)
        assert o.kind == kind and verbs_for(o), key
        assert inspector_title(o, s).isascii()
        assert all(a.isascii() and b.isascii() for a, b in facts_of(o, s, v, c)), key
        assert trace_of(o, s, v).title
    for gone in ("row|nope", "hop|nope|3", f"hop|{GAME}|99", f"hop|{GAME}|x", "", "what|ever"):
        assert find_object(gone, s) is None, gone


def test_verbs_have_unique_ids_and_both_wordings():
    assert len({x.id for x in VERBS}) == len(VERBS)
    assert all(x.simple and x.simple.isascii() for x in VERBS)


# ---------------------------------------------------------------------------------------------- simple wording
NERDY = ("packet", "ttl ", "icmp", "latency", "jitter", "hop ", "probe")


@pytest.mark.parametrize("name", ["game-loss", "starlink-drop", "many-paths", "gateway-outage", "internet-outage",
                                  "loss", "latency", "cant-tell", "measuring"])
def test_simple_words_stay_simple(world, name):
    c = world(name)
    s, v = c.snapshot, c.verdict
    texts = list(simple_verdict(v, s))
    for r in s.rows:
        texts += list(road_text(find_object(row_key(r.id), s), s, v)) + [road_state(r)[0]]
    for t in texts:
        assert t and t.isascii()
        assert not [w for w in NERDY if w in t.lower()], t



def test_the_list_puts_open_windows_first_and_then_whoever_talks():
    src = ConnSource(tcp=lambda: [Conn(8, "203.0.113.5", 443), Conn(8, "127.0.0.1", 80)],
                     procs=lambda: [(4, "System", 0), (6, "aaa.exe", 1), (7, "Crimson Desert.exe", 9), (8, "steam.exe", 1)],
                     sockets=list, windows=lambda: {7})
    assert [(p.name, p.window, p.servers) for p in src.overview()] == [
        ("Crimson Desert.exe", True, 0), ("steam.exe", False, 1), ("aaa.exe", False, 0)]


def test_an_empty_list_is_explained():
    procs = [(7, "Crimson Desert.exe", 9), (9, "steam.exe", 2), (2, "explorer.exe", 1), (11, "helper.exe", 7)]
    tcp = [Conn(9, "203.0.113.5", 443), Conn(9, "203.0.113.6", 443), Conn(2, "203.0.113.7", 443), Conn(7, "127.0.0.1", 9)]
    src = ConnSource(lambda: tcp, lambda: procs, None, lambda: [(7, 5000), (7, 5001), (9, 1)], set)
    look = src.look("crimson desert")
    assert look.running and look.servers == [] and look.local == 1 and look.udp_ports == 2
    assert look.related == [("steam.exe", "parent", 2)]
    assert src.look("steam").related == []                                # it has servers of its own
    assert not src.look("nope").running
    assert C.squash("Crimson Desert.exe") == C.squash("crimsondesert") == "crimsondesert"
