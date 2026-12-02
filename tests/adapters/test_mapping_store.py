import sqlite3
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.domain.model import (Connection, FailedItem, ItemRef, KodiRef, LibraryChoice,
                                    Mode, QueuedUserData, UserData)
from jellybear.ports.mapping_store import MappingDamaged, MappingTooNew, MappingUnusable
from shared_marks import is_marked, mark_shared

REF = ItemRef("c1", "i1")
UD = UserData(True, 2, 61.5, None, False)


def conn(cid):
    return Connection(cid, "s1", "http://x", "Srv", "u1", "bob", True, "dev")


@pytest.fixture
def store(tmp_path):
    s = SqliteMappingStore(str(tmp_path / "jellybear.db"))
    yield s
    s.close()


def test_connection_round_trip(store):
    store.save_connection(conn("c1"))
    store.save_connection(conn("c1"))
    assert store.connections() == [conn("c1")]


def test_connection_name_round_trips_and_a_rename_is_stored(store):
    named = Connection("c1", "s1", "http://x", "Srv", "u1", "bob", True, "dev", "Wohnzimmer")
    store.save_connection(named)
    assert store.connections() == [named]
    store.save_connection(replace(named, name=""))
    assert store.connections()[0].name == ""


def test_choice_unique_per_server_library(store):
    store.set_choice(LibraryChoice("s1", "L", "c1", Mode.SYNC))
    with pytest.raises(ValueError):
        store.set_choice(LibraryChoice("s1", "L", "c2", Mode.SYNC))
    assert store.choices() == [LibraryChoice("s1", "L", "c1", Mode.SYNC)]


def test_own_choice_can_change_mode(store):
    store.set_choice(LibraryChoice("s1", "L", "c1", Mode.SYNC))
    store.set_choice(LibraryChoice("s1", "L", "c1", Mode.OFF))
    assert store.choices() == [LibraryChoice("s1", "L", "c1", Mode.OFF)]


def test_off_choice_of_other_connection_is_replaced(store):
    store.set_choice(LibraryChoice("s1", "L", "c1", Mode.OFF))
    store.set_choice(LibraryChoice("s1", "L", "c2", Mode.SYNC))
    assert store.choices() == [LibraryChoice("s1", "L", "c2", Mode.SYNC)]


def test_off_attempt_keeps_other_connections_choice(store):
    store.set_choice(LibraryChoice("s1", "L", "c1", Mode.SYNC))
    with pytest.raises(ValueError):
        store.set_choice(LibraryChoice("s1", "L", "c2", Mode.OFF))
    assert store.choices() == [LibraryChoice("s1", "L", "c1", Mode.SYNC)]


def test_newer_schema_is_refused(tmp_path):
    path = str(tmp_path / "jellybear.db")
    s = SqliteMappingStore(path)
    s.meta_set("schema_version", "5")
    s.close()
    with pytest.raises(MappingTooNew):
        SqliteMappingStore(path)


@pytest.mark.parametrize("content", [b"not a database at all" * 300, b"SQLite format 3\x00"
                                     + b"\xff" * 4000])
def test_a_damaged_file_is_refused_as_damaged(tmp_path, content):
    path = tmp_path / "jellybear.db"
    path.write_bytes(content)
    with pytest.raises(MappingDamaged):
        SqliteMappingStore(str(path))


def test_a_locked_file_is_not_called_damaged(tmp_path):
    path = str(tmp_path / "jellybear.db")
    SqliteMappingStore(path).close()
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(sqlite3.OperationalError) as e:
            SqliteMappingStore(path, timeout=0)
        assert not isinstance(e.value, MappingUnusable)
    finally:
        db.execute("ROLLBACK")
        db.close()


def test_item_round_trip_and_reverse_lookup(store):
    store.put_item(REF, "L", KodiRef("movie", 7, 11, 3), "etag1", UD, kodi_db="video")
    assert store.get_item(REF) == (KodiRef("movie", 7, 11, 3), "etag1")
    assert store.ref_for_kodi("movie", 7) == REF
    assert store.ref_for_kodi("movie", 8) is None
    assert store.user_data_of(REF) == UD


