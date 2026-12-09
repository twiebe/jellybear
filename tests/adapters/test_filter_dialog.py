import po

from jellybear.adapters.kodi import filter_dialog
from jellybear.domain import browse_filter as bf
from jellybear.domain.browse import BrowseEntry, Listing

BASE = "plugin://plugin.video.jellybear/browse/c1/p"
GET = po.lookup("en_gb")


def entry(iid, playcount=0, genres=()):
    return BrowseEntry("c1", iid, "Series", iid, True, "tvshow",
                       {"playcount": playcount, "genres": list(genres)}, (0.0, 0.0), {}, (), {})


WHOLE = Listing("tvshows", (entry("a", 0, ["Drama"]), entry("b", 1, ["Crime"]),
                            entry("c", 0, ["Crime", "Drama"])))


class Dialog:
    def __init__(self, selects, multis=()):
        self.selects, self.multis = list(selects), list(multis)
        self.seen = []

    def select(self, heading, lines, preselect=-1):
        self.seen.append(("select", heading, list(lines), preselect))
        return self.selects.pop(0)

    def multiselect(self, heading, options, preselect=None):
        self.seen.append(("multi", heading, list(options), list(preselect or [])))
        return self.multis.pop(0)


def offer(chosen=None):
    return bf.offer(WHOLE, BASE, chosen or {})


def test_the_group_list_shows_the_count_and_watched_first():
    d = Dialog([-1])
    assert filter_dialog.choose(offer(), WHOLE, d, GET) is None
    (_, heading, lines, at), = d.seen
    assert heading == "Filter" and at == 0
    assert lines == ["Show results: 3", "Watched state: Any", "Genre: Any", "Studio: Any"]


def test_pick_values_then_show():
    d = Dialog([1, 2, 0], [[0, 1], [1]])
    chosen = filter_dialog.choose(offer(), WHOLE, d, GET)
    assert chosen == {"watched": ("unwatched", "inprogress"), "genre": ("Drama",)}
    multi = d.seen[1]
    assert multi[1:] == ("Watched state", ["Unwatched", "In progress", "Watched"], [])
    assert d.seen[2][2][:3] == ["Show results: 2", "Watched state: Unwatched, In progress",
                                "Genre: Any"]
    assert d.seen[2][3] == 1                    # back on the group just set
    assert d.seen[3][1:] == ("Genre", ["Crime", "Drama"], [])
    assert d.seen[4][2][0] == "Show results: 2" and d.seen[4][2][-1] == "Clear filter"


def test_a_set_filter_is_preselected_and_cleared():
    d = Dialog([2, 4], [None])                  # genre, backed out of; then clear
    assert filter_dialog.choose(offer({"genre": ("Drama",)}), WHOLE, d, GET) == {}
    assert d.seen[1][2:] == (["Crime", "Drama"], [1])


def test_emptying_a_group_drops_it():
    d = Dialog([2, 0], [[]])
    assert filter_dialog.choose(offer({"genre": ("Drama",)}), WHOLE, d, GET) == {}


def test_value_labels():
    assert filter_dialog.value_label("res", "2160", GET) == "4K"
    assert filter_dialog.value_label("channels", "2", GET) == "Stereo"
    assert filter_dialog.value_label("hdr", "hdr", GET) == "HDR (any)"
    assert filter_dialog.value_label("genre", "Sci-Fi", GET) == "Sci-Fi"
