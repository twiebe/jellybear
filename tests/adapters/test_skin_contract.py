"""The segments of the playing item as Home window properties for a skin with its own skip
buttons (Nightcity's docs/segments.md)."""
import json

import xbmc
import xbmcgui

from jellybear.adapters.kodi.skin_contract import SkinContract
from jellybear.domain.model import Segment, SegmentKind

K = SegmentKind
ITEM_ID = "9d1f25abc44793dca0ff882455d669cc"


def _home():
    return xbmcgui.Window(10000)


def _props():
    return dict(xbmcgui._WINDOW_PROPS.get(10000, {}))


def _notifications():
    return [json.loads(r) for r in xbmc.JSONRPC]


def test_properties_name_the_first_segment_of_each_kind_with_dot_decimals():
    contract = SkinContract(_home())
    contract.publish(ITEM_ID, [
        Segment(K.RECAP, 0.0, 45.25), Segment(K.INTRO, 45.5, 135.5),
        Segment(K.COMMERCIAL, 900.0, 930.0), Segment(K.COMMERCIAL, 600.0, 630.0),
        Segment(K.OUTRO, 2458.0, 2520.1234)])
    assert _props() == {
        "segments.provider": "plugin.video.jellybear",
        "segments.item": ITEM_ID,
        "segments.recap.start": "0",
        "segments.recap.end": "45.25",
        "segments.intro.start": "45.5",
        "segments.intro.end": "135.5",
        "segments.commercial.start": "600",     # the first of two
        "segments.commercial.end": "630",
        "segments.outro.start": "2458",
        "segments.outro.end": "2520.123",
    }


def test_the_skin_hears_once_the_properties_are_set_also_without_segments():
    contract = SkinContract(_home())
    contract.publish(ITEM_ID, [])
    assert _props() == {"segments.provider": "plugin.video.jellybear",
                        "segments.item": ITEM_ID}
    (request,) = _notifications()
    assert request["method"] == "JSONRPC.NotifyAll"
    assert request["params"] == {"sender": "plugin.video.jellybear", "message": "segments"}


def test_publish_replaces_the_item_before_but_keeps_the_skin_s_own_property():
    home = _home()
    home.setProperty("segments.skin", "skin.nightcity")
    contract = SkinContract(home)
    contract.publish("before", [Segment(K.INTRO, 1.0, 2.0), Segment(K.OUTRO, 3.0, 4.0)])
    contract.publish(ITEM_ID, [Segment(K.OUTRO, 5.0, 6.0)])
    assert _props() == {"segments.skin": "skin.nightcity",
                        "segments.provider": "plugin.video.jellybear",
                        "segments.item": ITEM_ID,
                        "segments.outro.start": "5", "segments.outro.end": "6"}


def test_clear_if_ours_drops_our_properties_only():
    home = _home()
    home.setProperty("segments.skin", "skin.nightcity")
    contract = SkinContract(home)
    contract.publish(ITEM_ID, [Segment(K.INTRO, 1.0, 2.0)])
    contract.clear_if_ours()
    assert _props() == {"segments.skin": "skin.nightcity"}

    home.setProperty("segments.provider", "plugin.video.jellycon")
    home.setProperty("segments.outro.start", "525")
    contract.clear_if_ours()
    assert _props() == {"segments.skin": "skin.nightcity",
                        "segments.provider": "plugin.video.jellycon",
                        "segments.outro.start": "525"}


def test_skin_handles_segments_only_while_it_is_active(monkeypatch):
    home = _home()
    contract = SkinContract(home)
    monkeypatch.setattr(xbmc, "getSkinDir", lambda: "skin.nightcity")
    assert not contract.handles()

    home.setProperty("segments.skin", "skin.nightcity")
    assert contract.handles()

    monkeypatch.setattr(xbmc, "getSkinDir", lambda: "skin.estuary")
    assert not contract.handles()
