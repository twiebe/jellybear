"""Kodi's user bookmarks of a Jellyfin item, kept on the server too.

Kodi files a user bookmark under the URL it plays, not under the library row: for an item
of ours the stream URL the plugin resolved, kept without its query, e.g. path
``http://host:8096/Videos/<id>/`` and file ``stream`` (direct play) or ``master.m3u8``
(transcode). Nobody else owns these rows; a rebuild leaves them alone.

The server keeps whole seconds per item in the user's DisplayPreferences
``jellybear-bookmarks`` (client ``jellybear``), keyed by ``stable_key``: the item id changes
when Jellyfin re-creates an item (file moved), its provider ids do not. See
docs/research/bookmarks.md.
"""
from __future__ import annotations

import re
from urllib.parse import quote
from dataclasses import dataclass
from typing import AbstractSet, Dict, FrozenSet, Iterable, Mapping, NamedTuple, Optional, Tuple

PREFS_ID = "jellybear-bookmarks"
PREFS_CLIENT = "jellybear"
# In every document we write, with the document's id: a box trusts a missing key as a
# delete only in the document it synced with before (same id). A new, reset or restored
# document (or one of 0.4.1~beta3 and older) gets or keeps an id and only adds at first.
MARKER = "meta/jellybear/v1"
_DOC_ID = re.compile(r"^[0-9a-f]{32}$")

# A key of ours: kind/source/value[/episode], see stable_key. Values are percent-encoded
# (no "/" left in them); the episode part is Jellyfin's SSSEEE, or S-E past 999. stable_key
# writes only what is_key accepts (tests/unit/test_bookmarks.py), else from_prefs would drop
# a key the next sync then reads as deleted.
_KEY = re.compile(r"^(movie|episode|musicvideo|video)/(tmdb|imdb|tvdb|custom|series|id)/"
                  r"[^/]+(/(\d{6}|\d+-\d+))?$")

# the directory Kodi files a stream of ours under; the host part is checked by the caller
_STREAM_DIR = re.compile(r"/videos/([0-9a-f]{32})/(?:\|.*)?$", re.IGNORECASE)
_KINDS = {"Movie": "movie", "Episode": "episode", "MusicVideo": "musicvideo",
          "Video": "video"}


class Mark(NamedTuple):
    """One of Kodi's user bookmarks."""
    seconds: float
    total: float
    thumb: str
    path: str = ""      # Kodi's path and file name of the stream it is filed under
    name: str = ""


@dataclass(frozen=True)
class Chapter:
    start: float        # seconds
    index: int
    image_tag: str


@dataclass(frozen=True)
class BookmarkItem:
    """What bookmarks need of a server item: its key and the images for a thumb."""
    item_id: str
    key: str                # "" when the server left out what the key needs (see to_item)
    runtime: float = 0.0
    chapters: Tuple[Chapter, ...] = ()
    backdrop: Optional[Tuple[str, str]] = None      # (item id, image tag)


def encode(seconds: Iterable[float]) -> str:
    """``"106,331"``: whole seconds, ascending, once each."""
    return ",".join(str(s) for s in sorted({int(s) for s in seconds if s >= 0}))


def decode(value: Optional[str]) -> FrozenSet[int]:
    """The seconds of a stored value; parts that are no number are left out."""
    found = set()
    for part in (value or "").split(","):
        part = part.strip()
        if part.isdigit():
            found.add(int(part))
    return frozenset(found)


def stable_key(kind: str, item_id: str, provider_ids: Optional[Mapping[str, str]],
               series_id: str = "", series_provider_ids: Optional[Mapping[str, str]] = None,
               season: Optional[int] = None, episode: Optional[int] = None) -> str:
    """The key an item's bookmarks go under, after Jellyfin's own ``GetUserDataKeys()[0]``
    (12.3 ``Video.GetUserDataKeys``, ``Episode.GetUserDataKeys``, ``Series.GetUserDataKeys``):

    - a movie, music video or video: Tmdb, else Imdb, else the item id;
    - an episode with season and number: the series' Custom, else Tvdb, else Imdb id, else
      the series id, each with ``SSSEEE``; without numbers the item id.

    Jellyfin carries watched state over a re-created item by the same key. The kind goes in
    front, so a movie's Tmdb id and a show's cannot meet. Jellyfin's ``UserData.Key`` in an
    answer is no substitute: after a write it can name the item id (its cache keeps the last
    key it wrote, ``UserDataManager.SaveUserData``)."""
    ids = {k.lower(): v for k, v in (provider_ids or {}).items() if v}
    if kind == "episode":
        sids = {k.lower(): v for k, v in (series_provider_ids or {}).items() if v}
        numbered = season is not None and episode is not None and season >= 0 and episode >= 0
        if numbered and (series_id or sids):
            if season < 1000 and episode < 1000:
                suffix = "%03d%03d" % (season, episode)
            else:
                suffix = "%d-%d" % (season, episode)
            for source in ("custom", "tvdb", "imdb"):
                if sids.get(source):
                    return "episode/%s/%s/%s" % (source, _value(sids[source]), suffix)
            return "episode/series/%s/%s" % (_value(series_id.lower()), suffix)
        return "episode/id/%s" % _value(item_id.lower())
    for source in ("tmdb", "imdb"):
        if ids.get(source):
            return "%s/%s/%s" % (kind, source, _value(ids[source]))
    return "%s/id/%s" % (kind, _value(item_id.lower()))


