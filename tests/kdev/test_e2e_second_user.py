"""Two users of one server, the second one (Browse only) disabled by the admin: the first
one's titles must go on playing. Seed and user as in test_e2e_auth.py."""
import re

import pytest

from kdev_helpers import (connections, log_offset, log_since, ours, play, restart_kodi, secrets,
                          stop, wait_for)
from test_e2e_auth import PROBE, _disabled, _labels, probe  # noqa: F401

pytestmark = pytest.mark.kdev


def _play_first_users_titles(worker):
    for title in ("Kdev Alpha", "Kdev Beta"):
        play(worker, {"movieid": ours(worker, "movie")[title]["movieid"]})
        stop(worker)


def _token(worker, cid):
    return secrets(worker)[cid].get("token")


def test_the_first_users_titles_play_while_the_second_is_disabled(worker, kdev, probe, stopped):
    user_id, shows = probe
    second = connections(worker)[PROBE][0]
    first = connections(worker)["tester"][0]
    wait_for(lambda: "Kdev Alpha" in ours(worker, "movie"), 60, "movies synced")
    for title, row in ours(worker, "movie").items():
        assert first in row["file"] and second not in row["file"], (title, row["file"])
    _play_first_users_titles(worker)
    token = _token(worker, first)

    offset = log_offset(worker)
    _disabled(worker, user_id, True)
    wait_for(lambda: "Kdev Show" not in _labels(worker, shows), 30, "Shows gone while disabled")
    wait_for(lambda: re.search(r"re-login of %s refused" % second, log_since(worker, offset)),
             30, "a sign-in refused while disabled")
    _play_first_users_titles(worker)
    _labels(worker, "plugin://plugin.video.jellybear/")       # the root asks both users
    _play_first_users_titles(worker)
    restart_kodi(worker, kdev)                                # Kodi started with it disabled
    _play_first_users_titles(worker)
    assert _token(worker, first) == token
    assert "re-login of %s" % first not in log_since(worker, 0)
