"""The service loop runs the removal of jellyfin-kodi's rows (R-M6, R-M10)."""
from jellybear import strings
from jellybear.app.jellyfin_kodi_move import MOVE_KEY, Moved
from jellybear.app.service_loop import BUSY_PAUSE
from jellybear.ports.library_store import StoreBusy

from test_service_loop import Rig, idle, playing


class FakeMove:
    """MoveService as the loop sees it: the key lives in the real mapping."""

    def __init__(self, mapping):
        self.mapping = mapping
        self.runs = 0
        self.results = []           # Moved of each run; empty: a complete run
        self.errors = []            # raised by the next runs, in order

    def request(self):
        self.mapping.meta_set(MOVE_KEY, "due")

    def due(self):
        return self.mapping.meta_get(MOVE_KEY) == "due"

    def run(self):
        self.runs += 1
        if self.errors:
            raise self.errors.pop(0)
        moved = self.results.pop(0) if self.results else Moved(5, 2, 0, True, False)
        if moved.unreadable or moved.gone:
            self.mapping.meta_delete(MOVE_KEY)
        if moved.done:
            self.mapping.meta_set(MOVE_KEY, ("kept:" if moved.kept else "done:") + "fp")
        return moved


class MoveRig(Rig):
    def __init__(self, tmp_path, enabled=False, **kw):
        self.oks = []
        self.enabled = enabled
        self.move = None
        super().__init__(tmp_path, **kw)

    def service_kw(self):
        self.move = FakeMove(self.mapping)
        return dict(move=self.move, ok=lambda heading, text: self.oks.append((heading, text)),
                    move_enabled=lambda: self.enabled)


def make(tmp_path, **kw):
    return MoveRig(tmp_path, **kw)


def test_ipc_move_sets_due_and_runs(tmp_path):
    r = make(tmp_path).started()
    assert r.service.handle_ipc({"op": "move_jellyfin_kodi"}) == {"ok": True}
    assert r.move.runs == 0 and r.mapping.meta_get(MOVE_KEY) is None   # answered at once
    r.state = playing()
    r.service.cycle()
    assert r.mapping.meta_get(MOVE_KEY) == "due"    # requested on the worker
    assert r.move.runs == 0                         # behind the playback gate
    r.state = idle(seconds_since_stop=5.0)
    r.service.cycle()
    assert r.move.runs == 1
    assert r.mapping.meta_get(MOVE_KEY) == "done:fp"
    r.service.cycle()
    assert r.move.runs == 1
    r.mapping.close()


def test_due_move_resumes_at_start(tmp_path):
    r = make(tmp_path)
    r.mapping.meta_set(MOVE_KEY, "due")
    r.started()
    assert r.move.runs == 0
    r.service.cycle()
    assert r.move.runs == 1
    r.mapping.close()


def test_no_run_at_start_when_not_due(tmp_path):
    r = make(tmp_path)
    r.mapping.meta_set(MOVE_KEY, "done:fp")
    r.started()
    r.service.cycle()
    assert r.move.runs == 0
    r.mapping.close()


def test_stopped_move_stays_due(tmp_path):
    r = make(tmp_path).started()
    r.move.results = [Moved(3, 1, 0, False, False)]
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()
    assert r.move.runs == 1                         # one attempt per pass, no spinning
    assert r.mapping.meta_get(MOVE_KEY) == "due"
    assert r.notified == [] and r.oks == []
    r.service.cycle()
    assert r.move.runs == 2
    assert r.mapping.meta_get(MOVE_KEY) == "done:fp"
    assert r.notified == [str(strings.MOVE_DONE)]
    r.mapping.close()


def test_busy_move_waits_for_the_pause(tmp_path):
    r = make(tmp_path).started()
    r.move.errors = [StoreBusy("Kodi video DB stays locked")]
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()
    assert r.move.runs == 1 and r.mapping.meta_get(MOVE_KEY) == "due"
    r.service.cycle()
    assert r.move.runs == 1                         # not before the pause
    r.clock.advance(BUSY_PAUSE)
    r.service.cycle()
    assert r.move.runs == 2 and r.mapping.meta_get(MOVE_KEY) == "done:fp"
    r.mapping.close()


def test_advice_dialog_when_still_enabled(tmp_path):
    seen = []
    r = make(tmp_path, enabled=True).started()
    r.service._text = lambda sid: seen.append(sid) or "%d:{count}" % sid
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()
    assert r.oks == [("%d:{count}" % strings.MOVE_ENTRY, "%d:5" % strings.MOVE_ADVICE)]
    assert r.notified == []
    r.mapping.close()


def test_notice_when_disabled(tmp_path):
    r = make(tmp_path, enabled=False).started()
    r.service._text = lambda sid: "%d:{count}" % sid
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()
    assert r.notified == ["%d:5" % strings.MOVE_DONE]     # titles: removed, not shared
    assert r.oks == []
    r.mapping.close()


def test_music_kept_for_want_of_a_music_library_does_not_say_try_again(tmp_path):
    r = make(tmp_path).started()
    r.service._text = lambda sid: "%d:{count}" % sid
    r.move.results = [Moved(4, 1, 3, True, False, no_music=3)]
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()
    assert r.notified == ["%d:4 %d:3" % (strings.MOVE_DONE, strings.MOVE_KEPT_MUSIC)]
    r.mapping.close()


