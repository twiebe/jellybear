import threading
import time
from dataclasses import replace

from fakes import raw_item, server_items
from jellybear.app import art_precache
from jellybear.app.art_precache import ArtPrecacher, PrecacheReport, art_urls
from jellybear.domain.model import ItemKind


def item(item_id="m1", kind=ItemKind.MOVIE, **art):
    base = server_items([raw_item(item_id)])[0].item
    return replace(base, kind=kind, artwork=dict(art))


class FakeCache:
    def __init__(self, known=(), broken=(), delay=0.0):
        self.known, self.broken, self.delay = set(known), set(broken), delay
        self.calls, self.listed = [], 0
        self.lock = threading.Lock()

    def cached_urls(self):
        self.listed += 1
        return set(self.known)

    def cache(self, url):
        with self.lock:
            self.calls.append(url)
        if self.delay:
            time.sleep(self.delay)
        if url in self.broken:
            raise OSError("404")
        return url not in self.known


class FakeTime:
    def __init__(self):
        self.t = 100.0

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def rig(cache=None, may_run=lambda: True, workers=4):
    cache = cache or FakeCache()
    clock = FakeTime()
    pre = ArtPrecacher(cache, may_run, workers=workers, monotonic=clock.monotonic,
                       sleep=clock.sleep, spawn=lambda target: None)
    return pre, cache, clock


def logged(caplog, run):
    caplog.set_level("INFO")
    art_precache.LOG.addHandler(caplog.handler)
    try:
        run()
    finally:
        art_precache.LOG.removeHandler(caplog.handler)
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("art precache:")]


def test_art_urls_keeps_order_kinds_and_http():
    urls = art_urls([item(icon="http://s/i", clearlogo="http://s/l", fanart="http://s/f",
                          poster="http://s/p"),
                     item("a1", ItemKind.AUDIO, poster="http://s/a"),
                     item("m2", poster="image://DefaultVideo.png/", fanart="/storage/f.jpg"),
                     item("e1", ItemKind.EPISODE, fanart="http://s/f")])
    assert urls == ["http://s/p", "http://s/f", "http://s/l"]


def test_known_urls_cost_no_call():
    pre, cache, _ = rig(FakeCache(known={"http://s/p"}))
    pre.add(["http://s/p", "http://s/f"])
    pre.drain()
    assert cache.calls == ["http://s/f"] and cache.listed == 1


def test_new_urls_are_cached_once_even_when_added_twice():
    pre, cache, _ = rig()
    pre.add(["http://s/p", "http://s/f"])
    pre.add(["http://s/f", "http://s/p", "http://s/l"])
    pre.drain()
    assert cache.calls == ["http://s/p", "http://s/f", "http://s/l"]


def test_paused_keeps_the_queue_and_goes_on():
    allowed = {"on": False}
    pre, cache, _ = rig(may_run=lambda: allowed["on"])
    pre.add(["http://s/p", "http://s/f"])
    pre.drain()
    assert cache.calls == []
    allowed["on"] = True
    pre.drain()
    assert cache.calls == ["http://s/p", "http://s/f"]


def test_three_failures_in_a_row_drop_the_run_and_make_a_sweep_due(caplog):
    urls = ["http://s/%d" % i for i in range(5)]
    pre, cache, clock = rig(FakeCache(broken=set(urls)))
    pre.swept(clock.monotonic())
    assert not pre.sweep_due(clock.monotonic())

    def run():
        pre.add(urls)
        pre.drain()
    found = logged(caplog, run)
    assert len(cache.calls) == 3
    assert found[0].endswith(", stopped")
    assert not pre.sweep_due(clock.monotonic() + art_precache.SWEEP_RETRY - 1)
    assert pre.sweep_due(clock.monotonic() + art_precache.SWEEP_RETRY)


def test_a_success_resets_the_failures_in_a_row():
    urls = ["http://s/%d" % i for i in range(5)]
    pre, cache, _ = rig(FakeCache(broken={urls[0], urls[1], urls[3], urls[4]}))
    pre.add(urls)
    pre.drain()
    assert len(cache.calls) == 5


def test_a_sweep_is_due_at_start_only():
    pre, _, clock = rig()
    assert pre.sweep_due(clock.monotonic())
    pre.swept(clock.monotonic())
    assert not pre.sweep_due(clock.monotonic() + 10 ** 6)


def test_report_line_counts_new_per_second_without_paused_time(caplog):
    allowed = {"on": False}
    pre, cache, clock = rig(FakeCache(known={"http://s/k"}),
                            may_run=lambda: allowed["on"])
    plain = cache.cache

    def slow(url):
        clock.t += 1.0
        return plain(url)
    cache.cache = slow

    def run():
        pre.add(["http://s/k", "http://s/a", "http://s/b"])
        pre.drain()                     # paused: nothing counted
        clock.t += 50
        allowed["on"] = True
        pre.drain()
    assert logged(caplog, run) == [
        "art precache: 3 images, 2 new, 0 failed, 4 workers in 2.0 s (1.0 new/s)"]


def test_line():
    assert PrecacheReport(12, 9, 1, 4, 3.0, False).line() == \
        "art precache: 12 images, 9 new, 1 failed, 4 workers in 3.0 s (3.0 new/s)"
    assert PrecacheReport(1, 0, 0, 1, 0.0, True).line() == \
        "art precache: 1 images, 0 new, 0 failed, 1 workers in 0.0 s (0.0 new/s), stopped"


def test_a_failing_cache_list_means_nothing_known():
    cache = FakeCache()

    def broken():
        raise OSError("rpc")
    cache.cached_urls = broken
    pre, cache, _ = rig(cache)
    pre.add(["http://s/p"])
    pre.drain()
    assert cache.calls == ["http://s/p"]


def test_real_threads_cache_everything_and_stop_in_time():
    cache = FakeCache(delay=0.02)
    pre = ArtPrecacher(cache, lambda: True, workers=3)
    urls = ["http://s/%d" % i for i in range(30)]
    pre.add(urls)
    deadline = time.monotonic() + 5
    while len(cache.calls) < 30 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sorted(cache.calls) == sorted(urls)
    cache.delay = 0.3
    pre.add(["http://s/x%d" % i for i in range(30)])
    started = time.monotonic()
    pre.stop(1.0)
    assert time.monotonic() - started < 1.5
    assert len(cache.calls) < 60


def test_threads_get_a_small_stack_and_the_default_comes_back():
    def current():                      # stack_size() alone would set 0
        size = threading.stack_size()
        threading.stack_size(size)
        return size
    sizes = []
    before = current()
    pre = ArtPrecacher(FakeCache(), lambda: True, workers=2,
                       spawn=lambda target: sizes.append(current()))
    pre.add(["http://s/p"])
    pre.add(["http://s/f"])             # started once
    assert sizes == [256 * 1024] * 2
    assert current() == before
