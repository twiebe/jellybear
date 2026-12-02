"""Jellyfin music in memory: a FakeMediaServer that serves music ServerItems."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import List, Sequence

from fakes import FakeMediaServer, raw_item
from jellybear.adapters.jellyfin import dto, music_dto
from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.domain.model import ServerItem

FIXTURES = Path(__file__).parent / "fixtures" / "jellyfin"
_KINDS = {"artists": "MusicArtist", "albums": "MusicAlbum", "songs": "Audio"}


def recorded(what: str) -> List[dict]:
    """The recorded raw items: ``what`` is "artists", "albums" or "songs"."""
    with open(str(FIXTURES / ("music_%s.json" % what)), encoding="utf-8") as f:
        return copy.deepcopy(json.load(f)["Items"])


def music_item(item_id: str, kind: str = "Audio", **extra) -> dict:
    """A raw music item of ``kind`` (MusicArtist, MusicAlbum or Audio)."""
    if kind not in _KINDS.values():
        raise ValueError("not a music type: %r" % (kind,))
    return raw_item(item_id, kind, **extra)


class FakeMusicServer(FakeMediaServer):
    """Like FakeMediaServer; music raws (all three kinds, in ``raws`` per library) become
    ServerItems through ``music_dto``, other raws through ``dto``. Paging, ids, counts and
    etags are the base fake's."""

    def _items(self, raws: Sequence[dict], library_id: str = "") -> List[ServerItem]:
        art = ArtUrls(self.server_url, 1080)
        return [(music_dto if r.get("Type") in music_dto.MUSIC_TYPES else dto)
                .to_server_item(r, self.connection_id, library_id, art) for r in raws]


def artist_raw(item_id: str, day: int = 1, **extra) -> dict:
    """A Jellyfin music artist; a higher ``day`` is newer (listed first)."""
    extra.setdefault("Name", "Artist " + item_id)
    return music_item(item_id, "MusicArtist", created="2026-01-%02dT00:00:00Z" % day,
                      **extra)


def album_raw(item_id: str, day: int = 1, **extra) -> dict:
    extra.setdefault("Name", "Album " + item_id)
    extra.setdefault("AlbumArtists", [{"Name": "Neon Drift", "Id": "ar1"}])
    return music_item(item_id, "MusicAlbum", created="2026-01-%02dT00:00:00Z" % day,
                      **extra)


def song_raw(item_id: str, album_id: str, day: int = 1, **extra) -> dict:
    """A song of ``album_id`` (its name "Album <id>"); a song without album: ``album_id``
    empty."""
    if album_id:
        extra.setdefault("AlbumId", album_id)
        extra.setdefault("Album", "Album " + album_id)
    extra.setdefault("Name", "Song " + item_id)
    extra.setdefault("ArtistItems", [{"Name": "Neon Drift", "Id": "ar1"}])
    return music_item(item_id, "Audio", created="2026-01-%02dT00:00:00Z" % day,
                      **extra)


class BothStores:
    """What GuardedMapping watches over a video and a music fake: a Kodi transaction is
    open while either has one. The routed store never holds both at once."""

    def __init__(self, video, music) -> None:
        self.video = video
        self.music = music

    @property
    def in_transaction(self) -> bool:
        assert not (self.video.in_transaction and self.music.in_transaction), \
            "two Kodi transactions at once"
        return self.video.in_transaction or self.music.in_transaction
