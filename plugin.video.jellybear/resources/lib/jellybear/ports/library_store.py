"""Writing synced items into Kodi's library."""
from __future__ import annotations

from typing import (Callable, ContextManager, Dict, List, Mapping, Optional, Protocol, Sequence,
                    Set, Tuple, Union)

from ..domain.errors import JellybearError
from ..domain.jellyfin_kodi import JfkRow
from ..domain.model import ItemRef, KodiRef, MediaItem
from ..domain.music import MusicItem

class StoreBusy(JellybearError):
    """Kodi's database stayed locked (Kodi's clean, its VACUUM, another add-on's sync), or
    an abort came while waiting for it. Not the server and not one item: the work is
    rolled back and done again later, without a notice."""


# art URL -> whether Kodi checks its server's certificate; None: not a server we know
VerifyOf = Callable[[str], Optional[bool]]


class LibraryTxn(Protocol):
    def item(self, name: str) -> ContextManager[None]:
        """Savepoint for one item; any failure inside rolls it back and raises ItemError.

        ConnectionLost and StoreBusy pass through unchanged.
        """

    def upsert(self, item: Union[MediaItem, MusicItem], existing: Optional[KodiRef],
               parent: Optional[KodiRef] = None, *,
               members: Sequence[KodiRef] = ()) -> KodiRef: ...

    def remove(self, kref: KodiRef, *, children: Sequence[KodiRef] = (),
               of: Optional[ItemRef] = None) -> List[KodiRef]:
        """Remove ``children`` first, then ``kref``. Rows not listed are never touched.
        With ``of``, a row with a play URL (movie, music video, episode, song) goes only
        while it plays that item's URL: Kodi may have given its id to another item.

        For a set, ``children`` are the boxset's member movies: those that are ours leave
        the set (they are not removed); then the set is released, deleted only if it is ours,
        still has its name and no movie links it. Without children only the release runs.

        Returns the rows removed besides the listed ones (a series: its remaining empty
        seasons, which Kodi's delete trigger takes along), so the caller drops their mapping
        entries. Other kinds return [].
        """

    def exists(self, kref: KodiRef, of: Optional[ItemRef] = None) -> bool:
        """``kref`` is our row; with ``of``, a row with a play URL also plays that item's."""

    def empty_album(self, kref: KodiRef) -> bool:
        """``kref`` is an album row without a song: Kodi cannot open it (GetAlbum fails
        and its info waits for ever)."""

    def left_albums(self) -> List[KodiRef]:
        """Our albums a song of this transaction moved off or was removed from and that
        are now without a song (the caller takes them out); the record is cleared."""

    def remove_jellyfin_kodi(self, row: JfkRow, direct_paths: bool) -> bool:
        """Delete jellyfin-kodi's Kodi row of ``row`` (R-M1, R-M2): True if it was theirs
        and is gone; False if it is not there or fails the identity check, nothing changed.
        The shared rows it linked become sweep candidates. A ``set``, ``album`` or ``artist``
        row is only recorded as a candidate (False); it counts in ``sweep_jellyfin_kodi``
        when it goes."""

    def sweep_jellyfin_kodi(self) -> int:
        """Delete the recorded candidates nothing links any more (R-M3, R-M4), each in
        its own savepoint; returns how many shared rows went (paths not counted) and clears
        the candidates."""

    def rewrite_art(self, kref: KodiRef, widths: Dict[str, int],
                    verify_of: Optional[VerifyOf] = None) -> int:
        """Set ``maxWidth`` in the Jellyfin image URLs (``/Images/``) of the art rows of our
        movie, tvshow, season or episode, or of a set that is ours. ``widths`` maps the kinds
        poster, thumb, fanart and logo; art types outside ``KIND_OF_ART`` keep their width.
        ``verify_of`` adds Kodi's ``verifypeer=false`` to the URLs of a server whose
        certificate is not checked and drops it from the others. Returns the rows changed."""

    def rewrite_actor_art(self, widths: Dict[str, int], after: int = 0, limit: int = 100,
                          verify_of: Optional[VerifyOf] = None) -> Tuple[int, Optional[int]]:
        """The same for the art of actors Jellybear created, one page of ``limit`` actors
        after actor id ``after``. Returns the rows changed and the id to continue after
        (None when no actor is left). Foreign actors stay."""

    def own_rows(self, connection_id: str) -> List[KodiRef]: ...

    def set_movie_parents(self, connection_id: str) -> int:
        """Our movies of the connection without a parent path get one, so Kodi's clean
        keeps them. Returns how many."""

    def own_connection_ids(self) -> List[str]:
        """Connection ids in our play URLs and series paths, whether stored or not."""

    def move_play_urls(self, connection_id: str) -> int:
        """The connection's video files 0.3.0 wrote (play/<cid>/<id>) get their kind URL
        (play/<cid>/<kind>/<id>) in place: idFile and the Kodi ids stay, and with them
        bookmarks, resume points and watched state. A file whose new name is taken stays.
        Returns the files moved."""

    def move_show_paths(self, connection_id: str) -> int:
        """The series rows of the connection's mapped shows and their library tops that
        0.3.0 wrote (<cid>/<id>/) move under show/<cid>/<id>/ in place: idPath stays, and with
        it the show's link, the episodes and the Kodi ids. A row whose new name is taken
        stays. Returns the rows moved."""

    def restore_content_paths(self, connection_id: str) -> int:
        """Write back the connection's path rows with content that Kodi's clean deleted or
        changed: the play folders of the kinds it has files of, the library top paths of its
        mapped shows (their series paths linked to them again). Returns the rows written."""

    def own_set_members(self, kref: KodiRef, connection_id: str) -> List[KodiRef]:
        """The movies of ``connection_id`` in the set ``kref``, read with one query: the
        children to pass to ``remove`` for that set."""


class LibraryReader(Protocol):
    """Reads outside a write transaction: each statement sees Kodi's database as it is
    then, so a caller that writes what it read checks it again in the write transaction."""

    def exists(self, kref: KodiRef, of: Optional[ItemRef] = None) -> bool: ...

    def existing(self, connection_id: str, items: Mapping[str, KodiRef]) -> Set[str]:
        """The item ids of ``items`` (item id -> its mapped row) for which
        ``exists(kref, ItemRef(connection_id, item_id))`` holds, read with one statement
        per type: the drift repair at every start does not grow by a query per item."""

    def unlinked(self, connection_id: str, items: Mapping[str, KodiRef]) -> Set[str]:
        """The item ids of ``items`` whose row Kodi cannot open: an album without an
        album_artist row or without a song, a song without a song_artist row. One
        statement per type; other kinds are never listed."""

    def own_rows(self, connection_id: str) -> List[KodiRef]: ...

    def own_connection_ids(self) -> List[str]: ...

    def art_urls(self, prefix: str) -> List[str]:
        """Distinct URLs starting with ``prefix`` of the art the precacher keeps cached
        (video DB: movie, set, tvshow, season, episode, musicvideo; poster, fanart, thumb,
        landscape, clearlogo, banner), the newest rows first."""

    def paths_due(self, connection_id: str) -> bool:
        """``move_play_urls``, ``move_show_paths`` or ``restore_content_paths`` would write:
        without, the repair takes no write lock for them."""


class LibraryStore(Protocol):
    def transaction(self) -> ContextManager[LibraryTxn]:
        """BEGIN IMMEDIATE; commit on success, roll back on any error."""

    def reading(self) -> ContextManager[LibraryReader]:
        """No transaction and no write lock: Kodi's readers and its writer go on."""