def _value(text: str) -> str:
    return quote(str(text), safe="")


def is_key(key: str) -> bool:
    return bool(_KEY.match(key))


def to_item(raw: Mapping, series: Optional[Mapping] = None) -> BookmarkItem:
    """A BookmarkItem from an ``/Items`` answer with ProviderIds and Chapters; ``series``
    is the episode's series, for its provider ids. An episode whose series is missing gets
    no key (""), not another one: its bookmarks would move to that."""
    item_id = str(raw.get("Id") or "").lower()
    kind = _KINDS.get(str(raw.get("Type") or ""), "video")
    if kind == "episode" and raw.get("SeriesId") and series is None:
        return BookmarkItem(item_id, "")
    key = stable_key(kind, item_id, raw.get("ProviderIds") or {},
                     str(raw.get("SeriesId") or ""), (series or {}).get("ProviderIds") or {},
                     raw.get("ParentIndexNumber"), raw.get("IndexNumber"))
    chapters = tuple(Chapter((c.get("StartPositionTicks") or 0) / 10_000_000.0, index,
                             str(c.get("ImageTag") or ""))
                     for index, c in enumerate(raw.get("Chapters") or []))
    backdrop = None
    if raw.get("BackdropImageTags"):
        backdrop = (item_id, str(raw["BackdropImageTags"][0]))
    elif raw.get("ParentBackdropItemId") and raw.get("ParentBackdropImageTags"):
        backdrop = (str(raw["ParentBackdropItemId"]), str(raw["ParentBackdropImageTags"][0]))
    return BookmarkItem(item_id, key, (raw.get("RunTimeTicks") or 0) / 10_000_000.0,
                        chapters, backdrop)


def from_prefs(custom_prefs: Mapping[str, Optional[str]]) -> Dict[str, FrozenSet[int]]:
    """The keys and seconds in a CustomPrefs answer. The server adds keys of its own
    (``tvhome``, ``skipBackLength`` ...); only ours count."""
    return {key: decode(value) for key, value in custom_prefs.items()
            if is_key(key) and decode(value)}


def to_prefs(marks: Mapping[str, AbstractSet[int]], doc_id: str) -> Dict[str, str]:
    """CustomPrefs for a POST, with the document's id; a key without seconds drops out
    (the POST replaces all)."""
    prefs = {key: encode(seconds) for key, seconds in sorted(marks.items()) if seconds}
    prefs[MARKER] = doc_id
    return prefs


def doc_id(custom_prefs: Mapping[str, Optional[str]]) -> Optional[str]:
    """The id of a document we wrote, None for one we did not."""
    value = custom_prefs.get(MARKER) or ""
    return value if _DOC_ID.match(value) else None


def merge(base: AbstractSet[int], local: AbstractSet[int],
          server: AbstractSet[int]) -> FrozenSet[int]:
    """Three-way merge of one item: ``base`` is what both sides held after the last sync.
    A second added on either side is kept, one removed on either side goes."""
    return frozenset((base & local & server) | (local - base) | (server - base))


def item_of_stream_dir(server_url: str, kodi_path: str) -> Optional[str]:
    """The item id of a Kodi ``path.strPath`` that holds a stream of ``server_url``."""
    base = server_url.rstrip("/") + "/"
    if not kodi_path.lower().startswith(base.lower()):
        return None
    match = _STREAM_DIR.search(kodi_path[len(base) - 1:])
    return match.group(1).lower() if match else None


def kodi_file_key(url: str) -> Tuple[str, str]:
    """Path and file name Kodi keeps a played URL under (``CVideoDatabase::SplitPath``):
    split at the last ``/``, the query dropped from the name, Kodi's protocol options
    (after ``|``) put back on the path."""
    target, sep, options = url.partition("|")
    cut = target.rfind("/")
    path, name = target[:cut + 1], target[cut + 1:].split("?", 1)[0]
    return (path + "|" + options if sep and options else path), name


def direct_url(server_url: str, item_id: str) -> str:
    """The URL a direct play of ``item_id`` resolves to, query left out (play_urls)."""
    return "%s/Videos/%s/stream" % (server_url.rstrip("/"), item_id)


def thumb_for(seconds: int, item: BookmarkItem, server_url: str) -> str:
    """A server image for a bookmark without Kodi's own thumb: the chapter image at or
    before the position, else the backdrop, else none. Kodi's texture cache loads either."""
    base = server_url.rstrip("/")
    best = None
    for chapter in item.chapters:
        if chapter.image_tag and chapter.start <= seconds and \
                (best is None or chapter.start >= best.start):
            best = chapter
    if best is not None:
        return "%s/Items/%s/Images/Chapter/%d?tag=%s" % (base, item.item_id, best.index,
                                                         best.image_tag)
    if item.backdrop:
        return "%s/Items/%s/Images/Backdrop/0?tag=%s" % (base, item.backdrop[0],
                                                          item.backdrop[1])
    return ""


def kodi_thumb(thumb: str) -> bool:
    """A thumb Kodi made itself (its bookmark thumbnail folder), worth remembering."""
    return thumb.startswith("special://") and "/Bookmarks/" in thumb