def test_both_kinds_of_kept_rows_are_told(tmp_path):
    r = make(tmp_path).started()
    r.service._text = lambda sid: "%d:{count}" % sid
    r.move.results = [Moved(4, 1, 5, True, False, no_music=3)]
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()
    assert r.notified == ["%d:4 %d:2 %d:3" % (strings.MOVE_DONE, strings.MOVE_KEPT,
                                              strings.MOVE_KEPT_MUSIC)]
    r.mapping.close()


def test_kept_rows_still_report_the_count(tmp_path):
    r = make(tmp_path).started()
    r.service._text = lambda sid: "%d:{count}" % sid
    r.move.results = [Moved(4, 1, 2, True, False)]
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()
    assert r.notified == ["%d:4 %d:2" % (strings.MOVE_DONE, strings.MOVE_KEPT)]
    assert r.mapping.meta_get(MOVE_KEY) == "kept:fp"
    r.service.cycle()
    assert r.move.runs == 1                         # kept: no automatic retry
    r.mapping.close()


def test_unreadable_notice(tmp_path):
    r = make(tmp_path).started()
    r.move.results = [Moved(0, 0, 0, False, True)]
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()
    assert r.notified == [str(strings.MOVE_UNREADABLE)]
    r.service.cycle()
    assert r.move.runs == 1                         # not again every cycle
    assert r.mapping.meta_get(MOVE_KEY) is None     # cleared: not again at the next start
    r.service.stop()
    r.service.start()
    r.service.cycle()
    assert r.move.runs == 1 and r.notified == [str(strings.MOVE_UNREADABLE)]
    r.mapping.close()


def test_advice_becomes_a_notice_when_playback_started_meanwhile(tmp_path):
    r = make(tmp_path, enabled=True).started()
    r.service._text = lambda sid: "%d:{count}" % sid
    real = r.move.run

    def run():
        moved = real()
        r.state = playing()                         # playback started during the last chunk
        return moved
    r.move.run = run
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()
    assert r.oks == []                              # no blocking dialog over the video
    assert r.notified == ["%d:5" % strings.MOVE_ADVICE]
    r.mapping.close()


def test_a_failing_run_does_not_end_the_cycle(tmp_path):
    r = make(tmp_path).started()
    r.move.errors = [RuntimeError("boom")]
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()                               # logged, the cycle goes on
    assert r.mapping.meta_get(MOVE_KEY) == "due"    # the next start tries again
    r.service.cycle()
    assert r.move.runs == 1
    r.mapping.close()


def test_sync_off_refuses_move(tmp_path):
    r = make(tmp_path, sync_enabled=False)
    r.service.start()
    assert r.service.handle_ipc({"op": "move_jellyfin_kodi"}) == {"ok": False,
                                                                 "error": "sync off"}
    r.mapping.close()


def test_without_a_move_service_the_op_is_refused(tmp_path):
    r = Rig(tmp_path).started()
    assert r.service.handle_ipc({"op": "move_jellyfin_kodi"})["ok"] is False
    r.mapping.close()


def test_due_move_resumes_after_a_failed_start(tmp_path):
    r = make(tmp_path)
    r.mapping.meta_set(MOVE_KEY, "due")
    r.service._after_failed_start()
    r.service.cycle()
    assert r.move.runs == 1
    r.mapping.close()


def test_kept_rows_are_told_in_the_advice_dialog(tmp_path):
    r = make(tmp_path, enabled=True).started()
    r.service._text = lambda sid: "%d:{count}" % sid
    r.move.results = [Moved(4, 1, 2, True, False)]
    r.service.handle_ipc({"op": "move_jellyfin_kodi"})
    r.service.cycle()
    assert r.oks == [("%d:{count}" % strings.MOVE_ENTRY,
                      "%d:4 %d:2" % (strings.MOVE_ADVICE, strings.MOVE_KEPT))]
    r.mapping.close()


def test_a_run_resumed_at_start_ends_with_a_notice(tmp_path):
    # not requested by the user in this Kodi session: no blocking dialog at Kodi's start
    r = make(tmp_path, enabled=True)
    r.service._text = lambda sid: "%d:{count}" % sid
    r.mapping.meta_set(MOVE_KEY, "due")
    r.started()
    r.service.cycle()
    assert r.move.runs == 1
    assert r.oks == []
    assert r.notified == ["%d:5" % strings.MOVE_ADVICE]
    r.mapping.close()


def test_a_gone_source_clears_the_key_quietly(tmp_path):
    r = make(tmp_path)
    r.mapping.meta_set(MOVE_KEY, "due")
    r.started()
    r.move.results = [Moved(0, 0, 0, False, False, gone=True)]
    r.service.cycle()
    assert r.move.runs == 1
    assert r.notified == [] and r.oks == []
    assert r.mapping.meta_get(MOVE_KEY) is None
    r.service.cycle()
    assert r.move.runs == 1                         # not due again
    r.mapping.close()
