import pytest

from fakes import FakeClock
from jellybear.app.event_buffer import EventBuffer
from jellybear.domain.events import Change, ChangeKind
from jellybear.domain.model import ItemRef

A = ItemRef("c1", "a")
B = ItemRef("c1", "b")


class Rig:
    def __init__(self, answer=None):
        self.clock = FakeClock()
        self.flushed = []
        self.answer = answer
        self.buffer = EventBuffer(self.flush, self.clock)

    def flush(self, changes):
        self.flushed.append(dict(changes))
        answer, self.answer = self.answer, None
        if isinstance(answer, Exception):
            raise answer
        return answer

    def run(self, seconds, add=None):
        """Tick every 0.5 s for ``seconds``; ``add`` is called before each tick."""
        for _ in range(int(seconds / 0.5)):
            self.clock.advance(0.5)
            if add is not None:
                add()
            self.buffer.tick()


def test_flushes_after_2s_quiet():
    rig = Rig()
    rig.buffer.add(Change(A, ChangeKind.UPDATED))
    rig.run(1.5)
    assert rig.flushed == []
    rig.run(0.5)
    assert rig.flushed == [{A: Change(A, ChangeKind.UPDATED)}]
    rig.run(5)
    assert len(rig.flushed) == 1


def test_flushes_at_10s_under_constant_input():
    rig = Rig()
    rig.buffer.add(Change(A, ChangeKind.USERDATA))
    rig.run(9.5, add=lambda: rig.buffer.add(Change(B, ChangeKind.UPDATED)))
    assert rig.flushed == []
    rig.run(0.5, add=lambda: rig.buffer.add(Change(B, ChangeKind.UPDATED)))
    assert len(rig.flushed) == 1
    assert set(rig.flushed[0]) == {A, B}


def test_changes_are_coalesced_per_item():
    rig = Rig()
    rig.buffer.add(Change(A, ChangeKind.USERDATA))
    rig.buffer.add(Change(A, ChangeKind.UPDATED))
    rig.buffer.add(Change(A, ChangeKind.REMOVED))
    rig.run(2)
    assert rig.flushed == [{A: Change(A, ChangeKind.REMOVED)}]


def test_held_changes_are_retried_at_the_next_window():
    held = {A: Change(A, ChangeKind.UPDATED)}
    rig = Rig(answer=held)
    rig.buffer.add(Change(A, ChangeKind.UPDATED))
    rig.buffer.add(Change(B, ChangeKind.USERDATA))
    rig.run(2)
    assert len(rig.flushed) == 1
    rig.run(2)
    assert rig.flushed[1] == held


def test_a_newer_change_wins_over_a_held_one():
    rig = Rig(answer={A: Change(A, ChangeKind.UPDATED)})
    rig.buffer.add(Change(A, ChangeKind.UPDATED))
    rig.run(2)
    rig.buffer.add(Change(A, ChangeKind.REMOVED))
    rig.run(2)
    assert rig.flushed[1] == {A: Change(A, ChangeKind.REMOVED)}


def test_a_failed_flush_keeps_its_changes():
    rig = Rig(answer=RuntimeError("boom"))
    rig.buffer.add(Change(A, ChangeKind.UPDATED))
    rig.clock.advance(2)
    with pytest.raises(RuntimeError):
        rig.buffer.tick()
    rig.run(2)
    assert rig.flushed[1] == {A: Change(A, ChangeKind.UPDATED)}


def test_a_change_added_during_a_flush_is_kept():
    rig = Rig()

    def flush(changes):
        rig.flushed.append(dict(changes))
        rig.buffer.add(Change(B, ChangeKind.USERDATA))   # the websocket thread meanwhile
        return {A: Change(A, ChangeKind.UPDATED)}

    rig.buffer = EventBuffer(flush, rig.clock)
    rig.buffer.add(Change(A, ChangeKind.UPDATED))
    rig.run(2)
    rig.buffer._flush = rig.flush
    rig.run(2)
    assert rig.flushed[1] == {A: Change(A, ChangeKind.UPDATED), B: Change(B, ChangeKind.USERDATA)}


def test_nothing_to_flush_calls_nothing():
    rig = Rig()
    rig.run(20)
    assert rig.flushed == []
