import json
import os
import stat

import pytest

import xbmc

from jellybear.adapters.secrets.file_secrets import FileSecrets


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def test_file_mode_is_600_after_every_write(tmp_path):
    p = tmp_path / "secrets.json"
    s = FileSecrets(str(p))
    s.set_token("c1", "t")
    assert mode(p) == 0o600
    os.chmod(p, 0o644)
    s.set_password("c1", "pw")
    assert mode(p) == 0o600
    os.chmod(p, 0o644)
    s.forget("c1")
    assert mode(p) == 0o600


def test_creates_missing_folder_and_round_trips(tmp_path):
    p = tmp_path / "a" / "b" / "secrets.json"
    FileSecrets(str(p)).set_token("c1", "t")
    assert FileSecrets(str(p)).token("c1") == "t"
    assert json.loads(p.read_text()) == {"c1": {"token": "t"}}


def test_password_optional_and_removable(tmp_path):
    s = FileSecrets(str(tmp_path / "secrets.json"))
    s.set_token("c1", "t")
    assert s.password("c1") is None
    s.set_password("c1", "pw")
    assert s.password("c1") == "pw"
    s.set_password("c1", None)
    assert s.password("c1") is None
    assert "password" not in json.loads((tmp_path / "secrets.json").read_text())["c1"]
    assert s.token("c1") == "t"


def test_set_password_alone_keeps_no_token(tmp_path):
    s = FileSecrets(str(tmp_path / "secrets.json"))
    s.set_password("c1", "pw")
    assert s.token("c1") is None


def test_forget_drops_connection(tmp_path):
    s = FileSecrets(str(tmp_path / "secrets.json"))
    s.set_token("c1", "t1")
    s.set_token("c2", "t2")
    s.forget("c1")
    s.forget("nope")
    assert s.token("c1") is None
    assert s.token("c2") == "t2"


def test_all_values_lists_nonempty_tokens_and_passwords(tmp_path):
    s = FileSecrets(str(tmp_path / "secrets.json"))
    s.set_token("c1", "t1")
    s.set_password("c1", "pw")
    s.set_token("c2", "")
    s.set_password("c2", "")
    assert sorted(s.all_values()) == ["pw", "t1"]


def test_ids_lists_every_stored_connection(tmp_path):
    s = FileSecrets(str(tmp_path / "secrets.json"))
    assert s.ids() == []
    s.set_token("c1", "t")
    s.set_password("c2", "pw")
    assert sorted(s.ids()) == ["c1", "c2"]
    s.forget("c1")
    assert s.ids() == ["c2"]


def test_write_is_atomic(tmp_path, monkeypatch):
    p = tmp_path / "secrets.json"
    s = FileSecrets(str(p))
    s.set_token("c1", "old")

    def boom(*a):
        raise OSError("crash")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        s.set_token("c1", "new")
    monkeypatch.undo()
    assert json.loads(p.read_text()) == {"c1": {"token": "old"}}
    assert [f.name for f in tmp_path.iterdir()] == ["secrets.json"]


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", '{"c1": "x"}'])
def test_missing_or_corrupt_reads_empty(tmp_path, content):
    p = tmp_path / "secrets.json"
    assert FileSecrets(str(p)).token("c1") is None
    p.write_text(content)
    s = FileSecrets(str(p))
    assert s.token("c1") is None
    assert s.all_values() == []
    s.set_token("c1", "t")
    assert s.token("c1") == "t"


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", ""])
def test_corrupt_secrets_file_is_kept_aside_before_writing(tmp_path, content):
    p = tmp_path / "secrets.json"
    p.write_text(content)
    bad = tmp_path / "secrets.json.bad"
    bad.write_text("older")
    s = FileSecrets(str(p))
    assert s.ids() == []
    assert p.read_text() == content          # a read changes nothing
    s.set_token("c1", "t")
    assert bad.read_text() == content        # replaced the older .bad
    assert json.loads(p.read_text()) == {"c1": {"token": "t"}}
    assert mode(p) == 0o600
    s.set_token("c2", "t2")                  # a good file is not set aside again
    assert bad.read_text() == content


def test_forgetting_an_unknown_password_writes_nothing(tmp_path):
    p = tmp_path / "secrets.json"
    s = FileSecrets(str(p))
    s.set_password("nobody", None)
    assert not p.exists()
    s.set_token("c1", "t")
    before = p.stat().st_mtime_ns
    s.set_password("nobody", None)
    assert p.stat().st_mtime_ns == before
    assert json.loads(p.read_text()) == {"c1": {"token": "t"}}
    p.write_text("{bad")
    s.set_password("nobody", None)
    assert p.read_text() == "{bad" and not (tmp_path / "secrets.json.bad").exists()


