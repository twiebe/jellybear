from jellybear.domain.gate import KodiState, is_idle, may_apply_user_data, may_show_progress, may_signal, may_write_metadata
from jellybear.domain.model import ItemRef

A = ItemRef("c", "a")
B = ItemRef("c", "b")


def st(**kw):
    base = dict(video_playing=False, playing=None, modal_dialog=False, idle_seconds=0, screensaver=False,
                seconds_since_stop=999.0)
    base.update(kw)
    return KodiState(**base)


def test_no_metadata_writes_during_video_and_5s_after():
    assert not may_write_metadata(st(video_playing=True, playing=A))
    assert not may_write_metadata(st(seconds_since_stop=4.9))
    assert may_write_metadata(st(seconds_since_stop=5.0))


def test_user_data_of_the_playing_item_is_held():
    s = st(video_playing=True, playing=A)
    assert not may_apply_user_data(s, A)
    assert may_apply_user_data(s, B)
    assert may_apply_user_data(st(), A)


def test_signal_blocked_by_video_or_modal_progress_by_video():
    assert may_signal(st())
    assert not may_signal(st(video_playing=True))
    assert not may_signal(st(modal_dialog=True))
    # the bar sits in a corner: also over an info page or a dialog, only not over a video
    assert may_show_progress(st()) and may_show_progress(st(modal_dialog=True))
    assert not may_show_progress(st(video_playing=True))


def test_idle_needs_no_video_and_120s_or_screensaver():
    assert not is_idle(st(idle_seconds=119))
    assert is_idle(st(idle_seconds=120))
    assert is_idle(st(screensaver=True))
    assert not is_idle(st(video_playing=True, idle_seconds=500, screensaver=True))
