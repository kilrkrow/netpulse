"""Location source (issue #17, slice 1): providers, consent, cache, secrets and the Settings dialog."""

import builtins
import json
import logging
import re
import os
import subprocess
import sys
import time
from dataclasses import fields
from types import SimpleNamespace

import pytest

from core import location as L
from core.location import (CustomProvider, GeoInfo, Ip2LocationIoProvider, Ip2LocationLiteProvider, LocationService,
                           LocationUnavailable, lite_file_warning, validate_custom_url)
from core.rc.db import Database
from core.rc.settings import SettingsStore
from core.secrets import MemorySecretStore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "TESTKEY-0123456789abcdef"
GEO_FIELDS = [f.name for f in fields(GeoInfo)]

IO_FULL = {"ip": "8.8.8.8", "country_code": "US", "country_name": "United States of America",
           "region_name": "California", "city_name": "Mountain View", "latitude": 37.38605, "longitude": -122.08385,
           "zip_code": "94035", "time_zone": "-08:00", "asn": "15169", "as": "Google LLC", "is_proxy": False}


class FakeHttp:
    def __init__(self, status=200, body=None, exc=None):
        self.status, self.body, self.exc = status, body, exc
        self.calls = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers), timeout))
        if self.exc:
            raise self.exc
        return self.status, self.body


def assert_shape(g):
    assert isinstance(g, GeoInfo)
    assert [f.name for f in fields(g)] == GEO_FIELDS
    assert isinstance(g.lat, float) and isinstance(g.lon, float)
    for name in ("country", "region", "city", "isp", "as_name", "timezone"):
        assert isinstance(getattr(g, name), str)


def store(tmp_path, **kw):
    s = SettingsStore(str(tmp_path / "settings.json"))
    for k, v in kw.items():
        setattr(s.value, k, v)
    return s


# ------------------------------------------------------------------ dropdown and settings
def test_dropdown_is_exactly_the_four_sources_in_order():
    assert [label for _sid, label in L.SOURCES] == [
        "Off", "IP2Location LITE (local file)", "IP2Location.io (HTTPS)", "Custom"]


def test_off_is_default_on_fresh_and_upgraded_settings(tmp_path):
    assert SettingsStore(str(tmp_path / "fresh.json")).value.location_source == "off"
    old = tmp_path / "old.json"           # a settings file from before this feature: no location keys at all
    old.write_text(json.dumps({"target": "8.8.8.8", "lookups_allowed": True}), encoding="utf-8")
    s = SettingsStore(str(old)).value
    assert s.location_source == "off" and s.lookups_allowed
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"location_source": "legacy-geo", "location_custom_map": {"evil": "x", "city": "a.b"}}),
                   encoding="utf-8")
    s = SettingsStore(str(bad)).value
    assert s.location_source == "off" and s.location_custom_map == {"city": "a.b"}


def test_no_ip_api_or_plain_http_geo_call_left_in_sources():
    hits = []
    for base in ("core", "ui"):
        for dirpath, _d, files in os.walk(os.path.join(ROOT, base)):
            for fn in files:
                if fn.endswith(".py"):
                    text = open(os.path.join(dirpath, fn), encoding="utf-8").read()
                    if "ip-api" in text or re.search(r"http://[A-Za-z0-9{\[]", text):   # a plain-HTTP URL literal
                        hits.append(fn)
    assert not hits, hits


def test_no_ip2location_database_file_is_committed():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.lower().split()
    assert not [p for p in out if p.endswith((".bin", ".bin.zip")) or "ip2location-lite" in p]


# ------------------------------------------------------------------ IP2Location LITE (fake reader)
class FakeRecord(SimpleNamespace):
    pass


class FakeReader:
    def __init__(self, rec):
        self.rec = rec

    def get_all(self, ip):
        return self.rec


def test_lite_provider_with_fake_readers(tmp_path):
    db, asn = tmp_path / "db5.bin", tmp_path / "asn.bin"
    db.write_bytes(b"x")
    asn.write_bytes(b"x")
    na = "This parameter is unavailable in selected .BIN data file. Please upgrade data file."
    readers = {str(db): FakeReader(FakeRecord(country_short="US", country_long="United States of America",
                                              region="California", city="Mountain View", latitude=37.40599,
                                              longitude=-122.078514, isp=na)),
               str(asn): FakeReader(FakeRecord(asn="15169", as_name="Google LLC"))}
    p = Ip2LocationLiteProvider(str(db), str(asn), reader_factory=lambda path: readers[path])
    g = p.lookup("8.8.8.8")
    assert_shape(g)
    assert (g.country, g.city, g.asn, g.as_name, g.isp, g.source) == (
        "United States of America", "Mountain View", "AS15169", "Google LLC", "Google LLC", "ip2location_lite")


