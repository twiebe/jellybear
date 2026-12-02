from datetime import datetime, timezone

import pytest

import xbmc

from fakes import FakeLibraryStore, FakeSignal, GuardedMapping
from jellybear.adapters.secrets.file_secrets import FileSecrets
from jellybear.app.connection_service import KNOWN_KEY
from jellybear.app.rebuild_service import RebuildService
from jellybear.domain.model import (Connection, ItemRef, KodiRef, LibraryChoice, Mode,
                                    UserData)
from jellybear.ports.library_store import StoreBusy

UD = UserData(False, 0, 0.0, None, False)
WM = datetime(2026, 1, 1, tzinfo=timezone.utc)
CONN = Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev")


class Secrets:
    def __init__(self):
        self.forgotten = []

    def forget(self, cid):
        self.forgotten.append(cid)

    def ids(self):
        return []


class Rig:
    def __init__(self, chunk=200):
        self.store = FakeLibraryStore()
        self.mapping = GuardedMapping(self.store)
        self.secrets, self.signal = Secrets(), FakeSignal()
        self.go_on = []         # answers of go_on, in order; empty: go on
        self.asked = []         # (Kodi commits, mapped c1 items) when go_on was asked
        self.service = RebuildService(self.store, self.mapping, self.secrets, self.signal,
                                      go_on=self.ask, chunk=chunk)
        self.ids = 0
        for lib in ("lm", "ls"):
            self.mapping.set_choice(LibraryChoice("srv", lib, "c1", Mode.SYNC))
            self.mapping.set_watermark("c1", lib, WM)
            self.mapping.set_progress("c1", lib, "movie", 5)

    def ask(self):
        self.asked.append((self.store.commits, len(self.mapping.items_of("c1"))))
        return self.go_on.pop(0) if self.go_on else True

    def add(self, cid, item_id, kind, lib, **kw):
        self.ids += 1
        kref = KodiRef(kind, self.ids, None, kw.get("path_id"))
        self.store.rows[cid + item_id] = {"kref": kref, "cid": cid}
        self.mapping.put_item(ItemRef(cid, item_id), lib, kref, "e", UD, kodi_db="video")
        return kref

    def populate(self):
        self.add("c1", "m1", "movie", "lm")
        self.add("c1", "b1", "set", "lm")
        self.add("c1", "s1", "tvshow", "ls")
        self.add("c1", "se1", "season", "ls")
        self.add("c1", "e1", "episode", "ls")
        self.add("c2", "x1", "movie", "lm")  # another connection


def removed_types(rig):
    return [k.kodi_type for k, _ in rig.store.removals]


def test_rebuild_removes_only_mapped_rows_and_resets_watermark():
    rig = Rig()
    rig.populate()
    rig.store.rows["foreign"] = {"kref": KodiRef("movie", 99, None, None)}
    assert rig.service.rebuild("c1") == (5, True)
    assert removed_types(rig) == ["episode", "season", "tvshow", "movie", "set"]
    assert rig.store.commits == 1
    assert set(rig.store.rows) == {"foreign", "c2x1"}
    assert rig.mapping.items_of("c1") == {}
    assert set(rig.mapping.items_of("c2")) == {"x1"}
    for lib in ("lm", "ls"):
        assert rig.mapping.watermark("c1", lib) is None
        assert rig.mapping.progress("c1", lib, "movie") == 0


def test_rebuild_of_one_library_leaves_the_other():
    rig = Rig()
    rig.populate()
    assert rig.service.rebuild("c1", "ls") == (3, True)
    assert set(rig.mapping.items_of("c1")) == {"m1", "b1"}
    assert rig.mapping.watermark("c1", "ls") is None
    assert rig.mapping.watermark("c1", "lm") == WM
    assert rig.mapping.progress("c1", "lm", "movie") == 5


def test_rebuild_drops_mapping_of_rows_already_gone_and_trigger_extras():
    rig = Rig()
    rig.populate()
    del rig.store.rows["c1m1"]  # Kodi row deleted behind our back
    series = rig.mapping.items_of("c1")["s1"][0]
    extra = rig.add("c1", "se2", "season", "ls")
    rig.store.extra_removed[series] = [extra]
    rig.service.rebuild("c1", "ls")
    rig.service.rebuild("c1")
    assert rig.mapping.items_of("c1") == {}


