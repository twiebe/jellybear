from datetime import timezone

from jellybear.adapters.kodi.clock import KodiClock


class Monitor:
    def __init__(self, abort=False):
        self.abort = abort
        self.waits = []

    def abortRequested(self):
        return self.abort

    def waitForAbort(self, timeout=-1):
        self.waits.append(timeout)
        return self.abort


def test_wait_is_kodis_abortable_wait():
    monitor = Monitor()
    assert KodiClock(monitor).wait(0.5) is False
    monitor.abort = True
    assert KodiClock(monitor).wait(2) is True
    assert monitor.waits == [0.5, 2]


def test_zero_wait_only_asks():
    monitor = Monitor(abort=True)
    assert KodiClock(monitor).wait(0) is True
    assert monitor.waits == []          # waitForAbort without a timeout would block


def test_now_is_utc_aware_and_monotonic_moves():
    clock = KodiClock(Monitor())
    assert clock.now().tzinfo is timezone.utc
    assert clock.monotonic() <= clock.monotonic()