def test_lite_missing_file_is_a_short_reason(tmp_path):
    p = Ip2LocationLiteProvider(str(tmp_path / "nope.bin"), reader_factory=lambda path: pytest.fail("opened"))
    with pytest.raises(LocationUnavailable, match="DB5 file not found"):
        p.lookup("8.8.8.8")
    with pytest.raises(LocationUnavailable, match="no DB5 file chosen"):
        Ip2LocationLiteProvider("").lookup("8.8.8.8")


def test_lite_stale_warning_uses_the_file_mtime(tmp_path):
    f = tmp_path / "db5.bin"
    f.write_bytes(b"x")
    now = time.time()
    os.utime(f, (now - 40 * 86400, now - 40 * 86400))
    assert "40 days old" in lite_file_warning(str(f), now)
    os.utime(f, (now - 5 * 86400, now - 5 * 86400))
    assert lite_file_warning(str(f), now) == ""
    os.utime(f, (now - 31 * 86400 + 60, now - 31 * 86400 + 60))
    assert lite_file_warning(str(f), now) == ""
    assert lite_file_warning(str(tmp_path / "gone.bin"), now) == "File not found."


# ------------------------------------------------------------------ IP2Location.io (mocked HTTPS)
def test_io_keyless():
    http = FakeHttp(body=IO_FULL)
    g = Ip2LocationIoProvider("", http).lookup("8.8.8.8")
    assert http.calls[0][0] == "https://api.ip2location.io/?ip=8.8.8.8"
    assert_shape(g)
    assert (g.timezone, g.timezone_is_offset, g.asn, g.as_name) == ("-08:00", True, "AS15169", "Google LLC")


def test_io_keyed_sends_key_only_in_the_https_query():
    http = FakeHttp(body=dict(IO_FULL, isp="Google LLC (isp)"))
    p = Ip2LocationIoProvider(KEY, http)
    g = p.lookup("8.8.8.8")
    url = http.calls[0][0]
    assert url.startswith("https://api.ip2location.io/?ip=8.8.8.8&key=") and url.endswith(KEY)
    assert g.isp == "Google LLC (isp)"
    assert KEY not in repr(p) and KEY not in repr(g) and KEY not in json.dumps(g.__dict__)


def test_io_free_plan_without_isp_uses_as():
    body = {k: v for k, v in IO_FULL.items()}
    g = Ip2LocationIoProvider("", FakeHttp(body=body)).lookup("8.8.8.8")
    assert g.isp == "Google LLC"
    body.pop("as")
    assert Ip2LocationIoProvider("", FakeHttp(body=body)).lookup("8.8.8.8").isp == ""


def test_io_429_and_bad_key_and_timeout_never_leak_the_key():
    with pytest.raises(LocationUnavailable, match="HTTP 429") as e:
        Ip2LocationIoProvider(KEY, FakeHttp(status=429, body=None)).lookup("8.8.8.8")
    assert KEY not in str(e.value)
    bad = {"error": {"error_code": 10001, "error_message": f"Invalid API key {KEY}."}}
    with pytest.raises(LocationUnavailable) as e:
        Ip2LocationIoProvider(KEY, FakeHttp(status=401, body=bad)).lookup("8.8.8.8")
    assert KEY not in str(e.value) and e.value.__cause__ is None

    class ReadTimeout(Exception):
        pass
    with pytest.raises(LocationUnavailable, match="timed out") as e:
        Ip2LocationIoProvider(KEY, FakeHttp(exc=ReadTimeout(f"GET https://x/?key={KEY} timed out"))).lookup("8.8.8.8")
    assert KEY not in str(e.value) and e.value.__cause__ is None and e.value.__suppress_context__


def test_io_lookup_logs_no_key(caplog):
    caplog.set_level(logging.DEBUG)
    Ip2LocationIoProvider(KEY, FakeHttp(body=IO_FULL)).lookup("8.8.8.8")
    assert KEY not in caplog.text