def test_remove_rows_leaves_the_connection_and_its_secrets():
    """The service removes the connection itself once it knows it still leaves."""
    rig = Rig()
    rig.populate()
    rig.mapping.save_connection(CONN)
    rig.service.remove_rows("c1")
    assert rig.mapping.items_of("c1") == {}
    assert set(rig.mapping.items_of("c2")) == {"x1"}
    assert [c.id for c in rig.mapping.connections()] == ["c1"]
    assert rig.secrets.forgotten == []
    assert rig.signal.batches == 1


def test_remove_rows_of_a_connection_without_rows_sends_no_signal():
    """A leaving key that stays (its removal kept the connection) must not make every
    reload start a library scan."""
    rig = Rig()
    rig.populate()
    rig.service.remove_rows("c9")
    assert rig.signal.batches == 0


# v0.2: connections that no longer exist (R20: 32-hex ids)

KEPT = "0123456789abcdef0123456789abcdef"
GONE = "fedcba9876543210fedcba9876543210"


def orphan_rig(secrets=None, chunk=200):
    rig = Rig(chunk)
    if secrets is not None:
        rig.secrets = secrets
        rig.service = RebuildService(rig.store, rig.mapping, secrets, rig.signal,
                                     go_on=rig.ask, chunk=chunk)
    rig.mapping.save_connection(Connection(KEPT, "srv", "http://jf:8096", "Jelly", "u1", "ann",
                                           True, "dev"))
    for cid in (KEPT, GONE):
        rig.add(cid, "m1", "movie", "lm")
        rig.add(cid, "s1", "tvshow", "ls")
        rig.add(cid, "se1", "season", "ls")
        rig.add(cid, "e1", "episode", "ls")
    rig.mapping.set_choice(LibraryChoice("srv2", "lx", GONE, Mode.SYNC))
    rig.mapping.set_watermark(GONE, "lx", WM)
    return rig


def test_orphan_rows_go_children_first_in_one_transaction():
    rig = orphan_rig()
    assert rig.service.remove_orphans({KEPT}) == (4, True)
    assert rig.store.commits == 1
    assert removed_types(rig) == ["episode", "season", "tvshow", "movie"]
    assert {r["cid"] for r in rig.store.rows.values()} == {KEPT}
    assert rig.signal.batches == 1


def test_orphan_mapping_rows_and_secrets_go(tmp_path):
    secrets = FileSecrets(str(tmp_path / "secrets.json"))
    for cid in (KEPT, GONE):
        secrets.set_token(cid, "t-" + cid)
    rig = orphan_rig(secrets)
    rig.service.remove_orphans({KEPT})
    assert rig.mapping.orphan_connection_ids() == []
    assert rig.mapping.items_of(GONE) == {}
    assert rig.mapping.watermark(GONE, "lx") is None
    assert [c.library_id for c in rig.mapping.choices() if c.connection_id == GONE] == []
    assert set(rig.mapping.items_of(KEPT)) == {"m1", "s1", "se1", "e1"}
    assert secrets.ids() == [KEPT]
    assert secrets.token(KEPT) == "t-" + KEPT


def test_known_ids_keep_their_mapping_and_secrets(tmp_path):
    """A leaving connection is known: its own removal logs it out first."""
    secrets = FileSecrets(str(tmp_path / "secrets.json"))
    secrets.set_token(GONE, "t")
    rig = orphan_rig(secrets)
    assert rig.service.remove_orphans({KEPT, GONE}) == (0, True)
    assert set(rig.mapping.items_of(GONE)) == {"m1", "s1", "se1", "e1"}
    assert secrets.ids() == [GONE]
    assert rig.store.removals == [] and rig.signal.batches == 0


def test_a_stored_connection_keeps_its_rows_and_secrets_even_if_not_known(tmp_path):
    secrets = FileSecrets(str(tmp_path / "secrets.json"))
    secrets.set_token(KEPT, "t")
    rig = orphan_rig(secrets)
    assert rig.service.remove_orphans(set()) == (4, True)
    assert {r["cid"] for r in rig.store.rows.values()} == {KEPT}
    assert secrets.ids() == [KEPT]


class SavedDuringRepair(FileSecrets):
    """The plugin's setup saves connection and token right before ids() is read."""

    def __init__(self, path, mapping, conn):
        super().__init__(path)
        self.mapping, self.conn = mapping, conn

    def ids(self):
        if self.conn is not None:
            self.mapping.save_connection(self.conn)
            self.set_token(self.conn.id, "fresh")
            self.conn = None
        return super().ids()


