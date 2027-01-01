"""Alert rules and notification manager."""

import uuid
import datetime
from dataclasses import asdict, dataclass, field, fields
from typing import Optional, List, Callable

from PySide6.QtCore import QObject, Signal


METRICS = {
    'last_rtt':   ('Last RTT',    'ms'),
    'rtt_avg':    ('Avg RTT',     'ms'),
    'rtt_min':    ('Min RTT',     'ms'),
    'rtt_max':    ('Max RTT',     'ms'),
    'jitter':     ('Jitter',      'ms'),
    'rtt_stddev': ('Std Dev',     'ms'),
    'loss_pct':   ('Packet Loss', '%'),
}

OPERATORS = ['>', '>=', '<', '<=', '==']


@dataclass
class AlertRule:
    name: str
    metric: str          # key from METRICS
    operator: str        # one of OPERATORS
    threshold: float
    enabled: bool = True
    cooldown_sec: int = 30
    id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    last_triggered: Optional[datetime.datetime] = None
    target: str = ""             # "row:<id>" or "hop:<address>"; empty = every destination you added
    target_name: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("last_triggered")
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Optional["AlertRule"]:
        """A rule from the settings file, or None when it makes no sense."""
        known = {f.name for f in fields(cls)} - {"last_triggered"}
        try:
            r = cls(**{k: v for k, v in d.items() if k in known})
            r.threshold, r.cooldown_sec = float(r.threshold), int(r.cooldown_sec)
        except (TypeError, ValueError):
            return None
        return r if r.metric in METRICS and r.operator in OPERATORS else None


@dataclass
class AlertEvent:
    timestamp: datetime.datetime
    rule_name: str
    metric: str
    value: float
    threshold: float
    operator: str
    message: str
    host: str = ""
    target: str = ""


@dataclass
class AlertStats:
    """The figures rules are checked against, from one destination's recent probes."""

    last_rtt: Optional[float] = None
    rtt_avg: Optional[float] = None
    rtt_min: Optional[float] = None
    rtt_max: Optional[float] = None
    jitter: Optional[float] = None
    rtt_stddev: Optional[float] = None
    loss_pct: Optional[float] = None


def _evaluate(value: float, op: str, threshold: float) -> bool:
    if op == '>':   return value > threshold
    if op == '>=':  return value >= threshold
    if op == '<':   return value < threshold
    if op == '<=':  return value <= threshold
    if op == '==':  return abs(value - threshold) < 0.001
    return False


class AlertManager(QObject):
    """Checks a destination's figures against the rules and fires notifications."""

    alert_triggered = Signal(object)   # AlertEvent
    log_updated = Signal()

    def __init__(self):
        super().__init__()
        self._fired: dict = {}            # (rule id, target) -> when it last fired
        self.rules: List[AlertRule] = self._default_rules()
        self.log: List[AlertEvent] = []
        self._notify_callback: Optional[Callable[[str, str], None]] = None

    def set_notify_callback(self, cb: Callable[[str, str], None]):
        """cb(title, message) - e.g., show a system tray balloon."""
        self._notify_callback = cb

    def load(self, dicts: List[dict]) -> None:
        self.rules = [r for r in (AlertRule.from_dict(d) for d in dicts) if r is not None]

    def dump(self) -> List[dict]:
        return [r.to_dict() for r in self.rules]

    def active_targets(self, now: Optional[datetime.datetime] = None) -> set:
        """Targets whose alert fired recently: they carry a badge in the path."""
        now = now or datetime.datetime.now()
        by_id = {r.id: r for r in self.rules}
        return {t for (rid, t), ts in self._fired.items()
                if rid in by_id and (now - ts).total_seconds() < max(30, by_id[rid].cooldown_sec)}

    def check(self, stats, host: str = "", target: str = "", general: bool = True) -> List[AlertEvent]:
        """Check one destination. `general`: rules without a target apply to it as well. Returns any new alerts."""
        now = datetime.datetime.now()
        fired: List[AlertEvent] = []

        for rule in self.rules:
            if not rule.enabled or (rule.target != target if rule.target else not general):
                continue
            value = getattr(stats, rule.metric, None)
            if value is None:
                continue

            if not _evaluate(value, rule.operator, rule.threshold):
                continue

            # Cooldown check
            fired_ts = self._fired.get((rule.id, target))
            if fired_ts:
                elapsed = (now - fired_ts).total_seconds()
                if elapsed < rule.cooldown_sec:
                    continue

            rule.last_triggered = now
            self._fired[(rule.id, target)] = now
            metric_label, unit = METRICS.get(rule.metric, (rule.metric, ''))
            host_prefix = f"[{host}] " if host else ""
            msg = (
                f"{host_prefix}{rule.name}: {metric_label} = {value:.1f}{unit} "
                f"{rule.operator} {rule.threshold:.1f}{unit}"
            )
            event = AlertEvent(
                timestamp=now,
                rule_name=rule.name,
                metric=rule.metric,
                value=value,
                threshold=rule.threshold,
                operator=rule.operator,
                message=msg,
                host=host,
                target=target,
            )
            self.log.append(event)
            del self.log[:-500]
            fired.append(event)
            self.alert_triggered.emit(event)
            self.log_updated.emit()

            if self._notify_callback:
                self._notify_callback('NetPulse Alert', msg)

        return fired

    def add_rule(self, rule: AlertRule):
        self.rules.append(rule)

    def remove_rule(self, rule_id: str):
        self.rules = [r for r in self.rules if r.id != rule_id]

    def get_rule(self, rule_id: str) -> Optional[AlertRule]:
        for r in self.rules:
            if r.id == rule_id:
                return r
        return None

    def _default_rules(self) -> List[AlertRule]:
        return [
            AlertRule('High Latency', 'last_rtt', '>', 100, enabled=True, cooldown_sec=30),
            AlertRule('High Loss',    'loss_pct', '>', 5.0, enabled=True, cooldown_sec=60),
            AlertRule('High Jitter',  'jitter',   '>', 20,  enabled=True, cooldown_sec=60),
        ]