def test_kodiref_without_file_and_path(store):
    store.put_item(REF, "L", KodiRef("season", 4, None, None), "e", UD, kodi_db="video")
    assert store.get_item(REF)[0] == KodiRef("season", 4, None, None)


def test_runtime_round_trip(store):
    assert store.runtime_of(REF) is None
    store.put_item(REF, "L", KodiRef("movie", 7, 11, 3), "e", UD, kodi_db="video")
    assert store.runtime_of(REF) == 0.0
    store.put_item(REF, "L", KodiRef("movie", 7, 11, 3), "e", UD, kodi_db="video",
                   runtime_seconds=5400)
    assert store.runtime_of(REF) == 5400.0


def test_user_data_of_missing_item(store):
    assert store.user_data_of(REF) is None
    assert store.get_item(REF) is None


def test_set_user_data_and_drop(store):
    store.put_item(REF, "L", KodiRef("movie", 7, 11, 3), "e", UD, kodi_db="video")
    store.set_user_data(REF, UserData(False, 0, 0.0, None, True))
    assert store.user_data_of(REF) == UserData(False, 0, 0.0, None, False)
    store.drop_item(REF)
    assert store.get_item(REF) is None and store.ref_for_kodi("movie", 7) is None


def test_items_of_by_connection_and_library(store):
    a, b, c = ItemRef("c1", "a"), ItemRef("c1", "b"), ItemRef("c2", "c")
    store.put_item(a, "L1", KodiRef("movie", 1, 1, 1), "ea", UD, kodi_db="video")
    store.put_item(b, "L2", KodiRef("movie", 2, 2, 2), "eb", UD, kodi_db="video")
    store.put_item(c, "L1", KodiRef("movie", 3, 3, 3), "ec", UD, kodi_db="video")
    assert set(store.items_of("c1")) == {"a", "b"}
    assert store.items_of("c1", "L1") == {"a": (KodiRef("movie", 1, 1, 1), "ea")}


def test_watermark_is_utc_aware(store):
    assert store.watermark("c1", "L") is None
    dt = datetime(2026, 11, 29, 10, 30, 5, 123456, tzinfo=timezone.utc)
    store.set_watermark("c1", "L", dt)
    assert store.watermark("c1", "L") == dt
    assert store.watermark("c1", "L").utcoffset().total_seconds() == 0
    later = datetime(2026, 11, 30, tzinfo=timezone.utc)
    store.set_watermark("c1", "L", later)
    assert store.watermark("c1", "L") == later


def test_progress_per_kind_and_clear(store):
    assert store.progress("c1", "L", "Movie") == 0
    store.set_progress("c1", "L", "Movie", 200)
    store.set_progress("c1", "L", "Episode", 50)
    store.set_progress("c1", "L", "Movie", 300)
    assert store.progress("c1", "L", "Movie") == 300
    assert store.progress("c1", "L", "Episode") == 50
    store.clear_progress("c1", "L")
    assert store.progress("c1", "L", "Movie") == 0
    assert store.progress("c1", "L", "Episode") == 0


def test_failures_count_tries(store):
    store.fail(REF, "x")
    store.fail(REF, "y")
    assert store.failures("c1") == [(REF, 2)]
    assert store.failures("c2") == []
    store.clear_failure(REF)
    assert store.failures("c1") == []


def test_meta(store):
    assert store.meta_get("k") is None
    store.meta_set("k", "v")
    store.meta_set("k", "w")
    assert store.meta_get("k") == "w"