def test_secrets_of_a_connection_saved_during_the_repair_stay(tmp_path):
    """A setup in the plugin stores the connection before its secrets."""
    rig = orphan_rig()
    new = Connection("00112233445566778899aabbccddeeff", "srv3", "http://jf3:8096", "New",
                     "u3", "cy", True, "dev3")
    secrets = SavedDuringRepair(str(tmp_path / "secrets.json"), rig.mapping, new)
    rig.service = RebuildService(rig.store, rig.mapping, secrets, rig.signal)
    rig.service.remove_orphans({KEPT})
    assert secrets.token(new.id) == "fresh"


def test_an_orphan_row_that_fails_is_skipped():
    rig = orphan_rig()
    rig.store.broken.add(GONE + "s1")
    assert rig.service.remove_orphans({KEPT}) == (3, True)
    assert {k for k, r in rig.store.rows.items() if r["cid"] == GONE} == {GONE + "s1"}
    assert rig.mapping.items_of(GONE) == {}


def test_a_mapped_row_that_fails_does_not_fail_the_rebuild():
    rig = Rig(chunk=2)
    rig.populate()
    rig.store.broken.add("c1s1")        # a Kodi trigger or an odd row refuses the delete

    assert rig.service.rebuild("c1") == (4, True)

    assert set(rig.mapping.items_of("c1")) == {"s1"}     # kept: the row is still in Kodi
    assert {k for k, r in rig.store.rows.items() if r.get("cid") == "c1"} == {"c1s1"}
    assert rig.mapping.watermark("c1", "ls") is None
    rig.store.broken.clear()
    assert rig.service.rebuild("c1") == (1, True)
    assert rig.mapping.items_of("c1") == {}


def test_rebuild_drops_the_meta_keys_of_its_libraries():
    rig = Rig()
    rig.populate()
    for lib in ("lm", "ls"):
        rig.mapping.meta_set("shared_sets:c1:%s" % lib, "2")
        rig.mapping.meta_set("first_sync:c1:%s" % lib, "2026-01-01T00:00:00.000000Z|1")
        rig.mapping.meta_set("empty_albums:c1:%s" % lib, "al9")
    rig.mapping.meta_set("shared_sets:c2:lm", "1")

    rig.service.rebuild("c1", "lm")
    assert rig.mapping.meta_get("shared_sets:c1:lm") is None
    assert rig.mapping.meta_get("first_sync:c1:lm") is None
    assert rig.mapping.meta_get("empty_albums:c1:lm") is None
    assert rig.mapping.meta_get("shared_sets:c1:ls") == "2"
    assert rig.mapping.meta_get("empty_albums:c1:ls") == "al9"
    assert rig.mapping.meta_get("first_sync:c1:ls")

    rig.service.rebuild("c1")
    assert rig.mapping.meta_get("shared_sets:c1:ls") is None
    assert rig.mapping.meta_get("first_sync:c1:ls") is None
    assert rig.mapping.meta_get("empty_albums:c1:ls") is None
    assert rig.mapping.meta_get("shared_sets:c2:lm") == "1"


def test_rebuild_clears_the_failures_of_its_library():
    rig = Rig()
    rig.populate()
    with rig.mapping.batch():
        rig.mapping.fail(ItemRef("c1", "m9"), "bad", name="A", library_id="lm")
        rig.mapping.fail(ItemRef("c1", "s9"), "bad", name="B", library_id="ls")
        rig.mapping.fail(ItemRef("c1", "old"), "bad")          # v0.1 row, no library
        rig.mapping.fail(ItemRef("c2", "x9"), "bad", name="C", library_id="lm")

    rig.service.rebuild("c1", "lm")
    assert {f.ref.item_id for f in rig.mapping.failed_items()} == {"s9", "old", "x9"}

    rig.service.rebuild("c1")
    assert {f.ref.item_id for f in rig.mapping.failed_items()} == {"x9"}


def test_a_corrupt_secrets_file_deletes_no_connections_rows(tmp_path):
    p = tmp_path / "secrets.json"
    p.write_text("{not json")
    rig = orphan_rig(FileSecrets(str(p)))
    assert rig.service.remove_orphans({KEPT, GONE}) == (0, True)   # known ids: nothing goes
    assert rig.store.removals == [] and rig.signal.batches == 0
    assert set(rig.mapping.items_of(GONE)) == {"m1", "s1", "se1", "e1"}
    assert set(rig.mapping.items_of(KEPT)) == {"m1", "s1", "se1", "e1"}
    assert p.read_text() == "{not json"
    # a stored connection's rows stay even when the call passes no known ids
    assert rig.service.remove_orphans(set()) == (4, True)          # GONE only; KEPT is stored
    assert {r["cid"] for r in rig.store.rows.values()} == {KEPT}
    assert set(rig.mapping.items_of(KEPT)) == {"m1", "s1", "se1", "e1"}



