"""The dish segment's ribbon name: user-set in Settings, else the hop owner's (ASN) short name, else DISH."""

import json
from types import SimpleNamespace

import pytest

from core.rc.controller import RcController
from core.rc.model import SEG_DISH, SEG_GATEWAY, SEG_INTERNET, HopView, PathSnapshot, owner_short_name
from core.rc.settings import RcSettings, SettingsStore


@pytest.mark.parametrize("asn,name,want", [
    (14593, "SPACEX-STARLINK, US", "STARLINK"),        # known owner reads better than its registry name
    (7922, "COMCAST-7922, US", "COMCAST"),
    (7018, "ATT-INTERNET4, US", "ATT"),
    (13335, "CLOUDFLARENET, US", "CLOUDFLARENET"),
    (1, "Deutsche Telekom AG, DE", "DEUTSCHE"),
    (1, "", ""),
    (None, "", ""),
])
def test_owner_short_name(asn, name, want):
    assert owner_short_name(asn, name) == want


def _snap(*hops):
    return PathSnapshot(ts=0.0, target="1.1.1.1", hops=[HopView(ttl=0, ip="192.168.1.2", segment="pc"), *hops])


def _labels(settings: RcSettings, snap, names=None):
    names = names or {"206.224.69.168": "SPACEX-STARLINK, US", "68.85.1.1": "COMCAST-7922, US"}
    fake = SimpleNamespace(settings=SimpleNamespace(value=settings), _owner_names={}, facts=None,
                           owner_name=lambda ip: names.get(ip, ""), research=SimpleNamespace(cached_asn_name=lambda ip: names.get(ip, "")))
    return RcController.segment_labels(fake, snap)


def test_user_label_wins_and_is_shown_in_ribbon_caps():
    snap = _snap(HopView(ttl=2, ip="206.224.69.168", segment=SEG_DISH, asn=14593))
    snap.segment_labels = _labels(RcSettings(dish_label="Starlink"), snap)
    assert snap.segment_name(SEG_DISH) == "STARLINK"
    snap.segment_labels = _labels(RcSettings(dish_label="My ISP"), snap)
    assert snap.segment_name(SEG_DISH) == "MY ISP"
    assert snap.segment_name(SEG_GATEWAY) == "GATEWAY" and snap.segment_name(SEG_INTERNET) == "INTERNET"


def test_blank_label_follows_the_dish_hop_owner_then_first_owned_hop_then_dish():
    snap = _snap(HopView(ttl=1, ip="192.168.1.1", segment=SEG_GATEWAY),
                 HopView(ttl=2, ip="100.64.0.1", segment=SEG_DISH),
                 HopView(ttl=3, ip="206.224.69.168", segment=SEG_DISH, asn=14593))
    snap.segment_labels = _labels(RcSettings(), snap)
    assert snap.segment_name(SEG_DISH) == "STARLINK"
    # no owned hop on the dish side: the first identified hop past the gateway names the provider
    snap = _snap(HopView(ttl=2, ip="100.64.0.1", segment=SEG_DISH),
                 HopView(ttl=3, ip="68.85.1.1", segment=SEG_INTERNET, asn=7922))
    snap.segment_labels = _labels(RcSettings(), snap)
    assert snap.segment_name(SEG_DISH) == "COMCAST"
    # nothing identified (lookups off): the built-in name
    snap = _snap(HopView(ttl=2, ip="100.64.0.1", segment=SEG_DISH))
    snap.segment_labels = _labels(RcSettings(), snap)
    assert snap.segment_name(SEG_DISH) == "DISH"


def test_dish_label_persists_and_is_trimmed(tmp_path):
    p = str(tmp_path / "s.json")
    s = SettingsStore(p)
    assert s.value.dish_label == ""
    s.value.dish_label = "Starlink"
    s.save()
    assert SettingsStore(p).value.dish_label == "Starlink"
    json.dump({"dish_label": "  " + "x" * 50 + "  "}, open(p, "w"))
    assert SettingsStore(p).value.dish_label == "x" * 20
    json.dump({"dish_label": 5}, open(p, "w"))                  # wrong type falls back to automatic
    assert SettingsStore(p).value.dish_label == ""
