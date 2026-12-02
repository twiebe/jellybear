"""Media segments: which go to the skin, which are skipped, and the service that does it.
Ported from jellyfin-kodi tests/test_skin_segments.py and tests/test_skip_to_end.py."""
import json

import pytest
import xbmc
import xbmcgui

from jellybear.adapters.kodi.skin_contract import SkinContract
from jellybear.app.playback_service import Resolved
from jellybear.app.segment_service import END_SEEK, SegmentService
from jellybear.domain import segments
from jellybear.domain.model import ItemRef, Segment, SegmentKind, SegmentMode
from fakes import FakeMediaServer

K = SegmentKind
B, S, N = SegmentMode.BUTTON, SegmentMode.SKIP, SegmentMode.NOTHING
ITEM_ID = "9d1f25abc44793dca0ff882455d669cc"
REF = ItemRef("c1", ITEM_ID)
RESOLVED = Resolved("http://srv/Videos/x/stream?ApiKey=t", [], "session", "DirectStream", "src")
# A /MediaSegments/<id> answer of Jellyfin 10.10 with the Intro Skipper plugin
RECORDED = [
    {"Type": "Recap", "StartTicks": 0, "EndTicks": 452500000},
    {"Type": "Intro", "StartTicks": 455000000, "EndTicks": 1355000000},
    {"Type": "Commercial", "StartTicks": 9000000000, "EndTicks": 9300000000},
    {"Type": "Commercial", "StartTicks": 6000000000, "EndTicks": 6300000000},
    {"Type": "Outro", "StartTicks": 24580000000, "EndTicks": 25200000000},
]
ALL_BUTTONS = {kind: B for kind in K}
ALL_OFF = {kind: N for kind in K}


def test_defaults_match_design():
    assert segments.DEFAULT_MODES == {K.INTRO: B, K.RECAP: B, K.OUTRO: B,
                                      K.PREVIEW: N, K.COMMERCIAL: S}


# decide

SEGS = [Segment(K.RECAP, 0.0, 45.25), Segment(K.INTRO, 45.5, 135.5),
        Segment(K.PREVIEW, 2520.0, 2530.0), Segment(K.COMMERCIAL, 600.0, 630.0),
        Segment(K.OUTRO, 2458.0, 2520.0)]


def test_decide_with_the_defaults():
    for_skin, auto = segments.decide(SEGS, segments.DEFAULT_MODES, True)
    assert [s.kind for s in for_skin] == [K.RECAP, K.INTRO, K.OUTRO]
    assert [s.kind for s in auto] == [K.COMMERCIAL]


def test_buttons_go_nowhere_without_a_skin_that_handles_them():
    for_skin, auto = segments.decide(SEGS, segments.DEFAULT_MODES, False)
    assert for_skin == [] and [s.kind for s in auto] == [K.COMMERCIAL]


def test_a_kind_without_a_mode_takes_the_default():
    for_skin, auto = segments.decide(SEGS, {K.INTRO: S}, True)
    assert [s.kind for s in for_skin] == [K.RECAP, K.OUTRO]
    assert [s.kind for s in auto] == [K.INTRO, K.COMMERCIAL]


def test_invalid_segments_are_dropped():
    bad = [Segment(K.INTRO, 20.0, 10.0), Segment(K.COMMERCIAL, 5.0, 5.0)]
    assert segments.decide(bad, ALL_BUTTONS, True) == ([], [])


# skip_target

def test_skip_target_is_the_segment_end():
    assert segments.skip_target(Segment(K.INTRO, 45.5, 135.5), 2520.5) == 135.5


def test_skip_target_near_the_end_is_the_runtime():
    assert segments.skip_target(Segment(K.OUTRO, 2458.0, 2519.5), 2520.5) == 2520.5
    assert segments.skip_target(Segment(K.OUTRO, 2458.0, 2530.0), 2520.5) == 2520.5


def test_skip_target_without_a_runtime_is_the_segment_end():
    assert segments.skip_target(Segment(K.OUTRO, 2458.0, 2520.0), 0.0) == 2520.0


# the service

class FakePlayer:
    def __init__(self, runtime=2520.5):
        self.total = runtime
        self.seeks = []
        self.calls = []                 # playnext/stop: never used by a skip

    def runtime(self):
        return self.total

    def seek(self, seconds):
        self.seeks.append(seconds)

    def playnext(self):
        self.calls.append("playnext")

    def stop(self):
        self.calls.append("stop")


class Rig:
    def __init__(self, modes=ALL_BUTTONS, skin_handles=True):
        self.window = xbmcgui.Window(10000)
        if skin_handles:
            self.window.setProperty("segments.skin", xbmc.getSkinDir())
        self.server = FakeMediaServer()
        self.server.segment_raws[ITEM_ID] = RECORDED
        self.player = FakePlayer()
        self.modes = dict(modes)
        self.service = SegmentService(lambda cid: self.server, SkinContract(self.window),
                                      self.player, modes=lambda: self.modes)

    def home(self):
        return {k: v for k, v in xbmcgui._WINDOW_PROPS.get(10000, {}).items()
                if k != "segments.skin"}

    def start(self, ref=REF, runtime=2520.5):
        self.service.started(ref, RESOLVED, runtime)


def notifications():
    return [json.loads(r)["params"] for r in xbmc.JSONRPC
            if json.loads(r)["method"] == "JSONRPC.NotifyAll"]


