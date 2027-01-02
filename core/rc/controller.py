"""Ties the probe engine, verdict engine, outage tracker, settings and IP research together (no Qt)."""

from __future__ import annotations

import threading
import time
from typing import Callable, List, Optional

from core.rc.crosspath import combine, promotable
from core.rc.db import Database
from core.rc.ipclass import lookup_allowed
from core.rc.ipinfo import IpReport, IpResearch
from core.rc.model import (ORIGIN_DNS, ORIGIN_USER, SEG_DISH, PathSnapshot, RowView, Verdict, owner_short_name)
from core.rc.multipath import PathSet, find_handoff, trunk_length
from core.rc.names import resolve, reverse_dns, system_dns_servers
from core.rc.outages import OutageStore, OutageTracker, build_report
from core.rc.progwatch import Limits, ProgramWatcher
from core.rc.probe import ProbeConfig, ProbeEngine, Prober
from core.rc.settings import SettingsStore
from core.rc.verdict import VerdictEngine


class RcController:
    def __init__(self, settings: SettingsStore, db: Database, prober: Prober, version: str,
                 clock: Callable[[], float] = time.time, route_fn=None, simulate: bool = False,
                 on_update: Optional[Callable[[PathSnapshot, Verdict], None]] = None,
                 on_outages_changed: Optional[Callable[[], None]] = None,
                 on_identified: Optional[Callable[[str], None]] = None,
                 http_get=None, resolve_fn=None, dns_fn: Optional[Callable[[], List[str]]] = None, facts=None):
        self.settings = settings
        self.db = db
        self.version = version
        self.clock = clock
        self.simulate = simulate
        self.on_update = on_update
        self.on_identified = on_identified
        s = settings.value
        cfg = ProbeConfig(target=s.target, interval_s=s.interval_s, dish_lan_ip=s.dish_lan_ip)
        self.facts = facts                   # simulated runs: (owners, reverse names) instead of real lookups
        self.dns_fn = dns_fn if dns_fn is not None else ((lambda: []) if simulate else system_dns_servers)
        self._dns_checked = 0.0
        self._dns_servers: List[str] = []
        self.public_ip = ""
        kwargs = {}
        if route_fn is not None:
            kwargs["route_fn"] = route_fn
        self.engine = ProbeEngine(prober, cfg, clock=clock,
                                  overrides_fn=lambda: self.settings.value.label_overrides,
                                  asn_fn=self._asn, paused_fn=lambda: self.settings.value.paused_hops,
                                  on_snapshot=self._on_snapshot, **kwargs)
        self.paths = PathSet(prober, clock, interval_fn=self._row_interval,
                             timeout_fn=lambda: self.settings.value.ping_timeout_ms,
                             resolve_fn=resolve_fn or resolve, engine_factory=self._row_engine)
        self.programs = ProgramWatcher(self.paths, clock=clock, name_fn=self.reverse_name, on_change=self.save_programs,
                                       limits_fn=self._stale_limits)
        self.verdicts = VerdictEngine()
        self.store = OutageStore(db)
        self.tracker = OutageTracker(self.store, on_change=on_outages_changed)
        self.research = IpResearch(db, **({"http_get": http_get} if http_get else {}))
        self.snapshot: Optional[PathSnapshot] = None
        self.verdict: Optional[Verdict] = None
        self._base: Optional[Verdict] = None
        self._lock = threading.Lock()
        self._ident_tried = set()
        self._ident_busy = False
        self._owner_names = {}              # asn -> short owner name, for the dish ribbon label

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if not self.simulate:                  # a simulated run already recovered before its fast-forward
            self.store.recover_interrupted()
        self.load_rows()
        self.engine.start()
        self.paths.start()
        self.programs.load(self.settings.value.programs)
        self.programs.start()

    def stop(self) -> None:
        try:
            self.tracker.finish(self.clock())
        except Exception:
            pass
        self.programs.stop()
        self.paths.stop()
        self.engine.stop()

    # ------------------------------------------------------------------ pipeline
    def process(self, snap: PathSnapshot) -> Verdict:
        snap.segment_labels = self.segment_labels(snap)
        snap.handoff_ttl = find_handoff(snap.hops) if self.settings.value.watch_handoff else None
        snap.rows = self.paths.views(snap)
        snap.trunk = trunk_length(snap.rows, snap.handoff_ttl)
        self._base = self.verdicts.evaluate(snap)
        verdict = combine(snap, self._base, self.verdicts)
        with self._lock:
            self.snapshot, self.verdict = snap, verdict
        self.tracker.feed(verdict, snap)
        self._auto_identify(snap)
        self._sync_dns(snap)
        for rid in promotable(snap, verdict, self.verdicts.cfg):
            self.paths.show_hops(rid, auto=True)
        if self.on_update:
            self.on_update(snap, verdict)
        return verdict

    def rebuild(self):
        """The last snapshot with the rows as they are now, so a change shows at once. Logs nothing."""
        with self._lock:
            snap, base = self.snapshot, self._base
        if snap is None or base is None:
            return None
        snap.segment_labels = self.segment_labels(snap)
        snap.handoff_ttl = find_handoff(snap.hops) if self.settings.value.watch_handoff else None
        snap.rows = self.paths.views(snap)
        snap.trunk = trunk_length(snap.rows, snap.handoff_ttl)
        verdict = combine(snap, base, self.verdicts)
        with self._lock:
            self.verdict = verdict
        return snap, verdict

    def _on_snapshot(self, snap: PathSnapshot) -> None:
        self.process(snap)

    # ------------------------------------------------------------------ destinations
    def _row_interval(self) -> float:
        return self.settings.value.ping_interval_ms / 1000.0

    def _row_engine(self, cfg: ProbeConfig, **kw) -> ProbeEngine:
        if self.engine.route_fn is not None:
            kw["route_fn"] = self.engine.route_fn
        return ProbeEngine(self.engine.prober, cfg, clock=self.clock, asn_fn=self._asn,
                           overrides_fn=lambda: self.settings.value.label_overrides,
                           paused_fn=lambda: self.settings.value.paused_hops, **kw)

    def load_rows(self) -> None:
        for r in self.settings.value.rows:
            self.paths.add(r["host"], str(r.get("name") or ""), traced=bool(r.get("traced")),
                           paused=bool(r.get("paused")))

    def save_rows(self) -> None:
        """Only rows the user added are kept. Program and DNS rows are found again when they apply."""
        self.settings.value.rows = [s.to_settings() for s in self.paths.specs() if s.origin == ORIGIN_USER]
        self.settings.save()

    def remove_row(self, rid: str) -> None:
        spec = self.paths.spec(rid)
        if spec is None:
            return
        self.paths.remove(rid)
        if spec.origin == ORIGIN_DNS:        # removing it means: do not watch it, now or after a restart
            self.settings.value.watch_dns = False
        if spec.program:
            self.programs.skip(spec.program, spec.host)
        self.save_rows()

    def save_programs(self) -> None:
        self.settings.value.programs = self.programs.to_settings()
        self.settings.save()

    def _stale_limits(self) -> Limits:
        s = self.settings.value
        return Limits(s.stale_tcp_s, s.stale_udp_s, s.stale_udp_open_s, s.stale_remove_min * 60.0 if s.stale_remove else None)

    def reverse_name(self, ip: str) -> str:
        """Host name of an address. Asks the DNS server, so only after the user allowed lookups."""
        if self.facts is not None:
            return self.facts[1].get(ip, "")
        if self.simulate or not self.settings.value.lookups_allowed or not lookup_allowed(ip):
            return ""
        return reverse_dns(ip)

    def _sync_dns(self, snap: PathSnapshot) -> None:
        """Keep one row per DNS server this PC uses (Settings can turn this off)."""
        now = self.clock()
        if self.simulate or (self._dns_checked and now - self._dns_checked < 60.0):
            return
        self._dns_checked = now
        threading.Thread(target=self.refresh_dns, args=(snap.gateway_ip,), name="np-dns", daemon=True).start()

    def sync_dns_now(self) -> None:
        """After a settings change: look at the DNS servers again at the next snapshot."""
        self._dns_checked = 0.0

    def refresh_dns(self, gateway: Optional[str] = None) -> None:
        want = []
        self._dns_servers = self.dns_fn()
        if self.settings.value.watch_dns:
            # a router that is also the DNS server is already on the path as hop 1
            want = [ip for ip in self._dns_servers if ip not in (gateway, self.settings.value.target)][:2]
        have = {s.host: s.id for s in self.paths.specs() if s.origin == ORIGIN_DNS}
        for ip, rid in have.items():
            if ip not in want:
                self.paths.remove(rid)
        others = {s.host for s in self.paths.specs() if s.origin != ORIGIN_DNS}
        for i, ip in enumerate(want):
            if ip not in have and ip not in others:
                self.paths.add(ip, "Your DNS server" if i == 0 else "Your second DNS server", ORIGIN_DNS,
                               rid="dns:" + ip)

    def row_view(self, rid: str) -> Optional[RowView]:
        with self._lock:
            snap = self.snapshot
        return snap.row(rid) if snap is not None else None

    # ------------------------------------------------------------------ IP research
    def _asn(self, ip: str) -> Optional[int]:
        if self.facts is not None:
            return self.facts[0][ip][0] if ip in self.facts[0] else None
        s = self.settings.value
        if not (s.lookups_allowed and s.auto_identify_hops):
            return None
        return self.research.cached_asn(ip)

    def segment_labels(self, snap: PathSnapshot) -> dict:
        """Display names for segments: the user's dish label, else the owner of the first identified dish-side hop
        (falling back to the first identified hop past the gateway), else nothing (the built-in DISH)."""
        own = self.settings.value.dish_label.strip()
        if own:
            return {SEG_DISH: own.upper()}
        hops = [h for h in snap.hops if h.ttl >= 1 and h.ip and h.asn]
        hop = next((h for h in hops if h.segment == SEG_DISH), None) or next(iter(hops), None)
        if hop is None:
            return {}
        if hop.asn not in self._owner_names:
            self._owner_names[hop.asn] = owner_short_name(hop.asn, self.owner_name(hop.ip))
        name = self._owner_names[hop.asn]
        return {SEG_DISH: name} if name else {}

    def _auto_identify(self, snap: PathSnapshot) -> None:
        """Resolve the owner (ASN) of public hops in the background so Starlink hops can be labeled.
        Only after the user accepted the lookup notice, and only for public addresses."""
        s = self.settings.value
        if self.simulate or not (s.lookups_allowed and s.auto_identify_hops) or self._ident_busy:
            return
        hops = list(snap.hops) + [h for r in snap.rows[1:] for h in r.hops]
        todo = [ip for ip in dict.fromkeys(h.ip for h in hops if h.ip and h.ttl >= 1)
                if ip not in self._ident_tried and lookup_allowed(ip)]
        if not todo:
            return
        self._ident_busy = True

        def work():
            try:
                for ip in todo:
                    self._ident_tried.add(ip)
                    if self.research.cached_asn(ip) is None:
                        self.research.lookup(ip)
                    if self.on_identified:
                        self.on_identified(ip)
            finally:
                self._ident_busy = False

        threading.Thread(target=work, name="np-ident", daemon=True).start()

    def owner_name(self, ip: str) -> str:
        """Owner of an address from the local cache only."""
        if self.facts is not None:
            return self.facts[0][ip][1] if ip in self.facts[0] else ""
        return self.research.cached_asn_name(ip) if self.settings.value.lookups_allowed else ""

    def quick_facts(self, ip: str) -> IpReport:
        """Owner, country and name of an address as far as already known. Sends nothing."""
        if self.facts is not None:
            return self.lookup_ip(ip)
        return self.research.cached_report(ip) if self.settings.value.lookups_allowed else IpReport(ip=ip)

    def dns_list(self) -> List[str]:
        return list(self._dns_servers)

    def find_public_ip(self) -> str:
        """The address the internet sees, from OpenDNS (one DNS question). Only when the user asks for it."""
        if self.simulate:
            self.public_ip = "198.51.100.200"
            return self.public_ip
        import dns.resolver
        r = dns.resolver.Resolver(configure=False)
        r.nameservers = ["208.67.222.222", "208.67.220.220"]
        r.lifetime = 5.0
        self.public_ip = str(r.resolve("myip.opendns.com", "A")[0])
        return self.public_ip

    def lookup_ip(self, ip: str, force: bool = False) -> IpReport:
        if self.facts is not None:
            rep = IpReport(ip=ip, rdns=self.facts[1].get(ip), rdns_checked=True)
            if ip in self.facts[0]:
                rep.asn, rep.asn_name, rep.country = self.facts[0][ip]
            return rep
        return self.research.lookup(ip, force)

    # ------------------------------------------------------------------ report
    def report_text(self) -> str:
        with self._lock:
            snap, verdict = self.snapshot, self.verdict
        return build_report(verdict, snap, self.store.list(15), self.version, self.clock())