def test_remove_connection_drops_its_rows(store):
    other = ItemRef("c2", "i1")
    for cid in ("c1", "c2"):
        store.save_connection(conn(cid))
        store.set_choice(LibraryChoice("s1", "L" + cid, cid, Mode.SYNC))
        store.put_item(ItemRef(cid, "i1"), "L", KodiRef("movie", 7 if cid == "c1" else 8, 1, 1),
                       "e", UD, kodi_db="video")
        store.set_watermark(cid, "L", datetime(2026, 1, 1, tzinfo=timezone.utc))
        store.set_progress(cid, "L", "Movie", 10)
        store.fail(ItemRef(cid, "bad"), "boom")
    mark_shared(store, "genre", 1, "g")
    store.remove_connection("c1")
    assert [c.id for c in store.connections()] == ["c2"]
    assert [c.connection_id for c in store.choices()] == ["c2"]
    assert store.items_of("c1") == {}
    assert store.ref_for_kodi("movie", 7) is None
    assert store.watermark("c1", "L") is None
    assert store.progress("c1", "L", "Movie") == 0
    assert store.failures("c1") == []
    assert store.get_item(other) is not None
    assert store.watermark("c2", "L") is not None
    assert store.failures("c2") == [(ItemRef("c2", "bad"), 1)]
    assert is_marked(store, "genre", 1)


def test_remove_connection_drops_its_meta_keys(store):
    for cid in ("c1", "c11"):
        store.save_connection(conn(cid))
        for key in ("shared_sets:%s:L", "first_sync:%s:L", "password_rejected:%s"):
            store.meta_set(key % cid, "1")
    store.meta_set("connections.known", "c1,c11")
    store.meta_set("rebuild.due", "c1")
    store.remove_connection("c1")
    assert store.meta_get("shared_sets:c1:L") is None
    assert store.meta_get("first_sync:c1:L") is None
    assert store.meta_get("password_rejected:c1") is None
    assert store.meta_get("shared_sets:c11:L") == "1"
    assert store.meta_get("first_sync:c11:L") == "1"
    assert store.meta_get("password_rejected:c11") == "1"
    assert store.meta_get("connections.known") == "c1,c11"     # not a key of c1
    assert store.meta_get("rebuild.due") == "c1"


def test_meta_delete_drops_one_key(store):
    store.meta_set("a", "1")
    store.meta_set("b", "2")
    store.meta_delete("a")
    store.meta_delete("missing")
    assert store.meta_get("a") is None and store.meta_get("b") == "2"


def test_reopen_keeps_schema_version_and_data(tmp_path):
    path = str(tmp_path / "jellybear.db")
    s = SqliteMappingStore(path)
    assert s.meta_get("schema_version") == "4"
    mark_shared(s, "tag", 9, "t")
    s.close()
    s = SqliteMappingStore(path)
    assert s.meta_get("schema_version") == "4"
    assert is_marked(s, "tag", 9)
    s.close()


SONG = KodiRef("song", 7, None, 4)
MOVIE = KodiRef("movie", 7, 3, 2)
SONG_REF = ItemRef("c1", "song1")


def put_both(store, lib_movie="L", lib_song="M"):
    store.put_item(REF, lib_movie, MOVIE, "e", UD, kodi_db="video")
    store.put_item(SONG_REF, lib_song, SONG, "es", UD, kodi_db="music")


def test_kodi_db_is_written_and_filtered(store):
    put_both(store)
    assert store.items_of("c1", kodi_db="music") == {"song1": (SONG, "es")}
    assert store.items_of("c1", kodi_db="video") == {"i1": (MOVIE, "e")}
    assert set(store.items_of("c1")) == {"i1", "song1"}
    assert store.get_item(SONG_REF, kodi_db="video") is None
    assert store.get_item(SONG_REF, kodi_db="music") == (SONG, "es")
    assert store.get_item(SONG_REF) == (SONG, "es")


def test_put_item_refuses_a_db_that_does_not_fit(store):
    with pytest.raises(ValueError):
        store.put_item(SONG_REF, "M", SONG, "e", UD, kodi_db="video")
    with pytest.raises(ValueError):
        store.put_item(REF, "L", MOVIE, "e", UD, kodi_db="music")
    with pytest.raises(ValueError, match="unknown Kodi database"):
        store.put_item(REF, "L", MOVIE, "e", UD, kodi_db="pictures")
    assert store.items_of("c1") == {}


