"""The art sweep of the service loop (docs/superpowers/specs/2026-12-19-art-precache-workers-design.md)."""
import pytest

from jellybear.ports.library_store import StoreBusy
from test_service_loop import Rig


class FakePrecacher:
    def __init__(self):
        self.added, self.swept_at, self.due = [], [], True

    def add(self, urls):
        self.added.append(list(urls))

    def sweep_due(self, now):
        return self.due

    def swept(self, now, failed=False):
        self.swept_at.append((now, failed))
        self.due = False


class FakeArtProgress:
    def __init__(self):
        self.ticks, self.closed = [], 0

    def close(self):
        self.closed += 1

    def tick(self, sync_showing):
        self.ticks.append(sync_showing)


class ArtRig(Rig):
    def __init__(self, tmp_path, art=("http://jf/a", "http://jf/b"), **kw):
        self.precacher = FakePrecacher()
        self.art_progress = FakeArtProgress()
        self.art = art
        super().__init__(tmp_path, **kw)
        self.on_sync = self.give_art

    def give_art(self, sync):
        def art_urls():
            if isinstance(self.art, Exception):
                raise self.art
            return list(self.art)
        sync.art_urls = art_urls

    def service_kw(self):
        return {"precacher": self.precacher, "art_progress": self.art_progress}


@pytest.fixture
def art_rig(tmp_path):
    r = ArtRig(tmp_path)
    yield r
    r.mapping.close()


def started(r):
    for sync in r.syncs:
        r.give_art(sync)
    return r.started()


def test_art_sweep_runs_once_after_start(art_rig):
    started(art_rig)
    art_rig.service.cycle()
    art_rig.service.cycle()
    assert art_rig.precacher.added == [["http://jf/a", "http://jf/b"]]
    assert len(art_rig.precacher.swept_at) == 1


def test_art_sweep_again_when_due(art_rig):
    started(art_rig)
    art_rig.service.cycle()
    art_rig.precacher.due = True
    art_rig.service.cycle()
    assert len(art_rig.precacher.added) == 2


def test_art_sweep_waits_for_a_busy_store(art_rig):
    started(art_rig)
    art_rig.art = StoreBusy("locked")
    art_rig.service.cycle()
    assert art_rig.precacher.added == [] and art_rig.precacher.swept_at == []
    art_rig.art = ("http://jf/a",)
    art_rig.clock.advance(60)
    art_rig.service.cycle()
    assert art_rig.precacher.added == [["http://jf/a"]]


def test_a_failing_sweep_does_not_repeat_every_cycle(art_rig):
    started(art_rig)
    art_rig.art = RuntimeError("sql")
    art_rig.service.cycle()
    art_rig.service.cycle()
    assert art_rig.precacher.added == []
    assert [failed for _, failed in art_rig.precacher.swept_at] == [True]


def test_no_sweep_with_sync_off(tmp_path):
    r = ArtRig(tmp_path, sync_enabled=False)
    try:
        r.started()
        r.service.cycle()
        assert r.precacher.added == []
    finally:
        r.mapping.close()


def test_each_cycle_ticks_the_art_progress_with_the_syncs_bar(art_rig):
    started(art_rig)
    art_rig.sync.showing = True
    art_rig.service.cycle()
    art_rig.sync.showing = False
    art_rig.service.cycle()
    assert art_rig.art_progress.ticks[-2:] == [True, False]


def test_the_pump_inside_a_sync_ticks_it_too(art_rig):
    started(art_rig)
    art_rig.sync.showing = True
    art_rig.service._pump()
    assert art_rig.art_progress.ticks == [True]


def test_stop_takes_the_art_progress_down(art_rig):
    started(art_rig)
    art_rig.service.stop()
    assert art_rig.art_progress.closed == 1