# ------------------------------------------------------------------ Custom
NESTED = {"data": {"geo": {"country": {"name": "Japan"}, "region": "Tokyo", "city": "Shibuya",
                           "point": [35.66, 139.70]}, "network": {"as": {"name": "EXAMPLE-AS"}}}}
NESTED_MAP = {"country": "data.geo.country.name", "region": "data.geo.region", "city": "data.geo.city",
              "lat": "data.geo.point.0", "lon": "data.geo.point.1", "as_name": "data.network.as.name"}


def test_custom_nested_mappings_and_header():
    http = FakeHttp(body=NESTED)
    p = CustomProvider("https://geo.example.com/v1/{ip}?k={key}", NESTED_MAP, "X-Api-Key", KEY, http)
    g = p.lookup("203.0.113.9")
    url, headers, _t = http.calls[0]
    assert url == f"https://geo.example.com/v1/203.0.113.9?k={KEY}" and headers == {"X-Api-Key": KEY}
    assert_shape(g)
    assert (g.country, g.region, g.city, g.lat, g.lon, g.as_name, g.isp) == (
        "Japan", "Tokyo", "Shibuya", 35.66, 139.70, "EXAMPLE-AS", "EXAMPLE-AS")
    assert KEY not in repr(p) and KEY not in p.cache_tag()


def test_custom_bad_mapping_is_a_short_reason():
    p = CustomProvider("https://geo.example.com/{ip}", {"city": "data.nothere"}, http_get=FakeHttp(body=NESTED))
    with pytest.raises(LocationUnavailable, match="mapping for City did not match"):
        p.lookup("203.0.113.9")


@pytest.mark.parametrize("url", ["http://geo.example.com/{ip}", "HTTP://geo.example.com/{ip}",
                                 "ftp://geo.example.com/{ip}", "file:///tmp/{ip}", "javascript:alert({ip})",
                                 "geo.example.com/{ip}", "ws://geo.example.com/{ip}", ""])
def test_custom_rejects_http_and_non_https(url):
    assert validate_custom_url(url)
    http = FakeHttp(body=NESTED)
    with pytest.raises(LocationUnavailable):
        CustomProvider(url, NESTED_MAP, http_get=http).lookup("203.0.113.9")
    assert http.calls == []


def test_custom_https_needs_ip_placeholder():
    assert validate_custom_url("https://geo.example.com/json/{ip}") == ""
    assert "{ip}" in validate_custom_url("https://geo.example.com/json/")


# ------------------------------------------------------------------ consent, cache, failures
@pytest.mark.parametrize("source", [sid for sid, _ in L.SOURCES])
def test_consent_off_means_no_provider_no_network_no_file(tmp_path, monkeypatch, source):
    s = store(tmp_path, lookups_allowed=False, location_source=source, location_lite_db=str(tmp_path / "db5.bin"),
              location_custom_url="https://geo.example.com/{ip}", location_custom_map={"city": "c"})
    built = []
    real_open = builtins.open

    def no_file(*a, **k):
        raise AssertionError("file access while consent is off")
    svc = LocationService(s, db=None, secrets=MemorySecretStore({L.SECRET_IO_KEY: KEY}),
                          factory=lambda *a, **k: built.append(1))
    monkeypatch.setattr(builtins, "open", no_file)
    monkeypatch.setattr(os.path, "isfile", no_file)
    monkeypatch.setattr(os.path, "getmtime", no_file)
    import socket
    monkeypatch.setattr(socket, "create_connection", no_file)
    try:
        geo, why = svc.lookup("8.8.8.8")
    finally:
        monkeypatch.setattr(builtins, "open", real_open)
    assert geo is None and "lookups are off" in why and built == []


def test_source_off_with_consent_on_builds_nothing(tmp_path):
    built = []
    svc = LocationService(store(tmp_path, lookups_allowed=True), factory=lambda *a, **k: built.append(1))
    assert svc.lookup("8.8.8.8") == (None, "location source is Off (Settings)") and built == []


def test_private_addresses_are_never_sent(tmp_path):
    http = FakeHttp(body=IO_FULL)
    svc = LocationService(store(tmp_path, lookups_allowed=True, location_source="ip2location_io"),
                          factory=lambda s, sec: Ip2LocationIoProvider("", http))
    geo, why = svc.lookup("127.0.0.1")
    assert geo is None and why and http.calls == []


