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