def test_a_corrupt_file_that_cannot_be_set_aside_is_not_overwritten(tmp_path, monkeypatch):
    p = tmp_path / "secrets.json"
    p.write_bytes(b"{not json")
    real = os.replace

    def replace(src, dst):
        if str(dst).endswith(".bad"):
            raise OSError("read-only")
        real(src, dst)
    monkeypatch.setattr(os, "replace", replace)
    s = FileSecrets(str(p))
    with pytest.raises(OSError):
        s.set_token("c1", "t")
    assert p.read_bytes() == b"{not json"
    assert [f.name for f in tmp_path.iterdir()] == ["secrets.json"]     # no temp left


def test_an_unreadable_file_is_neither_set_aside_nor_overwritten(tmp_path, monkeypatch):
    import builtins
    p = tmp_path / "secrets.json"
    p.write_text('{"c1": {"token": "t"}}')
    real = builtins.open

    def deny(path, *a, **kw):
        if str(path) == str(p):
            raise PermissionError(13, "denied")
        return real(path, *a, **kw)
    monkeypatch.setattr(builtins, "open", deny)
    s = FileSecrets(str(p))
    assert s.ids() == [] and s.token("c1") is None      # empty for this call
    with pytest.raises(OSError):
        s.set_token("c2", "t2")
    monkeypatch.undo()
    assert json.loads(p.read_text()) == {"c1": {"token": "t"}}
    assert not (tmp_path / "secrets.json.bad").exists()


def test_a_corrupt_read_is_logged_once_per_file_state(tmp_path):
    p = tmp_path / "secrets.json"
    p.write_text("{bad")
    s = FileSecrets(str(p))
    for _ in range(4):
        s.token("c1")
    assert len([m for m, _ in xbmc.LOGGED if "corrupt" in m]) == 1
    p.write_text("{still bad")
    s.token("c1")
    assert len([m for m, _ in xbmc.LOGGED if "corrupt" in m]) == 2


# v0.2.1 M5: a lock across processes, leftovers removed

def test_a_write_takes_and_releases_the_lock_file(tmp_path, monkeypatch):
    p = tmp_path / "secrets.json"
    s = FileSecrets(str(p))
    seen = []
    real_replace = os.replace

    def replace(src, dst):
        seen.append(os.path.exists(str(p) + ".lock"))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    s.set_token("c1", "t")
    assert seen == [True]
    assert not os.path.exists(str(p) + ".lock")


def test_a_held_lock_is_waited_for_then_the_write_fails(tmp_path):
    p = tmp_path / "secrets.json"
    s = FileSecrets(str(p))
    s.set_token("c1", "t")
    lock = tmp_path / "secrets.json.lock"
    lock.write_text("")
    slept = []
    s = FileSecrets(str(p), sleep=slept.append)
    with pytest.raises(OSError):
        s.set_token("c1", "new")
    assert sum(slept) == pytest.approx(5.0)
    assert s.token("c1") == "t"
    assert lock.exists()        # another process's lock is left alone


def test_a_lock_released_while_waiting_lets_the_write_through(tmp_path):
    p = tmp_path / "secrets.json"
    lock = tmp_path / "secrets.json.lock"
    lock.write_text("")
    s = FileSecrets(str(p), sleep=lambda seconds: lock.unlink())
    s.set_token("c1", "t")
    assert s.token("c1") == "t"
    assert not lock.exists()


def test_a_stale_lock_is_removed_and_taken(tmp_path):
    p = tmp_path / "secrets.json"
    lock = tmp_path / "secrets.json.lock"
    lock.write_text("")
    old = os.stat(lock).st_mtime - 11
    os.utime(lock, (old, old))
    slept = []
    s = FileSecrets(str(p), sleep=slept.append)
    s.forget("c1")
    s.set_token("c1", "t")
    assert slept == []
    assert s.token("c1") == "t"
    assert not lock.exists()


def test_a_lock_taken_over_by_another_process_is_not_removed_on_release(tmp_path,
                                                                        monkeypatch):
    """Our lock went stale and another process took a new one: release leaves that."""
    p = tmp_path / "secrets.json"
    lock = str(p) + ".lock"
    s = FileSecrets(str(p))
    real_replace = os.replace

    def replace(src, dst):
        os.unlink(lock)
        with open(lock, "w"):
            pass
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    s.set_token("c1", "t")
    assert os.path.exists(lock)


def test_drop_password_deletes_only_the_password_still_saved(tmp_path):
    s = FileSecrets(str(tmp_path / "secrets.json"))
    s.set_token("c1", "t")
    s.set_password("c1", "newer")
    assert s.drop_password("c1", "old") is False
    assert s.password("c1") == "newer"
    assert s.drop_password("c1", "newer") is True
    assert s.password("c1") is None and s.token("c1") == "t"