# v0.2.1 M6: a profile sharing Kodi's video database keeps its rows

OTHER = "00000000000000000000000000000001"    # another profile's Jellybear wrote these


def other_profiles_rows(rig, cid=OTHER):
    for n in range(2):
        rig.ids += 1
        rig.store.rows[cid + str(n)] = {"kref": KodiRef("movie", rig.ids, None, None),
                                        "cid": cid}


def test_rows_of_a_connection_this_profile_never_knew_stay():
    rig = orphan_rig()
    other_profiles_rows(rig)
    assert rig.service.remove_orphans({KEPT}) == (4, True)      # GONE's: it has mapping rows
    assert {r["cid"] for r in rig.store.rows.values()} == {KEPT, OTHER}
    assert rig.service.remove_orphans({KEPT}) == (0, True)
    assert {r["cid"] for r in rig.store.rows.values()} == {KEPT, OTHER}
    logged = [m for m, _ in xbmc.LOGGED if OTHER in m]
    assert len(logged) == 1 and "never knew" in logged[0]


def test_rows_of_a_connection_once_known_go_without_mapping_rows():
    """Its mapping went at an earlier start; the Kodi rows were left (playback held it)."""
    rig = orphan_rig()
    other_profiles_rows(rig)
    rig.mapping.meta_set(KNOWN_KEY, ",".join([KEPT, OTHER]))
    assert rig.service.remove_orphans({KEPT}) == (6, True)
    assert {r["cid"] for r in rig.store.rows.values()} == {KEPT}


def test_rows_of_a_connection_with_secrets_left_go(tmp_path):
    secrets = FileSecrets(str(tmp_path / "secrets.json"))
    secrets.set_token(OTHER, "t")
    rig = orphan_rig(secrets)
    other_profiles_rows(rig)
    assert rig.service.remove_orphans({KEPT}) == (6, True)
    assert secrets.ids() == []

# v0.2.1: short transactions (I4)

def test_rebuild_removes_in_chunks_and_drops_each_chunks_mapping_after_its_commit():
    rig = Rig(chunk=2)
    rig.populate()
    assert rig.service.rebuild("c1") == (5, True)
    assert rig.store.commits == 3
    # asked between chunks: the chunk before is committed and its mapping dropped (R9)
    assert rig.asked == [(0, 5), (1, 3), (2, 1)]   # before the first chunk too
    assert removed_types(rig) == ["episode", "season", "tvshow", "movie", "set"]
    assert rig.mapping.items_of("c1") == {}
    assert rig.mapping.watermark("c1", "lm") is None


def test_children_go_before_their_show_across_chunks():
    rig = Rig(chunk=2)
    rig.add("c1", "s1", "tvshow", "ls", path_id=7)
    rig.add("c1", "se1", "season", "ls", path_id=7)
    rig.add("c1", "se2", "season", "ls", path_id=7)
    for n in range(3):
        rig.add("c1", "e%d" % n, "episode", "ls", path_id=7)
    rig.service.rebuild("c1")
    assert removed_types(rig) == ["episode"] * 3 + ["season"] * 2 + ["tvshow"]


def test_a_stopped_rebuild_drops_watermark_and_progress_with_the_first_chunk():
    """Stopped part-way, the library has no watermark: a re-add or library-on then runs a
    first sync (R13) that writes the removed rows again. The rest is found again."""
    rig = Rig(chunk=2)
    rig.populate()
    with rig.mapping.batch():
        rig.mapping.fail(ItemRef("c1", "m9"), "bad", name="A", library_id="lm")
    rig.go_on = [True, False]

    assert rig.service.rebuild("c1") == (2, False)

    assert rig.store.commits == 1
    assert removed_types(rig) == ["episode", "season"]
    assert set(rig.mapping.items_of("c1")) == {"s1", "m1", "b1"}
    for lib in ("lm", "ls"):
        assert rig.mapping.watermark("c1", lib) is None
        assert rig.mapping.progress("c1", lib, "movie") == 0
    assert [f.ref.item_id for f in rig.mapping.failed_items("c1")] == ["m9"]

    assert rig.service.rebuild("c1") == (3, True)         # the rest is found again
    assert removed_types(rig) == ["episode", "season", "tvshow", "movie", "set"]
    assert rig.mapping.items_of("c1") == {}
    assert rig.mapping.failed_items("c1") == []