def test_ref_for_kodi_derives_the_db(store):
    put_both(store)
    assert store.ref_for_kodi("song", 7) == SONG_REF
    assert store.ref_for_kodi("movie", 7) == REF
    assert store.ref_for_kodi("movie", 7, kodi_db="music") is None
    assert store.ref_for_kodi("song", 7, kodi_db="music") == SONG_REF



def test_refs_for_kodi_lists_every_item_mapped_to_a_row(store):
    put_both(store)
    newer = ItemRef("c1", "zzz")
    store.put_item(newer, "L", MOVIE, "e", UD, kodi_db="video")
    assert store.refs_for_kodi("movie", 7) == [REF, newer]
    assert store.refs_for_kodi("song", 7) == [SONG_REF]
    assert store.refs_for_kodi("movie", 8) == []

def test_items_after_and_libraries_of_filter(store):
    put_both(store)
    assert store.items_after(("", ""), 10, kodi_db="music") == [(SONG_REF, SONG)]
    assert store.items_after(("", ""), 10, kodi_db="video") == [(REF, KodiRef("movie", 7, 3, 2))]
    assert [r for r, _ in store.items_after(("", ""), 10)] == [REF, SONG_REF]
    assert store.libraries_of("c1", ["i1", "song1"]) == {"i1": "L", "song1": "M"}
    assert store.libraries_of("c1", ["i1", "song1"], kodi_db="music") == {"song1": "M"}
    assert store.items_of("c1", "M", kodi_db="video") == {}


def test_drop_item_of_another_db_keeps_the_row(store):
    put_both(store)
    store.drop_item(SONG_REF, kodi_db="video")
    assert store.get_item(SONG_REF) is not None
    store.drop_item(SONG_REF, kodi_db="music")
    assert store.get_item(SONG_REF) is None
    store.drop_item(REF)
    assert store.get_item(REF) is None


def test_kodi_db_survives_an_update(store):
    store.put_item(SONG_REF, "M", SONG, "e1", UD, kodi_db="music")
    store.put_item(SONG_REF, "M", SONG, "e2", UD, kodi_db="music")
    assert store.get_item(SONG_REF, kodi_db="music") == (SONG, "e2")
    assert store.ref_for_kodi("song", 7) == SONG_REF


def test_schema_is_4_so_0_2_1_refuses_the_file(tmp_path):
    from jellybear.adapters.mapping import store as store_mod
    assert store_mod.SCHEMA_VERSION == 4
    s = SqliteMappingStore(str(tmp_path / "jellybear.db"))
    assert s.meta_get("schema_version") == "4"
    s.close()


def test_kodi_db_of():
    from jellybear.domain.music import KODI_DBS, MUSIC_KODI_TYPES, kodi_db_of
    assert KODI_DBS == ("video", "music")
    assert {kodi_db_of(t) for t in MUSIC_KODI_TYPES} == {"music"}
    assert {kodi_db_of(t) for t in ("movie", "tvshow", "season", "episode", "set",
                                    "musicvideo")} == {"video"}


def test_batch_commits_its_writes_together(store, tmp_path):
    other = SqliteMappingStore(str(tmp_path / "jellybear.db"))
    with store.batch():
        store.put_item(REF, "L1", KodiRef("movie", 1, 2, 3), "e", UD, kodi_db="video")
        store.set_progress("c1", "L1", "movie", 150)
        assert other.get_item(REF) is None          # not visible before the commit
    assert other.get_item(REF) == (KodiRef("movie", 1, 2, 3), "e")
    assert other.progress("c1", "L1", "movie") == 150
    other.close()


def test_batch_rolls_back_on_error(store):
    with pytest.raises(RuntimeError):
        with store.batch():
            store.put_item(REF, "L1", KodiRef("movie", 1, 2, 3), "e", UD, kodi_db="video")
            store.set_progress("c1", "L1", "movie", 150)
            raise RuntimeError("crash")
    assert store.get_item(REF) is None
    assert store.progress("c1", "L1", "movie") == 0


