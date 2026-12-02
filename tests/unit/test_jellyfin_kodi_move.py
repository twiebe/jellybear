import pytest

from fakes import FakeJfkSource, FakeLibraryStore, FakeSignal, GuardedMapping
from jellybear.app.jellyfin_kodi_move import (CHUNK, MOVE_KEY, OFFERED_KEY, MoveService,
                                              Moved)
from jellybear.domain.jellyfin_kodi import JfkRow
from jellybear.ports.library_store import StoreBusy


def jfk_rows(count):
    return [JfkRow("j%04d" % i, "episode", i, i, 1, 7) for i in range(1, count + 1)]


class Mapping(GuardedMapping):
    """Meta writes recorded; none while a Kodi transaction is open."""

    def __init__(self, store):
        super().__init__(store)
        self.meta_writes = []

    def meta_set(self, key, value):
        assert not self._store.in_transaction, "meta written inside a Kodi transaction"
        self.meta_writes.append((key, value))
        super().meta_set(key, value)


class Rig:
    def __init__(self, rows=(), chunk=200, **source):
        self.store = FakeLibraryStore()
        self.mapping = Mapping(self.store)
        self.signal = FakeSignal()
        self.source = FakeJfkSource(rows, **source)
        self.go_on = []         # answers of go_on, in order; empty: go on
        self.asked = []         # Kodi commits when go_on was asked
        self.service = MoveService(self.store, self.source, self.mapping, self.signal,
                                   go_on=self.ask, chunk=chunk)

    def ask(self):
        self.asked.append(self.store.commits)
        return self.go_on.pop(0) if self.go_on else True

    def key(self):
        return self.mapping.meta_get(MOVE_KEY)


def test_values():
    assert (MOVE_KEY, OFFERED_KEY, CHUNK) == ("jellyfin_kodi.move", "jellyfin_kodi.offered",
                                              200)


def test_runs_in_order_in_chunks():
    rows = jfk_rows(450)
    rig = Rig(rows, direct=True)
    rig.store.jfk_shared = [2, 0, 3]
    rig.service.request()
    assert rig.service.run() == Moved(450, 5, 0, True, False)
    assert rig.store.commits == 3
    assert rig.asked == [0, 1, 2]
    assert [jid for jid, _ in rig.store.jfk_calls] == [r.jellyfin_id for r in rows]
    assert {direct for _, direct in rig.store.jfk_calls} == {True}
    assert rig.store.jfk_sweeps == [2, 0, 3]
    assert rig.source.reads.count("direct_paths") == 1
    assert rig.source.reads.index("fingerprint") < rig.source.reads.index("rows")
    assert rig.key() == "done:fp1"
    assert rig.signal.batches == 1


def test_stop_and_resume_equals_one_run():
    rows = jfk_rows(450)
    single = Rig(rows)
    single.service.request()
    whole = single.service.run()

    rig = Rig(rows)
    rig.service.request()
    rig.go_on = [True, False]
    first = rig.service.run()
    assert first == Moved(200, 0, 0, False, False)
    assert rig.key() == "due"
    assert rig.service.due() and rig.service.pending()
    assert rig.signal.batches == 1
    second = rig.service.run()
    assert second.done and second.removed == 250
    assert first.removed + second.removed == whole.removed == 450
    assert rig.store.jfk_gone == single.store.jfk_gone
    assert rig.key() == single.key() == "done:fp1"
    assert not rig.service.pending()


def test_one_failing_row_is_kept_and_counted():
    rows = jfk_rows(5)
    rig = Rig(rows, chunk=2)
    rig.store.broken = {"j0003"}
    rig.service.request()
    assert rig.service.run() == Moved(4, 0, 1, True, False)
    assert rig.store.jfk_gone == {"j0001", "j0002", "j0004", "j0005"}
    assert len(rig.store.jfk_sweeps) == 3
    assert rig.key() == "kept:fp1"


def test_rows_not_theirs_count_nowhere():
    rows = jfk_rows(3)
    rig = Rig(rows)
    rig.store.jfk_gone = {"j0002"}
    assert rig.service.run() == Moved(2, 0, 0, True, False)


def test_unreadable_source_clears_due():
    rig = Rig(jfk_rows(3))
    rig.service.request()
    rig.source.unreadable = True
    assert rig.service.run() == Moved(0, 0, 0, False, True)
    assert rig.key() is None and not rig.service.due()     # no retry at every start
    assert rig.store.commits == 0
    assert rig.signal.batches == 0
    assert rig.service.pending()