def test_cache_key_includes_the_source(tmp_path):
    db = Database(str(tmp_path / "c.db"))
    s = store(tmp_path, lookups_allowed=True, location_source="ip2location_io")
    io_http = FakeHttp(body=IO_FULL)
    custom_http = FakeHttp(body=NESTED)
    svc = LocationService(s, db=db, secrets=MemorySecretStore(), factory=lambda st, sec: L.build_provider(
        st, sec, io_http if st.location_source == "ip2location_io" else custom_http))
    a, _ = svc.lookup("8.8.8.8")
    b, _ = svc.lookup("8.8.8.8")
    assert a.city == b.city == "Mountain View" and len(io_http.calls) == 1        # second one from the cache
    s.value.location_source = "custom"
    s.value.location_custom_url = "https://geo.example.com/{ip}"
    s.value.location_custom_map = NESTED_MAP
    c, _ = svc.lookup("8.8.8.8")
    assert c.city == "Shibuya" and len(custom_http.calls) == 1
    s.value.lookups_allowed = False
    assert svc.lookup("8.8.8.8")[0] is None                                     # cache kept but not served
    tags = {r[0] for r in db.conn.execute("SELECT source FROM ip_cache WHERE ip='8.8.8.8'")}
    assert any(t.startswith("geo:ip2location_io") for t in tags) and any(t.startswith("geo:custom:") for t in tags)


def test_service_never_raises_and_scrubs_the_key(tmp_path):
    class Leaky(L.LocationProvider):
        source_id = "ip2location_io"

        def lookup(self, ip):
            raise LocationUnavailable(f"bad key {KEY}")

    class Broken(L.LocationProvider):
        source_id = "ip2location_io"

        def lookup(self, ip):
            raise RuntimeError(KEY)
    s = store(tmp_path, lookups_allowed=True, location_source="ip2location_io")
    sec = MemorySecretStore({L.SECRET_IO_KEY: KEY})
    geo, why = LocationService(s, secrets=sec, factory=lambda *a: Leaky()).lookup("8.8.8.8")
    assert geo is None and KEY not in why and "***" in why
    geo, why = LocationService(s, secrets=sec, factory=lambda *a: Broken()).lookup("8.8.8.8")
    assert geo is None and why == "unexpected error (RuntimeError)"


# ------------------------------------------------------------------ Settings dialog (offscreen Qt)
@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication(sys.argv[:1])


def _dialog(tmp_path, secrets=None, **kw):
    from ui.rc.settings_dialog import SettingsDialog
    s = store(tmp_path, **kw)
    d = SettingsDialog(s, secrets=secrets or MemorySecretStore())
    return s, d


def _pick(d, sid):
    d.loc_source.setCurrentIndex(d.loc_source.findData(sid))


def test_dialog_shows_fields_and_attribution_only_for_the_selected_source(tmp_path, qapp):
    _s, d = _dialog(tmp_path)
    assert d.loc_source.currentData() == "off"
    assert [d.loc_source.itemText(i) for i in range(d.loc_source.count())] == [x[1] for x in L.SOURCES]
    expect = {"off": (False, False, False, False), "ip2location_lite": (True, False, False, True),
              "ip2location_io": (False, True, False, True), "custom": (False, False, True, False)}
    for sid, (lite, io, custom, attr) in expect.items():
        _pick(d, sid)
        vis = (d.lite_panel.isVisibleTo(d), d.io_panel.isVisibleTo(d), d.custom_panel.isVisibleTo(d),
               d.loc_attr.isVisibleTo(d))
        assert vis == (lite, io, custom, attr), sid
        if attr:
            assert "ip2location" in d.loc_attr.text().lower() and "<a href=\"https://" in d.loc_attr.text()


def test_dialog_refuses_to_save_an_http_custom_url(tmp_path, qapp):
    s, d = _dialog(tmp_path)
    _pick(d, "custom")
    d.custom_url.setText("http://geo.example.com/{ip}")
    d.custom_map["city"].setText("city")
    assert d.custom_url_err.isVisibleTo(d) and "http://" in d.custom_url_err.text()
    d._save()
    assert SettingsStore(s.path).value.location_source == "off"
    assert not os.path.exists(s.path) or "geo.example.com" not in open(s.path, encoding="utf-8").read()