class _FailingCommit:
    """The store's connection, with one COMMIT that fails (e.g. disk full at commit)."""

    def __init__(self, db):
        self.db = db

    def execute(self, sql, *args):
        if sql == "COMMIT":
            raise sqlite3.OperationalError("disk I/O error")
        return self.db.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self.db, name)


def test_failed_commit_rolls_back(store):
    real = store._db
    store._db = _FailingCommit(real)
    with pytest.raises(sqlite3.OperationalError):
        store.set_choice(LibraryChoice("s1", "L1", "c1", Mode.SYNC))
    store._db = real
    assert not real.in_transaction
    assert store.choices() == []


def test_open_takes_no_write_lock_on_an_existing_db(tmp_path, monkeypatch):
    path = str(tmp_path / "jellybear.db")
    SqliteMappingStore(path).close()
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")          # e.g. the service mid-batch
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect",
                        lambda p, timeout=5.0, **kw: connect(p, timeout=0.1, **kw))
    try:
        reader = SqliteMappingStore(path)
        assert reader.connections() == []
        reader.close()
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_fail_keeps_name_and_library_and_counts_tries(store):
    store.fail(REF, "e1", name="Alpha", library_id="L")
    store.fail(REF, "e2")
    assert store.failed_items() == [FailedItem(REF, "Alpha", "L", "e2", 2)]
    store.fail(REF, "e3", name="Beta", library_id="M")
    assert store.failed_items() == [FailedItem(REF, "Beta", "M", "e3", 3)]
    assert store.failures("c1") == [(REF, 3)]


def test_failed_items_filters_by_min_tries(store):
    once, twice, other = ItemRef("c1", "a"), ItemRef("c1", "b"), ItemRef("c2", "c")
    store.fail(once, "x")
    store.fail(twice, "x")
    store.fail(twice, "x")
    store.fail(other, "x")
    store.fail(other, "x")
    assert [f.ref for f in store.failed_items()] == [once, twice, other]
    assert [f.ref for f in store.failed_items(min_tries=2)] == [twice, other]
    assert [f.ref for f in store.failed_items("c1", min_tries=2)] == [twice]
    assert [f.ref for f in store.failed_items("c2")] == [other]


def test_clear_failures_of_one_library(store):
    store.fail(ItemRef("c1", "a"), "x", library_id="L")
    store.fail(ItemRef("c1", "b"), "x", library_id="M")
    store.fail(ItemRef("c2", "c"), "x", library_id="L")
    store.clear_failures("c1", "L")
    assert [f.ref.item_id for f in store.failed_items()] == ["b", "c"]
    store.clear_failures("c1")
    assert [f.ref.item_id for f in store.failed_items()] == ["c"]


def test_unmapped_failures_ignores_mapped_items(store):
    store.put_item(ItemRef("c1", "mapped"), "L", KodiRef("movie", 1, 1, 1), "e", UD,
                   kodi_db="video")
    store.fail(ItemRef("c1", "mapped"), "x", library_id="L")
    store.fail(ItemRef("c1", "new1"), "x", library_id="L")
    store.fail(ItemRef("c1", "new2"), "x", library_id="L")
    store.fail(ItemRef("c1", "elsewhere"), "x", library_id="M")
    store.fail(ItemRef("c2", "new3"), "x", library_id="L")
    assert store.unmapped_failures("c1", "L") == 2
    assert store.unmapped_failures("c1", "X") == 0


def test_queued_user_data_latest_wins_and_drops(store):
    t1 = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 11, 30, 12, 0, 0, 500000, tzinfo=timezone.utc)
    other = ItemRef("c1", "i2")
    store.queue_user_data(REF, True, 1, t1)
    store.queue_user_data(other, None, 0, t1)
    store.queue_user_data(REF, False, 0, t2)
    store.queue_user_data(ItemRef("c2", "i1"), True, 4, t1)
    assert store.queued_user_data("c1") == [QueuedUserData(REF, False, 0, t2),
                                            QueuedUserData(other, None, 0, t1)]
    got = store.queued_user_data("c1")[0].queued_at
    assert got.tzinfo is not None and got == t2
    store.drop_queued_user_data(REF)
    assert store.queued_user_data("c1") == [QueuedUserData(other, None, 0, t1)]
    assert len(store.queued_user_data("c2")) == 1