def test_a_rebuild_stopped_before_its_first_chunk_changes_nothing():
    rig = Rig(chunk=2)
    rig.populate()
    rig.go_on = [False]                                 # Kodi quits
    assert rig.service.rebuild("c1") == (0, False)
    assert rig.store.commits == 0
    assert len(rig.mapping.items_of("c1")) == 5
    assert rig.mapping.watermark("c1", "lm") == WM
    assert rig.mapping.progress("c1", "lm", "movie") == 5


def test_orphans_stopped_before_the_first_chunk_change_nothing():
    rig = orphan_rig(chunk=3)
    rig.go_on = [False]
    assert rig.service.remove_orphans({KEPT}) == (0, False)
    assert rig.store.commits == 0


def test_remove_rows_says_whether_it_finished():
    rig = Rig(chunk=2)
    rig.populate()
    rig.go_on = [True, False]
    assert rig.service.remove_rows("c1") is False
    assert rig.signal.batches == 1                      # what went is signalled
    assert rig.service.remove_rows("c1") is True


def test_extras_of_a_chunk_are_unmapped_with_it():
    rig = Rig(chunk=1)
    show = rig.add("c1", "s1", "tvshow", "ls", path_id=7)
    extra = rig.add("c1", "se9", "season", "lm", path_id=7)    # not in this rebuild
    rig.store.extra_removed[show] = [extra]
    rig.add("c1", "m1", "movie", "ls")
    rig.go_on = [True, False]
    assert rig.service.rebuild("c1", "ls") == (1, False)
    assert set(rig.mapping.items_of("c1")) == {"m1"}


def test_orphans_go_in_chunks_read_outside_the_write_transaction():
    rig = orphan_rig(chunk=3)
    assert rig.service.remove_orphans({KEPT}) == (4, True)
    assert rig.store.commits == 2
    assert removed_types(rig) == ["episode", "season", "tvshow", "movie"]
    assert rig.store.reads == 1
    assert "own_rows" not in rig.store.txn_reads
    assert "own_connection_ids" not in rig.store.txn_reads


def test_stopped_orphan_removal_keeps_the_mapping_and_secrets_until_done(tmp_path):
    secrets = FileSecrets(str(tmp_path / "secrets.json"))
    secrets.set_token(GONE, "t")
    rig = orphan_rig(secrets, chunk=3)
    rig.go_on = [True, False]

    assert rig.service.remove_orphans({KEPT}) == (3, False)

    assert {k for k, r in rig.store.rows.items() if r["cid"] == GONE} == {GONE + "m1"}
    assert set(rig.mapping.items_of(GONE)) == {"m1", "s1", "se1", "e1"}
    assert secrets.ids() == [GONE]
    assert rig.signal.batches == 1

    assert rig.service.remove_orphans({KEPT}) == (1, True)
    assert rig.mapping.items_of(GONE) == {}
    assert secrets.ids() == []


def test_an_orphan_row_gone_since_it_was_read_is_not_counted():
    rig = orphan_rig()

    real = rig.store.transaction

    def transaction():
        rig.store.rows.pop(GONE + "m1", None)           # Kodi's clean, meanwhile
        return real()
    rig.store.transaction = transaction
    assert rig.service.remove_orphans({KEPT}) == (3, True)


def test_rows_removed_before_a_busy_database_are_signalled():
    """Kodi's views drop the chunks that went, though a later one met the lock."""
    rig = Rig(chunk=2)
    rig.populate()
    rig.store.busy_from_commit = 1
    with pytest.raises(StoreBusy):
        rig.service.remove_rows("c1")
    assert rig.store.commits == 1 and rig.signal.batches == 1
    rig.store.busy_from_commit = 0
    with pytest.raises(StoreBusy):
        rig.service.rebuild("c1", "lm")             # nothing went: nothing to signal
    assert rig.signal.batches == 1


def test_orphan_rows_removed_before_a_busy_database_are_signalled():
    rig = orphan_rig(chunk=3)
    rig.store.busy_from_commit = 1
    with pytest.raises(StoreBusy):
        rig.service.remove_orphans({KEPT})
    assert rig.store.commits == 1 and rig.signal.batches == 1


# v0.3: music videos

