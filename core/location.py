"""Location source for the Dossier: one provider interface, several presets, all behind the lookups consent.

Every provider returns the same GeoInfo shape. Adding a preset later means one LocationProvider subclass plus
one entry in PROVIDER_CLASSES (which also fills the Settings dropdown).

Nothing here touches the network or a file unless LocationService.lookup() is called with lookups allowed
and a source other than Off selected. Keys and header values come from the OS secure store (core/secrets.py)
and never appear in settings, logs, exceptions or the reason text shown to the user.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass, fields
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, urlsplit

from core.rc.ipclass import skip_reason

SOURCE_OFF = "off"
SOURCE_LITE = "ip2location_lite"
SOURCE_IO = "ip2location_io"
SOURCE_CUSTOM = "custom"

SECRET_IO_KEY = "location.ip2location_io.key"
SECRET_CUSTOM = "location.custom.secret"

LITE_STALE_DAYS = 31            # LITE data is refreshed on the 1st and 15th of each month
LITE_SIGNUP_URL = "https://www.ip2location.com/register?id=lite"
IO_ENDPOINT = "https://api.ip2location.io/"
TTL_GEO = 24 * 3600
HTTP_TIMEOUT_S = 8.0

CUSTOM_FIELDS = ("country", "region", "city", "lat", "lon", "as_name")
CUSTOM_FIELD_LABELS = {"country": "Country", "region": "Region", "city": "City", "lat": "Latitude",
                       "lon": "Longitude", "as_name": "AS name"}

UNAVAILABLE = "location unavailable"

# (status code, parsed JSON or None) for GET url with the given headers and timeout
HttpJsonGet = Callable[[str, Dict[str, str], float], Tuple[int, object]]


@dataclass
class GeoInfo:
    ip: str
    country: str = ""
    country_code: str = ""
    region: str = ""
    city: str = ""
    isp: str = ""
    org: str = ""
    asn: str = ""                       # AS number, e.g. "AS15169"
    as_name: str = ""
    lat: Optional[float] = None
    lon: Optional[float] = None
    timezone: str = ""
    timezone_is_offset: bool = False    # True when timezone is a UTC offset such as -08:00, not a zone name
    source: str = ""                    # source id that produced it
    note: str = ""                      # partial-result note, e.g. the optional ASN file could not be read

    @classmethod
    def from_dict(cls, d: dict) -> "GeoInfo":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


class LocationUnavailable(Exception):
    """A short, user-facing reason. Never carries a key, a header value or a full request URL."""


# ---------------------------------------------------------------------------------------------- helpers
def _text(v) -> str:
    if v is None:
        return ""
    s = str(v).strip()
    if s in ("-", "N/A") or s.startswith("This parameter is unavailable") or s.startswith("Invalid"):
        return ""
    return s


def _float(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _asn_text(v) -> str:
    s = _text(v)
    if not s:
        return ""
    return s if s.upper().startswith("AS") else ("AS" + s if s.isdigit() else s)


def _quiet_http_logging() -> None:
    # urllib3 logs request lines (with the query string) at DEBUG; keep that from ever showing a key
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def default_http_get(url: str, headers: Dict[str, str], timeout: float) -> Tuple[int, object]:
    import requests
    _quiet_http_logging()
    h = {"Accept": "application/json", "User-Agent": "NetPulse (+https://github.com/kilrkrow/netpulse)"}
    h.update(headers)
    r = requests.get(url, headers=h, timeout=timeout, allow_redirects=False)   # no redirect to plain HTTP
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, None


def _get(http_get: HttpJsonGet, url: str, headers: Dict[str, str], timeout: float) -> Tuple[int, object]:
    try:
        return http_get(url, headers, timeout)
    except LocationUnavailable:
        raise
    except Exception as exc:                       # the message may hold the URL (and so a key): use the type only
        name = exc.__class__.__name__
        if "Timeout" in name or isinstance(exc, TimeoutError):
            raise LocationUnavailable("the service timed out") from None
        raise LocationUnavailable(f"network error ({name})") from None


def _http_status_reason(status: int) -> Optional[str]:
    if status == 429:
        return "rate limit reached (HTTP 429)"
    if status in (401, 403):
        return f"key rejected (HTTP {status})"
    if 300 <= status < 400:
        return f"unexpected redirect (HTTP {status})"
    if status != 200:
        return f"service answered HTTP {status}"
    return None


# ---------------------------------------------------------------------------------------------- providers
class LocationProvider:
    source_id = ""
    label = ""
    attribution: Optional[Tuple[str, str]] = None        # (text before the link, link url); None = not required

    @classmethod
    def from_settings(cls, s, secrets, http_get: Optional[HttpJsonGet] = None) -> "LocationProvider":
        raise NotImplementedError

    def cache_tag(self) -> str:
        return "geo:" + self.source_id

    def lookup(self, ip: str) -> GeoInfo:
        raise NotImplementedError


def _open_bin(path: str):
    import IP2Location
    return IP2Location.IP2Location(path)


def lite_file_age_days(path: str, now: Optional[float] = None) -> Optional[float]:
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    return max(0.0, ((time.time() if now is None else now) - mtime) / 86400.0)


def lite_file_warning(path: str, now: Optional[float] = None) -> str:
    """Empty when the file is fine; otherwise one short line for the Settings dialog."""
    if not path:
        return ""
    if not os.path.isfile(path):
        return "File not found."
    age = lite_file_age_days(path, now)
    if age is not None and age > LITE_STALE_DAYS:
        return (f"This file is {int(age)} days old. LITE data updates on the 1st and 15th of each month; "
                "download a fresh copy.")
    return ""


class Ip2LocationLiteProvider(LocationProvider):
    source_id = SOURCE_LITE
    label = "IP2Location LITE (local file)"
    attribution = ("This site or product includes IP2Location LITE data available from",
                   "https://lite.ip2location.com")

    def __init__(self, db_path: str, asn_path: str = "", reader_factory: Optional[Callable[[str], object]] = None):
        self.db_path = db_path
        self.asn_path = asn_path
        self._open = reader_factory or _open_bin
        self._db = None
        self._asn = None

    @classmethod
    def from_settings(cls, s, secrets, http_get=None):
        return cls(s.location_lite_db, s.location_lite_asn_db)

    def cache_tag(self) -> str:
        h = hashlib.sha256(f"{self.db_path}|{self.asn_path}".encode("utf-8")).hexdigest()[:12]
        return f"geo:{self.source_id}:{h}"

    def _reader(self, path: str, what: str):
        if not path:
            raise LocationUnavailable(f"no {what} file chosen")
        if not os.path.isfile(path):
            raise LocationUnavailable(f"{what} file not found")
        try:
            return self._open(path)
        except ImportError:
            raise LocationUnavailable("the IP2Location package is not installed") from None
        except Exception:
            raise LocationUnavailable(f"{what} file could not be read") from None

    def lookup(self, ip: str) -> GeoInfo:
        if self._db is None:
            self._db = self._reader(self.db_path, "DB5")
        try:
            rec = self._db.get_all(ip)
        except Exception:
            raise LocationUnavailable("DB5 file could not be read") from None
        if rec is None:
            raise LocationUnavailable("address not found in the DB5 file")
        geo = GeoInfo(ip=ip, country=_text(rec.country_long), country_code=_text(rec.country_short),
                      region=_text(rec.region), city=_text(rec.city), lat=_float(rec.latitude),
                      lon=_float(rec.longitude), source=self.source_id)
        if self.asn_path:
            try:
                if self._asn is None:
                    self._asn = self._reader(self.asn_path, "ASN")
                a = self._asn.get_all(ip)
                if a is not None:
                    geo.asn = _asn_text(getattr(a, "asn", ""))
                    geo.as_name = _text(getattr(a, "as_name", ""))
                    geo.isp = geo.as_name
            except LocationUnavailable as exc:
                geo.note = str(exc)
            except Exception:
                geo.note = "ASN file could not be read"
        return geo


class Ip2LocationIoProvider(LocationProvider):
    source_id = SOURCE_IO
    label = "IP2Location.io (HTTPS)"
    attribution = ("Geolocation by", "https://www.ip2location.io")

    def __init__(self, key: str = "", http_get: Optional[HttpJsonGet] = None, timeout: float = HTTP_TIMEOUT_S):
        self._key = key or ""
        self.http_get = http_get or default_http_get
        self.timeout = timeout

    @classmethod
    def from_settings(cls, s, secrets, http_get=None):
        return cls(secrets.get(SECRET_IO_KEY) if secrets else "", http_get)

    @property
    def keyed(self) -> bool:
        return bool(self._key)

    def __repr__(self) -> str:
        return f"Ip2LocationIoProvider(keyed={self.keyed})"

    def url_for(self, ip: str) -> str:
        url = IO_ENDPOINT + "?ip=" + quote(ip, safe="")
        if self._key:
            url += "&key=" + quote(self._key, safe="")
        return url

    def lookup(self, ip: str) -> GeoInfo:
        status, body = _get(self.http_get, self.url_for(ip), {}, self.timeout)
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            code = body["error"].get("error_code")
            if status in (200, 400, 401, 403):
                raise LocationUnavailable(f"service error {code}" if code else "service error")
        why = _http_status_reason(status)
        if why:
            raise LocationUnavailable(why)
        if not isinstance(body, dict):
            raise LocationUnavailable("the response is not JSON")
        as_name = _text(body.get("as"))
        tz = _text(body.get("time_zone"))
        return GeoInfo(ip=ip, country=_text(body.get("country_name")), country_code=_text(body.get("country_code")),
                       region=_text(body.get("region_name")), city=_text(body.get("city_name")),
                       isp=_text(body.get("isp")) or as_name, asn=_asn_text(body.get("asn")), as_name=as_name,
                       lat=_float(body.get("latitude")), lon=_float(body.get("longitude")),
                       timezone=tz, timezone_is_offset=bool(tz), source=self.source_id)


_PATH_RE = re.compile(r"^[A-Za-z0-9_\-]+(\.[A-Za-z0-9_\-]+)*$")
_HEADER_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_|~\-]+$")


def validate_custom_url(url: str) -> str:
    """Empty when the URL is acceptable; otherwise the inline error shown under the field."""
    u = (url or "").strip()
    if not u:
        return "Enter an https:// URL with an {ip} placeholder."
    try:
        parts = urlsplit(u)
    except ValueError:
        return "This is not a valid URL."
    scheme = parts.scheme.lower()
    if scheme == "http":
        return "Plain http:// is not allowed. Use an https:// URL."
    if scheme != "https":
        return "Only https:// URLs are allowed."
    if not parts.hostname:
        return "The URL needs a host name."
    if any(c.isspace() for c in u):
        return "The URL cannot contain spaces."
    if "{ip}" not in u:
        return "The URL needs an {ip} placeholder."
    secret = has_literal_secret(parts)
    if secret:
        return ("Do not put a key or password in the URL. Use the {key} placeholder, or leave it out and enter "
                "the key in the Key / value field, which is kept in the OS secure store.")
    return ""


SECRET_QUERY_NAMES = {"key", "api_key", "apikey", "token", "access_token", "auth", "secret", "appid"}


def has_literal_secret(parts) -> bool:
    """True when the URL carries userinfo, or a key-like query parameter with a literal (non-placeholder) value.
    The value itself is never returned or reported."""
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return True
    for name, value in parse_qsl(parts.query, keep_blank_values=True):
        if name.strip().lower() in SECRET_QUERY_NAMES and value and "{key}" not in value and "{ip}" not in value:
            return True
    return False


def validate_custom_mapping(mapping: Dict[str, str]) -> str:
    used = {k: (v or "").strip() for k, v in (mapping or {}).items() if k in CUSTOM_FIELDS and (v or "").strip()}
    if not used:
        return "Map at least one field to a JSON path."
    for k, v in used.items():
        if not _PATH_RE.match(v):
            return f"{CUSTOM_FIELD_LABELS[k]}: use a dotted path such as data.location.{k}."
    return ""


def validate_header_name(name: str) -> str:
    n = (name or "").strip()
    if n and not _HEADER_RE.match(n):
        return "The header name can only use letters, digits and - _ ."
    return ""


def json_path(doc, path: str):
    cur = doc
    for part in path.split("."):
        if isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        elif isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise KeyError(path)
    return cur


class CustomProvider(LocationProvider):
    source_id = SOURCE_CUSTOM
    label = "Custom"
    attribution = None

    def __init__(self, url: str, mapping: Dict[str, str], header_name: str = "", secret: str = "",
                 http_get: Optional[HttpJsonGet] = None, timeout: float = HTTP_TIMEOUT_S):
        self.url = (url or "").strip()
        self.mapping = {k: (v or "").strip() for k, v in (mapping or {}).items() if k in CUSTOM_FIELDS}
        self.header_name = (header_name or "").strip()
        self._secret = secret or ""
        self.http_get = http_get or default_http_get
        self.timeout = timeout

    @classmethod
    def from_settings(cls, s, secrets, http_get=None):
        return cls(s.location_custom_url, s.location_custom_map, s.location_custom_header,
                   secrets.get(SECRET_CUSTOM) if secrets else "", http_get)

    def __repr__(self) -> str:
        return f"CustomProvider(header={bool(self.header_name)}, secret={bool(self._secret)})"

    def cache_tag(self) -> str:
        cfg = json.dumps([self.url, self.mapping, self.header_name], sort_keys=True)
        return f"geo:{self.source_id}:" + hashlib.sha256(cfg.encode("utf-8")).hexdigest()[:12]

    def url_for(self, ip: str) -> str:
        return self.url.replace("{ip}", quote(ip, safe=":")).replace("{key}", quote(self._secret, safe=""))

    def lookup(self, ip: str) -> GeoInfo:
        err = validate_custom_url(self.url) or validate_custom_mapping(self.mapping) or \
            validate_header_name(self.header_name)
        if err:
            raise LocationUnavailable("custom source is not set up: " + err.rstrip("."))
        headers = {self.header_name: self._secret} if self.header_name and self._secret else {}
        status, body = _get(self.http_get, self.url_for(ip), headers, self.timeout)
        why = _http_status_reason(status)
        if why:
            raise LocationUnavailable(why)
        if not isinstance(body, (dict, list)):
            raise LocationUnavailable("the response is not JSON")
        vals: Dict[str, object] = {}
        for k, path in self.mapping.items():
            if not path:
                continue
            try:
                vals[k] = json_path(body, path)
            except KeyError:
                raise LocationUnavailable(f"mapping for {CUSTOM_FIELD_LABELS[k]} did not match the response") from None
        as_name = _text(vals.get("as_name"))
        return GeoInfo(ip=ip, country=_text(vals.get("country")), region=_text(vals.get("region")),
                       city=_text(vals.get("city")), lat=_float(vals.get("lat")), lon=_float(vals.get("lon")),
                       as_name=as_name, isp=as_name, source=self.source_id)


# One class per preset; the Settings dropdown is Off followed by these, in this order.
PROVIDER_CLASSES: List[type] = [Ip2LocationLiteProvider, Ip2LocationIoProvider, CustomProvider]
SOURCES: List[Tuple[str, str]] = [(SOURCE_OFF, "Off")] + [(c.source_id, c.label) for c in PROVIDER_CLASSES]
SOURCE_IDS = [sid for sid, _ in SOURCES]
_BY_ID = {c.source_id: c for c in PROVIDER_CLASSES}


def attribution_for(source_id: str) -> Optional[Tuple[str, str]]:
    c = _BY_ID.get(source_id)
    return c.attribution if c else None


def source_label(source_id: str) -> str:
    return dict(SOURCES).get(source_id, source_id)


def build_provider(s, secrets, http_get: Optional[HttpJsonGet] = None) -> Optional[LocationProvider]:
    c = _BY_ID.get(s.location_source)
    return c.from_settings(s, secrets, http_get) if c else None


# ---------------------------------------------------------------------------------------------- service
class LocationService:
    """Consent, source choice, cache and failure handling around a provider. lookup() never raises."""

    def __init__(self, settings_store, db=None, secrets=None,
                 factory: Callable[..., Optional[LocationProvider]] = build_provider,
                 clock: Callable[[], float] = time.time):
        self.settings = settings_store
        self.db = db
        self.secrets = secrets
        self.factory = factory
        self.clock = clock

    def lookup(self, ip: str) -> Tuple[Optional[GeoInfo], str]:
        s = self.settings.value
        if not s.lookups_allowed:
            return None, "lookups are off (Settings > Allow IP lookups)"
        if s.location_source not in _BY_ID:
            return None, "location source is Off (Settings)"
        reason = skip_reason(ip)
        if reason:
            return None, reason
        try:
            provider = self.factory(s, self.secrets)
            if provider is None:
                return None, "location source is Off (Settings)"
            tag = provider.cache_tag()
            cached = self._cache_get(ip, tag)
            if cached is not None:
                return GeoInfo.from_dict(cached), ""
            geo = provider.lookup(ip)
            self._cache_put(ip, tag, asdict(geo))
            return geo, ""
        except LocationUnavailable as exc:
            return None, self._scrub(str(exc))
        except Exception as exc:
            return None, f"unexpected error ({exc.__class__.__name__})"

    def _scrub(self, text: str) -> str:
        if self.secrets is None:
            return text
        for name in (SECRET_IO_KEY, SECRET_CUSTOM):
            try:
                v = self.secrets.get(name)
            except Exception:
                v = ""
            if v and len(v) >= 3:
                text = text.replace(v, "***")
        return text

    def _cache_get(self, ip: str, tag: str) -> Optional[dict]:
        if self.db is None:
            return None
        with self.db.lock:
            row = self.db.conn.execute("SELECT expires_ts, data_json FROM ip_cache WHERE ip=? AND source=?",
                                       (ip, tag)).fetchone()
        if row is None or row["expires_ts"] < self.clock():
            return None
        return json.loads(row["data_json"])

    def _cache_put(self, ip: str, tag: str, data: dict) -> None:
        if self.db is None:
            return
        now = self.clock()
        with self.db.lock:
            self.db.conn.execute(
                "INSERT OR REPLACE INTO ip_cache(ip,source,fetched_ts,expires_ts,data_json) VALUES (?,?,?,?,?)",
                (ip, tag, now, now + TTL_GEO, json.dumps(data)))
