"""Visual feedback of the art precacher (spec 2026-12-19-art-precache-workers-design.md)."""
from fakes import FakeUi
from jellybear.app.art_progress import ART_PROGRESS_MIN, ArtProgress
from jellybear.domain.gate import KodiState


def st(**kw):
    base = dict(video_playing=False, playing=None, modal_dialog=False, idle_seconds=0,
                screensaver=False, seconds_since_stop=999.0)
    base.update(kw)
    return KodiState(**base)


class FakePrecacher:
    def __init__(self):
        self.snap = None

    def progress(self):
        return self.snap


class FakeWindow:
    def __init__(self):
        self.props, self.sets = {}, 0

    def setProperty(self, key, value):
        self.sets += 1
        self.props[key] = value

    def clearProperty(self, key):
        self.props.pop(key, None)


class Rig:
    def __init__(self):
        self.pre, self.ui, self.win = FakePrecacher(), FakeUi(), FakeWindow()
        self.state = st()
        self.t = 0.0
        self.progress = ArtProgress(self.pre, self.ui, self.win, lambda: self.state,
                                    lambda done, total: "Bilder: %d von %d" % (done, total),
                                    "Jellybear", lambda: self.t)

    def tick(self, sync_showing=False, after=1.0):
        self.t += after
        self.progress.tick(sync_showing)


def test_a_big_run_shows_its_own_bar():
    r = Rig()
    r.pre.snap = (50, ART_PROGRESS_MIN * 2)
    r.tick()
    assert r.ui.shown == [("Jellybear", 25, "Bilder: 50 von 200")]


def test_a_small_run_shows_no_bar_but_the_properties():
    r = Rig()
    r.pre.snap = (3, ART_PROGRESS_MIN - 1)
    r.tick()
    assert r.ui.shown == []
    assert r.win.props == {"jellybear.precache.active": "true",
                           "jellybear.precache.done": "3",
                           "jellybear.precache.total": str(ART_PROGRESS_MIN - 1),
                           "jellybear.precache.percent": "3"}


def test_the_end_of_a_run_closes_the_bar_and_clears_the_properties():
    r = Rig()
    r.pre.snap = (10, 200)
    r.tick()
    r.pre.snap = None
    r.tick()
    assert r.ui.closed == 1
    assert r.win.props == {}


def test_while_the_sync_shows_its_bar_the_precacher_adds_a_note_instead():
    r = Rig()
    r.pre.snap = (10, 200)
    r.tick(sync_showing=True)
    assert r.ui.shown == [] and r.ui.closed == 0
    assert r.progress.note() == "Bilder: 10 von 200"
    r.pre.snap = (10, 20)
    assert r.progress.note() == ""


def test_shown_over_a_dialog_hidden_while_a_video_plays():
    r = Rig()
    r.pre.snap = (10, 200)
    r.state = st(modal_dialog=True)
    r.tick()
    assert len(r.ui.shown) == 1
    r.state = st(video_playing=True)
    r.tick()
    assert r.ui.closed == 1 and len(r.ui.shown) == 1
    r.state = st()
    r.tick()
    assert len(r.ui.shown) == 2


def test_at_most_once_a_second():
    r = Rig()
    r.pre.snap = (10, 200)
    r.tick()
    r.pre.snap = (11, 200)
    r.tick(after=0.4)
    assert len(r.ui.shown) == 1
    r.tick(after=0.6)
    assert r.ui.shown[-1][2] == "Bilder: 11 von 200"


def test_unchanged_properties_are_not_set_again():
    r = Rig()
    r.pre.snap = (3, 9)
    r.tick()
    sets = r.win.sets
    r.tick()
    assert r.win.sets == sets


def test_close_clears_the_properties_and_the_bar():
    r = Rig()
    r.pre.snap = (10, 200)
    r.tick()
    r.progress.close()
    assert r.win.props == {} and r.ui.closed == 1


def test_runs_one_after_another_count_on_without_going_back():
    r = Rig()
    r.pre.snap = (40, 60)
    r.tick()
    r.pre.snap = (5, 60)            # the sync's next page started a new run
    r.tick()
    assert r.ui.shown[-1][2] == "Bilder: 65 von 120"
    r.pre.snap = None               # between two pages
    r.tick()
    r.pre.snap = (1, 50)
    r.tick()
    assert r.ui.shown[-1][2] == "Bilder: 121 von 170"


def test_the_count_starts_over_after_a_quiet_while():
    r = Rig()
    r.pre.snap = (150, 150)
    r.tick()
    r.pre.snap = None
    r.tick(after=30)
    r.pre.snap = (1, 120)
    r.tick()
    assert r.ui.shown[-1][2] == "Bilder: 1 von 120"