def test_drop_password_takes_the_lock(tmp_path):
    p = tmp_path / "secrets.json"
    s = FileSecrets(str(p))
    s.set_password("c1", "pw")
    (tmp_path / "secrets.json.lock").write_text("")
    s = FileSecrets(str(p), sleep=lambda seconds: None)
    with pytest.raises(OSError):
        s.drop_password("c1", "pw")
    assert s.password("c1") == "pw"


def leftover(tmp_path, name, data):
    f = tmp_path / name
    f.write_text(data if isinstance(data, str) else json.dumps(data))
    return f


def test_forget_removes_leftovers_that_hold_no_remaining_connection(tmp_path):
    p = tmp_path / "secrets.json"
    s = FileSecrets(str(p))
    s.set_token("c1", "t1")
    s.set_token("c2", "t2")
    gone = leftover(tmp_path, ".secrets-a.tmp", {"c2": {"token": "t2"}})
    kept = leftover(tmp_path, ".secrets-b.tmp", {"c1": {"token": "t1"}, "c2": {}})
    cut = leftover(tmp_path, ".secrets-c.tmp", '{"c1": {"tok')     # killed mid-write
    bad = leftover(tmp_path, "secrets.json.bad", {"c1": {"token": "old"}})
    other = leftover(tmp_path, "unrelated.tmp", "{}")
    s.forget("c2")
    assert not gone.exists() and not cut.exists() and not bad.exists()
    assert kept.exists() and other.exists()
    assert s.ids() == ["c1"]


def test_forget_of_an_unknown_id_still_removes_leftovers(tmp_path):
    p = tmp_path / "secrets.json"
    s = FileSecrets(str(p))
    s.set_token("c1", "t1")
    gone = leftover(tmp_path, ".secrets-a.tmp", {"c2": {"token": "t2"}})
    s.forget("c2")
    assert not gone.exists()


def test_a_bad_copy_stays_while_the_current_file_is_unreadable(tmp_path):
    p = tmp_path / "secrets.json"
    p.write_text("{corrupt")
    bad = leftover(tmp_path, "secrets.json.bad", {"c1": {"token": "old"}})
    FileSecrets(str(p)).drop_leftovers(set())
    assert bad.exists()


def test_drop_leftovers_keeps_those_of_configured_connections(tmp_path):
    p = tmp_path / "secrets.json"
    s = FileSecrets(str(p))
    s.set_token("c1", "t1")
    kept = leftover(tmp_path, ".secrets-a.tmp", {"c1": {"token": "t1"}})
    gone = leftover(tmp_path, ".secrets-b.tmp", {"c9": {"token": "t9"}})
    bad = leftover(tmp_path, "secrets.json.bad", "{bad")
    s.drop_leftovers({"c1"})
    assert kept.exists() and not gone.exists() and not bad.exists()
    s.drop_leftovers(set())
    assert not kept.exists()


def test_drop_leftovers_without_a_secrets_file_removes_a_bad_copy(tmp_path):
    bad = leftover(tmp_path, "secrets.json.bad", {"c1": {"token": "old"}})
    FileSecrets(str(tmp_path / "secrets.json")).drop_leftovers(set())
    assert not bad.exists()


def test_drop_leftovers_without_a_folder_does_nothing(tmp_path):
    FileSecrets(str(tmp_path / "none" / "secrets.json")).drop_leftovers(set())
    assert not (tmp_path / "none").exists()


@pytest.mark.parametrize("content", ["{corrupt", "[]"])
def test_forget_on_an_unusable_file_removes_no_leftovers(tmp_path, content):
    """A copy may hold a configured connection the unreadable file no longer shows."""
    p = tmp_path / "secrets.json"
    p.write_text(content)
    kept = leftover(tmp_path, ".secrets-a.tmp", {"c1": {"token": "t1"}})
    bad = leftover(tmp_path, "secrets.json.bad", {"c1": {"token": "old"}})
    s = FileSecrets(str(p))
    s.forget("c2")
    s.drop_leftovers({"c9"})
    assert kept.exists() and bad.exists()


def test_a_lock_from_the_future_counts_as_stale(tmp_path):
    """The clock stepped back after a crash while holding: the lock must not stay for good."""
    p = tmp_path / "secrets.json"
    lock = tmp_path / "secrets.json.lock"
    lock.write_text("")
    future = os.stat(lock).st_mtime + 3600
    os.utime(lock, (future, future))
    slept = []
    s = FileSecrets(str(p), sleep=slept.append)
    s.set_token("c1", "t")
    assert slept == [] and s.token("c1") == "t"
