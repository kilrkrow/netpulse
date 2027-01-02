"""Persisted user settings (JSON under %LOCALAPPDATA%\\NetPulse)."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

from core.location import CUSTOM_FIELDS, SOURCE_IDS, SOURCE_OFF
from core.rc.model import DISH_LABEL_MAX, SEGMENTS


VIEWS = ("technical", "compact", "simple")

# Ping-only rows: (min, max, default)
PING_INTERVAL_MS = (100, 60000, 1000)
PING_TIMEOUT_MS = (200, 10000, 2000)
GRAPH_POINTS = (30, 3600, 300)
STALE_REMOVE_MIN = (1, 1440, 10)
STALE_TCP_S = (5, 3600, 10)
STALE_UDP_S = (15, 3600, 60)
STALE_UDP_OPEN_S = (15, 3600, 180)


@dataclass
class RcSettings:
    target: str = "1.1.1.1"
    interval_s: float = 1.0
    label_overrides: Dict[str, str] = field(default_factory=dict)   # "ip:1.2.3.4" / "ttl:3" -> segment
    lookups_allowed: bool = False       # the user has accepted that lookups send an IP to outside services
    lookups_notice_seen: bool = False
    auto_identify_hops: bool = True     # use the ASN of public hops to recognize Starlink (needs lookups_allowed)
    notifications: bool = True
    dish_lan_ip: str = "192.168.100.1"
    paused_hops: List[str] = field(default_factory=list)   # "ip:1.2.3.4" / "ttl:3": hops not pinged
    dish_label: str = ""                # ribbon name for the dish segment; empty = from the hop owner (ASN), else DISH
    ping_interval_ms: int = PING_INTERVAL_MS[2]     # how ping-only rows are probed
    ping_timeout_ms: int = PING_TIMEOUT_MS[2]
    graph_points: int = GRAPH_POINTS[2]
    location_source: str = SOURCE_OFF   # Dossier location source (core/location.py); Off until the user picks one
    location_lite_db: str = ""          # IP2Location LITE DB5 BIN chosen by the user (never bundled)
    location_lite_asn_db: str = ""      # optional IP2Location ASN LITE BIN
    location_custom_url: str = ""       # https:// only, with an {ip} placeholder
    location_custom_header: str = ""    # optional header name; its value lives in the OS secure store
    location_custom_map: Dict[str, str] = field(default_factory=dict)   # GeoInfo field -> dotted JSON path
    rows: List[Dict[str, Any]] = field(default_factory=list)    # destinations the user added: host, name, traced, paused
    watch_dns: bool = True              # watch this PC's DNS servers as rows
    watch_handoff: bool = True          # mark where the provider hands traffic to the internet
    view: str = VIEWS[0]
    recent: List[str] = field(default_factory=list)             # last entries of the + Add box
    alert_rules: List[Dict[str, Any]] = field(default_factory=list)
    alert_rules_saved: bool = False     # False = the built-in rules apply
    programs: List[Dict[str, Any]] = field(default_factory=list)    # watched programs: program, skip (addresses)
    hide_stale: bool = False            # leave rows with a closed connection off the screen
    stale_remove: bool = False          # remove them by themselves ...
    stale_remove_min: int = STALE_REMOVE_MIN[2]         # ... after this many minutes
    stale_tcp_s: int = STALE_TCP_S[2]   # a connection without a sign of life for this long counts as closed
    stale_udp_s: int = STALE_UDP_S[2]
    stale_udp_open_s: int = STALE_UDP_OPEN_S[2]         # UDP while the program still holds the port
    show_ports: bool = False            # remote ports on the rows of watched programs


class SettingsStore:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self.value = RcSettings()
        self.load()

    def load(self) -> None:
        with self._lock:
            try:
                with open(self.path, encoding="utf-8") as f:
                    raw = json.load(f)
            except (OSError, ValueError):
                return
            s = RcSettings()
            for k, v in raw.items():
                if hasattr(s, k) and isinstance(v, type(getattr(s, k))):
                    setattr(s, k, v)
            for name, (lo, hi, dflt) in (("ping_interval_ms", PING_INTERVAL_MS), ("ping_timeout_ms", PING_TIMEOUT_MS),
                                         ("graph_points", GRAPH_POINTS), ("stale_remove_min", STALE_REMOVE_MIN),
                                         ("stale_tcp_s", STALE_TCP_S), ("stale_udp_s", STALE_UDP_S),
                                         ("stale_udp_open_s", STALE_UDP_OPEN_S)):
                v = getattr(s, name)
                if isinstance(v, bool) or not lo <= v <= hi:       # a hand-edited file never feeds the engine garbage
                    setattr(s, name, dflt)
            s.dish_label = s.dish_label.strip()[:DISH_LABEL_MAX]
            s.paused_hops = sorted({k for k in s.paused_hops if isinstance(k, str) and k.startswith(("ip:", "ttl:"))})
            s.label_overrides = {k: v for k, v in s.label_overrides.items() if v in SEGMENTS}
            if s.location_source not in SOURCE_IDS:
                s.location_source = SOURCE_OFF
            s.location_custom_map = {k: v for k, v in s.location_custom_map.items()
                                     if k in CUSTOM_FIELDS and isinstance(v, str)}
            s.rows = [r for r in s.rows if isinstance(r, dict) and isinstance(r.get("host"), str) and r["host"].strip()]
            s.recent = [x for x in s.recent if isinstance(x, str)][:15]
            s.alert_rules = [r for r in s.alert_rules if isinstance(r, dict)]
            s.programs = [p for p in s.programs if isinstance(p, dict) and isinstance(p.get("program"), str)
                          and isinstance(p.get("skip", []), list)]
            if s.view not in VIEWS:
                s.view = VIEWS[0]
            self.value = s

    def save(self) -> None:
        with self._lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(asdict(self.value), f, indent=2)
            os.replace(tmp, self.path)

    def toggle_paused(self, key: str) -> bool:
        """Pause or resume pinging one hop. Returns True when the hop is now paused."""
        with self._lock:
            hops = set(self.value.paused_hops)
            paused = key not in hops
            (hops.add if paused else hops.discard)(key)
            self.value.paused_hops = sorted(hops)
            self.save()
            return paused

    def set_override(self, key: str, segment: str) -> None:
        with self._lock:
            if segment in SEGMENTS:
                self.value.label_overrides[key] = segment
            else:
                self.value.label_overrides.pop(key, None)
            self.save()