def test_dialog_stores_the_key_in_the_secure_store_not_the_settings_file(tmp_path, qapp):
    sec = MemorySecretStore()
    s, d = _dialog(tmp_path, secrets=sec)
    _pick(d, "ip2location_io")
    d.io_key.setText(KEY)
    d._save()
    assert sec.get(L.SECRET_IO_KEY) == KEY
    text = open(s.path, encoding="utf-8").read()
    assert KEY not in text and json.loads(text)["location_source"] == "ip2location_io"


def test_dialog_unavailable_secure_store_refuses_to_save(tmp_path, qapp):
    s, d = _dialog(tmp_path, secrets=MemorySecretStore(available=False))
    _pick(d, "ip2location_io")
    d.io_key.setText(KEY)
    d._save()
    assert d.io_err.isVisibleTo(d) and KEY not in d.io_err.text()
    assert SettingsStore(s.path).value.location_source == "off"


def test_dialog_lite_stale_warning(tmp_path, qapp):
    f = tmp_path / "db5.bin"
    f.write_bytes(b"x")
    old = time.time() - 45 * 86400
    os.utime(f, (old, old))
    _s, d = _dialog(tmp_path, location_source="ip2location_lite", location_lite_db=str(f))
    assert d.lite_warn.isVisibleTo(d) and "days old" in d.lite_warn.text()


# ------------------------------------------------------------------ literal keys in the Custom URL (#23 review)
def _save_custom(tmp_path, url):
    from ui.rc.settings_dialog import SettingsDialog
    s = store(tmp_path, lookups_allowed=True)
    d = SettingsDialog(s, secrets=MemorySecretStore())
    d.loc_source.setCurrentIndex(d.loc_source.findData("custom"))
    d.custom_url.setText(url)
    d.custom_map["city"].setText("city")
    d._save()
    saved = open(s.path, encoding="utf-8").read() if os.path.exists(s.path) else ""
    return s, d, saved


@pytest.mark.parametrize("url,secret", [
    ("https://user:secretpw@example.com/?ip={ip}", "secretpw"),
    ("https://tokenABC@example.com/?ip={ip}", "tokenABC"),
    ("https://example.com/geo?ip={ip}&key=secret123", "secret123"),
    ("https://example.com/geo?ip={ip}&api_key=secret456", "secret456"),
    ("https://example.com/geo?token=secret789&ip={ip}", "secret789"),
    ("https://example.com/geo?ip={ip}&Access_Token=secretABC", "secretABC"),
    ("https://example.com/geo?ip={ip}&appid=secretDEF", "secretDEF"),
])
def test_custom_url_with_literal_key_is_rejected_and_never_saved(tmp_path, qapp, url, secret, caplog):
    caplog.set_level(logging.DEBUG)
    assert validate_custom_url(url)
    assert secret not in validate_custom_url(url)
    http = FakeHttp(body=NESTED)
    with pytest.raises(LocationUnavailable) as e:
        CustomProvider(url, NESTED_MAP, http_get=http).lookup("203.0.113.9")
    assert http.calls == [] and secret not in str(e.value)
    _s, d, saved = _save_custom(tmp_path, url)
    assert d.custom_url_err.isVisibleTo(d) and "Key / value" in d.custom_url_err.text()
    assert secret not in d.custom_url_err.text()
    assert secret not in saved and "example.com" not in saved
    assert secret not in caplog.text
    d.close()


@pytest.mark.parametrize("url", [
    "https://example.com/geo?ip={ip}&key={key}",
    "https://example.com/geo?ip={ip}&api_key={key}",
    "https://example.com/geo?ip={ip}&format=json",
    "https://example.com/geo?ip={ip}&format=json&fields=country,city",
    "https://example.com/geo?ip={ip}&key=",
])
def test_custom_url_with_placeholder_or_benign_params_passes(url):
    assert validate_custom_url(url) == ""


def test_custom_url_with_placeholder_key_is_saved(tmp_path, qapp):
    s, d, saved = _save_custom(tmp_path, "https://example.com/geo?ip={ip}&key={key}&format=json")
    assert json.loads(saved)["location_custom_url"] == "https://example.com/geo?ip={ip}&key={key}&format=json"
    d.close()