def test_rebuild_removes_musicvideos():
    rig = Rig(chunk=2)
    rig.populate()
    rig.mapping.set_choice(LibraryChoice("srv", "lv", "c1", Mode.SYNC))
    rig.mapping.set_watermark("c1", "lv", WM)
    rig.mapping.set_progress("c1", "lv", "musicvideo", 4)
    for item_id in ("mv1", "mv2", "mv3"):
        rig.add("c1", item_id, "musicvideo", "lv")
    rig.add("c2", "mv1", "musicvideo", "lv")       # another connection's

    assert rig.service.rebuild("c1", "lv") == (3, True)

    assert rig.store.commits == 2                   # chunks of two
    assert removed_types(rig) == ["musicvideo"] * 3
    assert set(rig.mapping.items_of("c1")) == {"m1", "b1", "s1", "se1", "e1"}
    assert set(rig.mapping.items_of("c2")) == {"x1", "mv1"}
    assert "c2mv1" in rig.store.rows
    assert rig.mapping.watermark("c1", "lv") is None
    assert rig.mapping.progress("c1", "lv", "musicvideo") == 0
    assert rig.mapping.watermark("c1", "lm") == WM


def test_removed_connection_sweeps_musicvideos():
    # orphan sweep: the rows of a connection that no longer exists, in chunks, music videos
    # in the movies' rank
    rig = orphan_rig(chunk=2)
    for cid in (KEPT, GONE):
        rig.add(cid, "mv1", "musicvideo", "lv")
    assert rig.service.remove_orphans({KEPT}) == (5, True)
    assert rig.store.commits == 3
    assert removed_types(rig) == ["episode", "season", "tvshow", "movie", "musicvideo"]
    assert {r["cid"] for r in rig.store.rows.values()} == {KEPT}
    assert rig.mapping.items_of(GONE) == {}

    # remove_rows: a connection that leaves takes its music videos along, in chunks
    rig.store.removals.clear()
    commits = rig.store.commits
    rig.add(KEPT, "mv2", "musicvideo", "lv")
    assert rig.service.remove_rows(KEPT) is True
    assert rig.store.commits - commits == 3         # six rows, chunks of two
    assert sorted(removed_types(rig)) == sorted(
        ["episode", "season", "tvshow", "movie", "musicvideo", "musicvideo"])
    assert removed_types(rig)[-2:] == ["musicvideo", "musicvideo"]
    assert rig.store.rows == {}
    assert rig.mapping.items_of(KEPT) == {}


# v0.3: music (M8: songs, albums, artists after every video type)

class MusicRig(Rig):
    """Rig over the routed store: video rows in ``store``, music rows in ``music``."""

    def __init__(self, chunk=200):
        from jellybear.adapters.kodi_db.routed_store import RoutedLibraryStore
        from music_fakes import BothStores
        super().__init__(chunk)
        self.music = FakeLibraryStore()
        self.mapping = GuardedMapping(BothStores(self.store, self.music))
        self.routed = RoutedLibraryStore(self.store, self.music)
        self.service = RebuildService(self.routed, self.mapping, self.secrets, self.signal,
                                      go_on=self.ask, chunk=chunk)
        for lib in ("lm", "la"):
            self.mapping.set_choice(LibraryChoice("srv", lib, "c1", Mode.SYNC))
            self.mapping.set_watermark("c1", lib, WM)
        self.mapping.set_progress("c1", "la", "song", 4)

    def add_music(self, cid, item_id, kind, lib="la", mapped=True):
        self.ids += 1
        kref = KodiRef(kind, self.ids, None, None)
        self.music.rows[cid + item_id] = {"kref": kref, "cid": cid}
        if mapped:
            self.mapping.put_item(ItemRef(cid, item_id), lib, kref, "e", UD, kodi_db="music")
        return kref

    def populate_music(self, cid="c1"):
        self.add_music(cid, "ar1", "artist")
        self.add_music(cid, "al1", "album")
        self.add_music(cid, "s1", "song")
        self.add_music(cid, "s2", "song")


def music_removed(rig):
    return [k.kodi_type for k, _ in rig.music.removals]


def test_rebuild_removes_songs_before_albums_and_artists():
    rig = MusicRig(chunk=2)
    rig.add("c1", "m1", "movie", "lm")
    rig.populate_music()
    s2 = rig.mapping.get_item(ItemRef("c1", "s2"))[0]
    album = rig.mapping.get_item(ItemRef("c1", "al1"))[0]
    rig.music.broken.add("c1s2")                    # its own removal fails ...
    rig.music.extra_removed[album] = [s2]           # ... Kodi's album trigger takes it

    assert rig.service.rebuild("c1") == (4, True)

    # chunks: m1 s1 | s2 al1 | ar1; video first, one switch per chunk
    assert removed_types(rig) == ["movie"]
    assert music_removed(rig) == ["song", "album", "artist"]
    assert (rig.store.commits, rig.music.commits) == (1, 3)
    assert [asked for asked in rig.asked] == [(0, 5), (1, 3), (1, 1)]
    assert rig.mapping.items_of("c1") == {}          # s2 mapped back from the album's extras
    assert rig.mapping.watermark("c1", "la") is None
    assert rig.mapping.progress("c1", "la", "song") == 0
    assert set(rig.music.rows) == {"c1s2"}           # the fake keeps what the trigger took


