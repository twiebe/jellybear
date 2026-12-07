"""Sign-in end to end in a kodi-dev worker: an account the admin disables and enables again.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add tester:Movies`` (Shows stays free for the test's own user). The test signs in a
user of its own: disabling tester would end the tokens of JellyCon and Jellyfin for Kodi in
the worker's profile too.
"""
import re

import pytest

from browse_helpers import browse_url
from kdev_helpers import connections, log_offset, log_since, restart_kodi, seed_tool, wait_for

pytestmark = pytest.mark.kdev

PROBE, PASSWORD = "authprobe", "authprobe-pw"


def _drop_probe(worker) -> None:
    for user in worker.jf("GET", "/Users") or []:
        if user["Name"] == PROBE:
            worker.jf("DELETE", "/Users/%s" % user["Id"])


@pytest.fixture
def probe(worker, kdev):
    """(user id, Shows folder URL) of a fresh user Jellybear is signed in as, Shows on browse."""
    _drop_probe(worker)
    user = worker.jf("POST", "/Users/New", {"Name": PROBE, "Password": PASSWORD})
    restart_kodi(worker, kdev, lambda: seed_tool().seed(
        worker.name, [(PROBE, ("Shows=browse",))], replace=False,
        users={PROBE: {"id": user["Id"], "password": PASSWORD}}))
    yield user["Id"], browse_url(connections(worker)[PROBE][0], worker.seed["libraries"]["Shows"])
    _drop_probe(worker)


def _labels(worker, url: str) -> list:
    """The folder's labels. Not browse_helpers.directory: a refused token logs warnings."""
    answer = worker.rpc("Files.GetDirectory", {"directory": url, "media": "files"})
    return [f["label"] for f in answer.get("files") or []]


def _disabled(worker, user_id: str, disabled: bool) -> None:
    policy = worker.jf("GET", "/Users/%s" % user_id)["Policy"]
    worker.jf("POST", "/Users/%s/Policy" % user_id, dict(policy, IsDisabled=disabled))


def test_a_disabled_account_browses_again_as_soon_as_it_is_enabled(worker, probe):
    """Jellyfin ends the token of a disabled account and answers the sign-in with 403. Once
    the admin enables it again, the next browse signs in with the saved password: no wait
    of minutes."""
    user_id, shows = probe
    wait_for(lambda: "Kdev Show" in _labels(worker, shows), 30, "Shows on browse")
    offset = log_offset(worker)
    _disabled(worker, user_id, True)
    wait_for(lambda: "Kdev Show" not in _labels(worker, shows), 30, "Shows gone while disabled")
    wait_for(lambda: re.search(r"re-login of \w+ (refused|failed)", log_since(worker, offset)),
             30, "a sign-in refused while disabled")
    _disabled(worker, user_id, False)
    # 401 first, then a sign-in at most every 10 s while the user browses
    wait_for(lambda: "Kdev Show" in _labels(worker, shows), 25, "Shows back once enabled",
             interval=2)