def test_libraries_of_reads_only_the_given_ids(store):
    for i, lib in ((5, "L"), (600, "M"), (1100, "L"), (1500, "L")):
        store.put_item(ItemRef("c1", "i%d" % i), lib, KodiRef("movie", i, i, 1), "e", UD,
                       kodi_db="video")
    store.put_item(ItemRef("c2", "i5"), "Z", KodiRef("movie", 9999, 1, 1), "e", UD, kodi_db="video")
    ids = ["i%d" % i for i in range(1200)]
    assert store.libraries_of("c1", ids) == {"i5": "L", "i600": "M", "i1100": "L"}
    assert store.libraries_of("c1", []) == {}


def test_items_after_pages_in_a_fixed_order(store):
    rows = [("c2", "a"), ("c1", "b"), ("c1", "a"), ("c2", "c"), ("c1", "c")]
    for n, (cid, iid) in enumerate(rows):
        store.put_item(ItemRef(cid, iid), "L", KodiRef("movie", n, n, None), "e", UD,
                       kodi_db="video")
    seen = []
    cursor = ("", "")
    while True:
        page = store.items_after(cursor, 2)
        if not page:
            break
        assert len(page) <= 2
        seen.extend(page)
        last = page[-1][0]
        cursor = (last.connection_id, last.item_id)
    assert [(r.connection_id, r.item_id) for r, _ in seen] == sorted(rows)
    assert seen[0][1] == KodiRef("movie", 2, 2, None)


def test_orphan_connection_ids(store):
    store.save_connection(conn("c1"))
    store.put_item(ItemRef("c1", "i1"), "L", KodiRef("movie", 1, 1, 1), "e", UD, kodi_db="video")
    store.put_item(ItemRef("c2", "i1"), "L", KodiRef("movie", 2, 2, 1), "e", UD, kodi_db="video")
    assert store.orphan_connection_ids() == ["c2"]
    store.set_choice(LibraryChoice("s1", "L", "c3", Mode.SYNC))
    store.set_watermark("c4", "L", datetime(2026, 1, 1, tzinfo=timezone.utc))
    store.set_progress("c5", "L", "Movie", 1)
    store.fail(ItemRef("c6", "x"), "boom")
    store.queue_user_data(ItemRef("c7", "x"), True, 1, datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert store.orphan_connection_ids() == ["c2", "c3", "c4", "c5", "c6", "c7"]


def test_remove_connection_joins_an_open_batch(store):
    store.save_connection(conn("c1"))
    with pytest.raises(RuntimeError):
        with store.batch():
            store.remove_connection("c1")
            store.meta_set("k", "v")
            raise RuntimeError("rolled back together")
    assert [c.id for c in store.connections()] == ["c1"] and store.meta_get("k") is None
    with store.batch():
        store.remove_connection("c1")
        store.meta_set("k", "v")
    assert store.connections() == [] and store.meta_get("k") == "v"


def test_remove_connection_also_drops_queued_user_data(store):
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store.queue_user_data(ItemRef("c1", "a"), True, 1, t)
    store.queue_user_data(ItemRef("c2", "a"), True, 1, t)
    store.remove_connection("c1")
    assert store.queued_user_data("c1") == []
    assert store.queued_user_data("c2") == [QueuedUserData(ItemRef("c2", "a"), True, 1, t)]


def test_fail_keeps_the_moment_of_the_last_try(store):
    from datetime import datetime, timezone
    first = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
    store.fail(REF, "e1", at=first)
    assert store.failed_items()[0].last_try == first
    later = datetime(2026, 3, 1, 13, 30, tzinfo=timezone.utc)
    store.fail(REF, "e2", at=later)
    assert store.failed_items()[0].last_try == later
    store.fail(REF, "e3")                           # the wall clock
    assert store.failed_items()[0].last_try > later
