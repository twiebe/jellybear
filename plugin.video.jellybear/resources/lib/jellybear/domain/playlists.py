"""A title in the user's Jellyfin playlists: what can go in, and which ones hold it.

Jellyfin keeps a playlist as a list of single items. A folder added to it is copied as its
items of that moment, so only finished sets go in: an album. A series or season is left
out, as its copy would not grow with new episodes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

AUDIO, VIDEO = "Audio", "Video"

# Kodi media type -> the media type of a playlist that takes it
MEDIA_OF = {"movie": VIDEO, "episode": VIDEO, "musicvideo": VIDEO,
            "video": VIDEO,      # Browse only: home videos and other untyped ones
            "song": AUDIO, "album": AUDIO}
FOLDERS = frozenset(("album",))      # added as their items, in server order


def media_of(kodi_type: str) -> Optional[str]:
    """The playlist media type a title of ``kodi_type`` goes into; None when it cannot go
    into a playlist."""
    return MEDIA_OF.get(kodi_type)


@dataclass(frozen=True)
class Playlist:
    id: str
    name: str
    media_type: str


@dataclass(frozen=True)
class Choice:
    """One playlist in the dialog: ``missing`` the item ids it lacks, ``held`` those it has,
    both in order."""
    playlist: Playlist
    missing: Tuple[str, ...]
    held: Tuple[str, ...] = ()

    @property
    def holds_all(self) -> bool:
        return not self.missing

    @property
    def holds_part(self) -> bool:
        return bool(self.missing and self.held)


def fitting(playlists: Sequence[Playlist], media_type: str) -> Tuple[Playlist, ...]:
    """The playlists of ``media_type``, by name. Jellyfin accepts any item in any playlist,
    but a song in a video playlist plays nowhere sensible."""
    return tuple(sorted((p for p in playlists if p.media_type == media_type),
                        key=lambda p: (p.name.casefold(), p.id)))


def choice(playlist: Playlist, held: Sequence[str], ids: Sequence[str]) -> Choice:
    """Which of ``ids`` the playlist holds and which it lacks, without repeats."""
    have = set(held)
    once = tuple(dict.fromkeys(ids))
    return Choice(playlist, tuple(i for i in once if i not in have),
                  tuple(i for i in once if i in have))