def test_store_busy_propagates_and_keeps_due():
    rig = Rig(jfk_rows(5), chunk=2)
    rig.store.busy = {"j0004"}
    rig.service.request()
    with pytest.raises(StoreBusy):
        rig.service.run()
    assert rig.key() == "due"
    assert rig.store.jfk_gone == {"j0001", "j0002"}
    assert rig.store.commits == 1
    assert rig.signal.batches == 1      # the committed chunk leaves Kodi's views


def test_done_hides_and_changed_fingerprint_runs_again():
    rig = Rig(jfk_rows(3))
    assert rig.service.pending()
    rig.service.request()
    assert rig.service.due()
    rig.service.run()
    assert not rig.service.pending()
    assert not rig.service.due()
    rig.source.fp = "fp2"
    assert rig.service.pending()
    rig.source.unreadable = True
    assert rig.service.pending()        # unreadable while found: still offered
    rig.source.is_found = False
    assert not rig.service.pending()


def test_offer_once():
    rig = Rig(jfk_rows(3))
    assert rig.service.should_offer()
    rig.service.mark_offered()
    assert rig.mapping.meta_get(OFFERED_KEY) is not None
    assert not rig.service.should_offer()

    gone = Rig(jfk_rows(3), found=False)
    assert not gone.service.should_offer()

    done = Rig(jfk_rows(3))
    done.service.run()
    assert not done.service.should_offer()


def test_signal_after_commit():
    rig = Rig(jfk_rows(3))
    assert rig.service.run().removed == 3
    assert rig.signal.batches == 1

    again = Rig(jfk_rows(3))
    again.store.jfk_gone = {"j0001", "j0002", "j0003"}
    assert again.service.run() == Moved(0, 0, 0, True, False)
    assert again.signal.batches == 0    # nothing changed in Kodi


def test_signal_after_commit_on_an_exception():
    rig = Rig(jfk_rows(5), chunk=2)
    rig.store.busy = {"j0005"}
    with pytest.raises(StoreBusy):
        rig.service.run()
    assert rig.signal.batches == 1


def test_signal_failure_on_the_way_out_keeps_the_error():
    rig = Rig(jfk_rows(5), chunk=2)
    rig.store.busy = {"j0005"}

    def broken():
        raise RuntimeError("signal")

    rig.signal.batch_written = broken
    with pytest.raises(StoreBusy):
        rig.service.run()


def test_meta_writes_go_through_meta_set_outside_the_transaction():
    rig = Rig(jfk_rows(3))
    rig.service.request()
    rig.service.run()
    assert rig.mapping.meta_writes == [(MOVE_KEY, "due"), (MOVE_KEY, "done:fp1")]


def test_kept_rows_keep_the_move_offered_until_a_clean_run():
    rig = Rig(jfk_rows(3))
    rig.store.broken = {"j0002"}
    rig.service.request()
    assert rig.service.run() == Moved(2, 0, 1, True, False)
    assert rig.key() == "kept:fp1"
    assert rig.service.pending()
    assert not rig.service.due()
    rig.store.broken = set()
    assert rig.service.run() == Moved(1, 0, 0, True, False)
    assert rig.key() == "done:fp1"
    assert not rig.service.pending()


def test_a_gone_source_clears_due_quietly():
    rig = Rig(jfk_rows(3), found=False)
    rig.mapping.meta_set(MOVE_KEY, "due")
    assert rig.service.run() == Moved(0, 0, 0, False, False, gone=True)
    assert rig.key() is None
    assert rig.source.reads == [] and rig.store.commits == 0


def test_sync_off_hides_the_move():
    rig = Rig(jfk_rows(3))
    sync = [False]
    service = MoveService(rig.store, rig.source, rig.mapping, rig.signal,
                          sync_on=lambda: sync[0])
    assert not service.pending() and not service.should_offer()
    sync[0] = True
    assert service.pending() and service.should_offer()


def test_no_offer_while_no_library_syncs():
    rig = Rig(jfk_rows(3))
    syncing = [False]
    service = MoveService(rig.store, rig.source, rig.mapping, rig.signal,
                          syncing=lambda: syncing[0])
    assert service.pending() and not service.should_offer()    # the root entry stays
    syncing[0] = True
    assert service.should_offer()


def test_installed_but_never_synced_is_nothing_to_remove():
    rig = Rig(jfk_rows(3))
    rig.source.missing = True
    assert not rig.service.pending() and not rig.service.should_offer()
    rig.mapping.meta_set(MOVE_KEY, "due")
    assert rig.service.run() == Moved(0, 0, 0, False, False, gone=True)
    assert rig.key() is None and rig.store.commits == 0
