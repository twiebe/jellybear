import json

import pytest

from jellybear.app.playback_service import PlaybackService, Resolved
from jellybear.domain.errors import ItemError
from jellybear.domain.model import PlaySource

ITEM = "0a1b2c3d4e5f"
SOURCE = PlaySource("http://srv/Videos/x/stream?ApiKey=TOK", ("http://srv/sub.srt",), "ps1",
                    "DirectStream", "ms1")


class FakeServer:
    def __init__(self, source=SOURCE):
        self.source, self.calls = source, []

    def play_source(self, item_id):
        self.calls.append(item_id)
        return self.source


def service():
    server = FakeServer()
    asked = []

    def server_of(cid):
        asked.append(cid)
        return server
    return PlaybackService(server_of, clock=None), server, asked


def test_resolve_takes_the_urls_the_server_port_builds():
    svc, server, asked = service()
    r = svc.resolve("c1", ITEM)
    assert r == Resolved(SOURCE.url, list(SOURCE.subtitles), "ps1", "DirectStream", "ms1")
    assert (asked, server.calls) == (["c1"], [ITEM])


def test_resolved_json_round_trip():
    r = Resolved("u", ["s"], "ps", "Transcode", "ms")
    assert Resolved.from_json(r.to_json()) == r
    assert json.loads(r.to_json())["play_session_id"] == "ps"


@pytest.mark.parametrize("cid,iid", [("c1", "../x"), ("c'1", ITEM), ("", ITEM), ("c1", "Amélie")])
def test_resolve_refuses_odd_ids(cid, iid):
    svc, server, asked = service()
    with pytest.raises(ItemError):
        svc.resolve(cid, iid)
    assert server.calls == [] and asked == []
