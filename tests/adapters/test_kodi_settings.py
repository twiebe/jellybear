import pytest
import xbmcaddon

from jellybear.adapters.kodi.settings import KodiSettings
from jellybear.domain.model import SegmentKind, SegmentMode
from jellybear.domain.segments import DEFAULT_MODES


def test_segment_modes_from_the_integer_lists():
    xbmcaddon.Addon.SETTINGS.update({"segments.intro": "1", "segments.recap": "2",
                                     "segments.outro": "0", "segments.preview": "0",
                                     "segments.commercial": "2"})
    assert KodiSettings().segment_modes() == {
        SegmentKind.INTRO: SegmentMode.SKIP, SegmentKind.RECAP: SegmentMode.NOTHING,
        SegmentKind.OUTRO: SegmentMode.BUTTON, SegmentKind.PREVIEW: SegmentMode.BUTTON,
        SegmentKind.COMMERCIAL: SegmentMode.NOTHING}


def test_missing_or_odd_values_fall_back_to_the_defaults():
    xbmcaddon.Addon.SETTINGS.update({"segments.intro": "", "segments.recap": "7",
                                     "segments.outro": "x"})
    assert KodiSettings().segment_modes() == DEFAULT_MODES


def test_reads_the_current_values_each_time():
    s = KodiSettings()
    assert s.segment_modes()[SegmentKind.INTRO] is SegmentMode.BUTTON
    xbmcaddon.Addon.SETTINGS["segments.intro"] = "1"
    assert s.segment_modes()[SegmentKind.INTRO] is SegmentMode.SKIP


def test_max_bitrate_in_mbit_and_none_for_no_limit():
    s = KodiSettings()
    assert s.max_bitrate() is None                      # not set: no limit
    xbmcaddon.Addon.SETTINGS["playback.max_bitrate"] = "0"
    assert s.max_bitrate() is None
    xbmcaddon.Addon.SETTINGS["playback.max_bitrate"] = "20"
    assert s.max_bitrate() == 20_000_000
    xbmcaddon.Addon.SETTINGS["playback.max_bitrate"] = "x"
    assert s.max_bitrate() is None


def test_bookmarks_backed_up_unless_set_off():
    s = KodiSettings()
    assert s.backup_bookmarks()
    xbmcaddon.Addon.SETTINGS["bookmarks.server"] = "false"
    assert not s.backup_bookmarks()
    xbmcaddon.Addon.SETTINGS["bookmarks.server"] = "true"
    assert s.backup_bookmarks()


def test_preload_images_on_unless_set_off():
    s = KodiSettings()
    assert s.preload_images() is True
    xbmcaddon.Addon.SETTINGS["library.preload_images"] = "false"
    assert s.preload_images() is False
    xbmcaddon.Addon.SETTINGS["library.preload_images"] = "true"
    assert s.preload_images() is True


@pytest.mark.parametrize("stored, workers", [(None, 4), ("2", 2), ("0", 1), ("99", 8), ("x", 4)])
def test_preload_workers_default_and_clamp(stored, workers):
    if stored is not None:
        xbmcaddon.Addon.SETTINGS["library.preload_workers"] = stored
    assert KodiSettings().preload_workers() == workers