def test_segments_load_with_buttons():
    rig = Rig()
    rig.start()
    home = rig.home()
    assert home["segments.item"] == ITEM_ID
    assert home["segments.intro.end"] == "135.5"
    assert home["segments.outro.start"] == "2458"
    assert ("segments", ITEM_ID) in rig.server.calls


def test_only_kinds_with_a_button_go_to_the_skin():
    """Off: no button. Auto skip: the add-on skips itself, a button would flash up."""
    rig = Rig()
    rig.modes.update({K.INTRO: N, K.OUTRO: S})
    rig.start()
    home = rig.home()
    assert "segments.intro.start" not in home and "segments.outro.start" not in home
    assert home["segments.recap.end"] == "45.25"
    assert home["segments.commercial.start"] == "600"
    # auto skip still knows the credits
    rig.service.position(2460.0)
    assert rig.player.seeks == [2520.5 - END_SEEK]


def test_every_kind_off_tells_the_skin_of_none():
    rig = Rig(ALL_OFF)
    rig.start()
    assert rig.home() == {"segments.provider": "plugin.video.jellybear",
                          "segments.item": ITEM_ID}
    assert notifications() == [{"sender": "plugin.video.jellybear", "message": "segments"}]


def test_a_failed_fetch_still_tells_the_skin():
    rig = Rig()
    rig.server.fail_on["segments"] = RuntimeError("offline")
    rig.start()                             # logged, not raised
    assert rig.home() == {"segments.provider": "plugin.video.jellybear",
                          "segments.item": ITEM_ID}
    assert len(notifications()) == 1


def test_the_next_item_drops_the_properties_before_its_fetch():
    rig = Rig()
    rig.start()
    seen = {}
    fetch = rig.server.segments

    def segments_of(item_id):
        seen.update(rig.home())
        return fetch(item_id)

    rig.server.segments = segments_of
    rig.start(ItemRef("c1", "next"))
    assert seen == {}
    assert rig.home() == {"segments.provider": "plugin.video.jellybear",
                          "segments.item": "next"}


def test_stop_drops_the_properties():
    rig = Rig()
    rig.start()
    rig.service.stopped()
    assert rig.home() == {}
    assert rig.window.getProperty("segments.skin") == xbmc.getSkinDir()


def test_stop_leaves_another_add_on_s_properties():
    """JellyCon or PlexKodiConnect set them for their own playback."""
    rig = Rig()
    rig.window.setProperty("segments.provider", "plugin.video.jellycon")
    rig.window.setProperty("segments.outro.start", "525")
    rig.service.stopped()
    assert rig.home() == {"segments.provider": "plugin.video.jellycon",
                          "segments.outro.start": "525"}


def test_each_segment_is_skipped_at_most_once():
    rig = Rig({kind: S for kind in K})
    rig.start()
    rig.service.position(50.0)
    assert rig.player.seeks == [135.5]
    rig.service.position(60.0)              # the user went back into the intro
    rig.service.position(136.0)
    assert rig.player.seeks == [135.5]
    rig.service.position(610.0)
    assert rig.player.seeks == [135.5, 630.0]


def test_no_skip_outside_a_segment_or_after_the_stop():
    rig = Rig({kind: S for kind in K})
    rig.start()
    rig.service.position(300.0)
    rig.service.stopped()
    rig.service.position(50.0)
    assert rig.player.seeks == []


def test_the_next_item_skips_its_own_segments_again():
    rig = Rig({kind: S for kind in K})
    rig.server.segment_raws["next"] = RECORDED
    rig.start()
    rig.service.position(50.0)
    rig.start(ItemRef("c1", "next"))
    rig.service.position(50.0)
    assert rig.player.seeks == [135.5, 135.5]


@pytest.mark.parametrize("last", (False, True))
def test_skip_to_the_end_lets_the_file_end(last):
    """Also on the last item: a stop or playnext would leave a resume point in Kodi instead
    of watched, and other add-ons would see a stop. Seek just before the end and let the
    file end there; Kodi plays the next item of the playlist, if there is one. The service
    never looks at the playlist, so the last item takes the same path."""
    rig = Rig({kind: S for kind in K})
    rig.server.segment_raws[ITEM_ID] = [
        {"Type": "Outro", "StartTicks": 24580000000, "EndTicks": 25200000000}]
    rig.start()
    rig.service.position(2470.0)
    assert rig.player.seeks == [2520.5 - END_SEEK]
    assert rig.player.calls == []
    # the skin hides the skip buttons at once, not when the next item starts
    assert rig.home() == {}


def test_a_short_segment_at_the_end_is_not_skipped_backwards():
    rig = Rig({kind: S for kind in K})
    rig.server.segment_raws[ITEM_ID] = [
        {"Type": "Outro", "StartTicks": 25190000000, "EndTicks": 25205000000}]
    rig.start()
    rig.service.position(2519.2)
    assert rig.player.seeks == [2519.0]


def test_skip_before_the_end_seeks():
    rig = Rig({kind: S for kind in K})
    rig.start()
    rig.service.position(50.0)
    assert rig.player.seeks == [135.5]
    assert rig.home()["segments.item"] == ITEM_ID


@pytest.mark.parametrize("runtime", (None, 0.0))
def test_without_a_runtime_from_the_player_the_started_one_counts(runtime):
    rig = Rig({kind: S for kind in K})
    rig.player.total = runtime
    rig.start(runtime=2520.5)
    rig.service.position(2470.0)
    assert rig.player.seeks == [2520.5 - END_SEEK]