def test_rebuild_of_music_stopped_between_chunks_resumes():
    rig = MusicRig(chunk=2)
    rig.populate_music()
    rig.add_music("c2", "s9", "song")               # another connection's
    rig.go_on = [True, False]

    assert rig.service.rebuild("c1", "la") == (2, False)
    assert set(rig.mapping.items_of("c1")) == {"al1", "ar1"}
    assert rig.mapping.watermark("c1", "la") is None    # went with the first chunk

    assert rig.service.rebuild("c1", "la") == (2, True)
    assert music_removed(rig) == ["song", "song", "album", "artist"]
    assert rig.mapping.items_of("c1") == {}
    assert set(rig.music.rows) == {"c2s9"}
    assert rig.mapping.watermark("c1", "lm") == WM


def test_orphan_music_rows_of_a_known_connection_go():
    rig = MusicRig(chunk=2)
    rig.mapping.save_connection(Connection(KEPT, "srv", "http://jf:8096", "Jelly", "u1",
                                           "ann", True, "dev"))
    rig.populate_music(KEPT)
    rig.add(GONE, "m1", "movie", "lm")
    for item_id, kind in (("ar1", "artist"), ("al1", "album"), ("s1", "song")):
        rig.add_music(GONE, item_id, kind, mapped=False)
        rig.add_music(OTHER, item_id, kind, mapped=False)    # never known here
    rig.mapping.meta_set(KNOWN_KEY, ",".join([KEPT, GONE]))

    assert rig.service.remove_orphans({KEPT}) == (4, True)

    assert removed_types(rig) == ["movie"]
    assert music_removed(rig) == ["song", "album", "artist"]
    assert {r["cid"] for r in rig.music.rows.values()} == {KEPT, OTHER}
    assert len(rig.music.rows) == 7
    assert rig.mapping.items_of(GONE) == {}
    assert len(rig.mapping.items_of(KEPT)) == 4
    assert rig.signal.batches == 1


def test_remove_rows_takes_the_music_rows_along():
    rig = MusicRig(chunk=3)
    rig.add("c1", "m1", "movie", "lm")
    rig.populate_music()
    rig.add_music("c2", "s9", "song")

    assert rig.service.remove_rows("c1") is True

    assert music_removed(rig) == ["song", "song", "album", "artist"]
    assert rig.mapping.items_of("c1") == {}
    assert set(rig.music.rows) == {"c2s9"} and rig.store.rows == {}
    assert rig.signal.batches == 1


def test_rebuild_with_music_off_keeps_the_music_mappings():
    """Music rows Jellybear cannot open this start may still be in Kodi: they stay mapped,
    the next rebuild tries them again; the video rows go."""
    from jellybear.adapters.kodi_db.routed_store import RoutedLibraryStore
    rig = MusicRig(chunk=2)
    rig.add("c1", "m1", "movie", "lm")
    rig.populate_music()
    rig.service = RebuildService(RoutedLibraryStore(rig.store, None), rig.mapping,
                                 rig.secrets, rig.signal, go_on=rig.ask, chunk=2)

    assert rig.service.rebuild("c1") == (1, True)

    assert removed_types(rig) == ["movie"] and music_removed(rig) == []
    assert set(rig.mapping.items_of("c1")) == {"ar1", "al1", "s1", "s2"}
    assert len(rig.music.rows) == 4


# v0.3 I5: rows of a former install (or another profile), removed on request

FORMER = "11111111111111111111111111111111"     # a former install's connection, music only


def strangers_rig():
    """KEPT is stored; OTHER has two movies, FORMER three music rows; neither is known."""
    rig = MusicRig()
    rig.mapping.save_connection(Connection(KEPT, "srv", "http://jf:8096", "Jelly", "u1", "ann",
                                           True, "dev"))
    rig.add(KEPT, "m1", "movie", "lm")
    rig.add_music(KEPT, "s1", "song")
    other_profiles_rows(rig)
    for item_id, kind in (("s1", "song"), ("al1", "album"), ("ar1", "artist")):
        rig.add_music(FORMER, item_id, kind, mapped=False)
    return rig


def owners(store):
    return sorted({r["cid"] for r in store.rows.values()})


