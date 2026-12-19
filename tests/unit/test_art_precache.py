from dataclasses import replace

from fakes import raw_item, server_items
from jellybear.app.art_precache import PrecacheReport, precache
from jellybear.domain.model import ItemKind


def item(item_id="m1", kind=ItemKind.MOVIE, **art):
    base = server_items([raw_item(item_id)])[0].item
    return replace(base, kind=kind, artwork=dict(art))


class FakeCache:
    def __init__(self, known=(), broken=()):
        self.known, self.broken, self.calls = set(known), set(broken), []

    def cache(self, url):
        self.calls.append(url)
        if url in self.broken:
            raise OSError("404")
        return url not in self.known


class FakeTime:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        self.t += 0.5
        return self.t


def run(items, cache, stop=lambda: False):
    return precache(items, cache, stop, FakeTime().monotonic)


def test_caches_the_listed_art_of_video_items_in_order():
    cache = FakeCache()
    report = run([item(icon="http://s/i", clearlogo="http://s/l", fanart="http://s/f",
                       poster="http://s/p")], cache)
    assert cache.calls == ["http://s/p", "http://s/f", "http://s/l"]
    assert report.images == 3


def test_skips_music_and_non_http_art():
    cache = FakeCache()
    report = run([item("a1", ItemKind.AUDIO, poster="http://s/a"),
                  item("m1", poster="image://DefaultVideo.png/", fanart="/storage/f.jpg")], cache)
    assert cache.calls == [] and report.images == 0


def test_a_url_shared_by_several_items_is_cached_once():
    cache = FakeCache()
    run([item("s1", ItemKind.SEASON, fanart="http://s/show"),
         item("e1", ItemKind.EPISODE, fanart="http://s/show")], cache)
    assert cache.calls == ["http://s/show"]


def test_counts_new_and_failed():
    cache = FakeCache(known={"http://s/p"}, broken={"http://s/l"})
    report = run([item(poster="http://s/p", fanart="http://s/f", clearlogo="http://s/l")], cache)
    assert (report.images, report.new, report.failed) == (3, 1, 1)


def test_stop_is_checked_before_each_image():
    cache = FakeCache()
    checks = iter([False, True, True])
    report = run([item(poster="http://s/p", fanart="http://s/f")], cache, lambda: next(checks))
    assert cache.calls == ["http://s/p"] and report.stopped is True


def test_line():
    assert PrecacheReport(12, 9, 1, 3.25, False).line() == \
        "art precache: 12 images, 9 new, 1 failed in 3.2 s"
    assert PrecacheReport(12, 9, 1, 3.25, True).line().endswith(", stopped")


def test_three_failures_in_a_row_stop_the_page():
    urls = ["http://s/%d" % i for i in range(5)]
    cache = FakeCache(broken=set(urls))
    report = run([item("m%d" % i, poster=u) for i, u in enumerate(urls)], cache)
    assert len(cache.calls) == 3 and report.stopped is True and report.failed == 3


def test_a_success_resets_the_failures_in_a_row():
    urls = ["http://s/%d" % i for i in range(5)]
    cache = FakeCache(broken={urls[0], urls[1], urls[3], urls[4]})
    report = run([item("m%d" % i, poster=u) for i, u in enumerate(urls)], cache)
    assert len(cache.calls) == 5 and report.stopped is False