def test_strangers_are_counted_per_id_with_their_music_rows():
    from jellybear.app.rebuild_service import STRANGERS_KEY, strangers_of
    rig = strangers_rig()
    assert rig.service.remove_orphans({KEPT}) == (0, True)
    assert rig.mapping.meta_get(STRANGERS_KEY) == "%s:2,%s:3" % (OTHER, FORMER)
    assert strangers_of(rig.mapping.meta_get(STRANGERS_KEY)) == {OTHER: 2, FORMER: 3}
    assert owners(rig.store) == sorted([KEPT, OTHER]) and owners(rig.music) == sorted([FORMER, KEPT])


def test_the_strangers_key_goes_once_no_stranger_is_left():
    from jellybear.app.rebuild_service import STRANGERS_KEY
    rig = strangers_rig()
    rig.service.remove_orphans({KEPT})
    rig.mapping.meta_set(KNOWN_KEY, ",".join([KEPT, OTHER, FORMER]))
    assert rig.service.remove_orphans({KEPT}) == (5, True)
    assert rig.mapping.meta_get(STRANGERS_KEY) is None


def test_the_strangers_key_is_written_only_when_it_changes():
    rig = strangers_rig()
    rig.service.remove_orphans({KEPT})
    batches = rig.mapping.batches
    rig.service.remove_orphans({KEPT})
    assert rig.mapping.batches == batches


def test_strangers_taken_on_request_are_known_and_their_rows_go():
    from jellybear.app.rebuild_service import STRANGERS_KEY, take_strangers
    rig = strangers_rig()
    rig.service.remove_orphans({KEPT})
    assert take_strangers(rig.mapping, [OTHER, FORMER]) == [OTHER, FORMER]
    known = rig.mapping.meta_get(KNOWN_KEY).split(",")
    assert OTHER in known and FORMER in known
    assert rig.mapping.meta_get(STRANGERS_KEY) is None    # the root drops the entry at once
    assert rig.service.remove_orphans({KEPT}) == (5, True)
    assert music_removed(rig) == ["song", "album", "artist"]
    assert owners(rig.store) == [KEPT] and owners(rig.music) == [KEPT]
    assert rig.mapping.meta_get(STRANGERS_KEY) is None
    assert rig.signal.batches == 1


def test_taking_one_stranger_leaves_the_other_in_the_key():
    from jellybear.app.rebuild_service import STRANGERS_KEY, take_strangers
    rig = strangers_rig()
    rig.service.remove_orphans({KEPT})
    take_strangers(rig.mapping, [FORMER])
    assert rig.mapping.meta_get(STRANGERS_KEY) == "%s:2" % OTHER
    assert rig.service.remove_orphans({KEPT}) == (3, True)
    assert owners(rig.store) == sorted([KEPT, OTHER]) and owners(rig.music) == [KEPT]
    assert rig.mapping.meta_get(STRANGERS_KEY) == "%s:2" % OTHER


def test_a_stored_connection_is_never_taken():
    from jellybear.app.rebuild_service import take_strangers
    rig = strangers_rig()
    rig.service.remove_orphans({KEPT})
    assert take_strangers(rig.mapping, [KEPT, OTHER]) == [OTHER]
    assert rig.service.remove_orphans(set()) == (2, True)
    assert owners(rig.store) == [KEPT] and owners(rig.music) == sorted([FORMER, KEPT])
    assert len(rig.mapping.items_of(KEPT)) == 2


@pytest.mark.parametrize("value, found", [
    (None, {}), ("", {}), ("a:1", {"a": 1}), ("a:1,b:x,c,:2,d:0", {"a": 1})])
def test_strangers_of_skips_malformed_parts(value, found):
    from jellybear.app.rebuild_service import strangers_of
    assert strangers_of(value) == found


def test_music_rows_without_a_music_db_are_skipped_without_a_warning_each(caplog):
    """M8: one info line per run, no warning per row; the rows stay mapped."""
    import logging
    from jellybear import log
    from jellybear.adapters.kodi_db.routed_store import RoutedLibraryStore
    rig = MusicRig(chunk=2)
    rig.populate_music()
    rig.service = RebuildService(RoutedLibraryStore(rig.store, None), rig.mapping,
                                 rig.secrets, rig.signal, go_on=rig.ask, chunk=2)
    logger = log.get("app.rebuild_service")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.DEBUG):
            rig.service.rebuild("c1", "la")
            rig.service.rebuild("c1", "la")
    finally:
        logger.removeHandler(caplog.handler)

    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert caplog.text.count("music database not usable") == 1
    assert set(rig.mapping.items_of("c1")) == {"ar1", "al1", "s1", "s2"}
