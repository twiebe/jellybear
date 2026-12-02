"""secrets.json: ``{"<cid>": {"token": "...", "password": "..."}}``, mode 600."""
from __future__ import annotations

import glob
import json
import os
import tempfile
import time
from contextlib import contextmanager
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from ...log import get

log = get(__name__)


_OK, _BAD, _LOCKED = "ok", "bad", "locked"
# secrets.json.lock: the plugin, the context menu and the service each read, change and
# write the whole file. A lock older than LOCK_STALE is left by a killed process.
LOCK_WAIT = 5.0
LOCK_STALE = 10.0
LOCK_POLL = 0.05
_TMP_PREFIX, _TMP_SUFFIX = ".secrets-", ".tmp"


class FileSecrets:
    def __init__(self, path: str, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self._path = path
        self._lock = path + ".lock"
        self._sleep = sleep
        self._warned: object = None

    def _warn(self, text: str, *args: object) -> None:
        """Once per file state (mtime and size), not on every read."""
        try:
            st = os.stat(self._path)
            state: object = (st.st_mtime_ns, st.st_size)
        except OSError:
            state = None
        if state != self._warned:
            self._warned = state
            log.warning(text, *args)

    def _read(self) -> Tuple[Dict[str, Dict[str, str]], str]:
        """The stored entries and the file's state: ok, bad (corrupt or badly shaped, to be
        set aside before a write) or locked (could not be opened: never touch it)."""
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}, _OK
        except ValueError as e:     # includes UnicodeDecodeError
            self._warn("secrets file is corrupt, treating as empty: %s", e)
            return {}, _BAD
        except OSError as e:
            self._warn("secrets file unreadable, treating as empty for now: %s", e)
            return {}, _LOCKED
        if not isinstance(data, dict):
            self._warn("secrets file has the wrong shape, treating as empty")
            return {}, _BAD
        return {k: v for k, v in data.items() if isinstance(v, dict)}, _OK

    def _load(self) -> Dict[str, Dict[str, str]]:
        return self._read()[0]

    def _save(self, data: Dict[str, Dict[str, str]], state: str = _OK) -> None:
        if state == _LOCKED:
            raise OSError("secrets file could not be read; not overwriting it")
        folder = os.path.dirname(self._path) or "."
        os.makedirs(folder, exist_ok=True)
        if state == _BAD:
            # the tokens stay recoverable by hand; an older .bad is replaced. If that
            # fails the write fails too: the original must survive.
            os.replace(self._path, self._path + ".bad")
            log.warning("corrupt secrets file kept as secrets.json.bad")
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=_TMP_PREFIX, suffix=_TMP_SUFFIX)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self._path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Held for a read-modify-write. Waits up to LOCK_WAIT for another process, then
        raises OSError: the write fails as it would without a lock."""
        os.makedirs(os.path.dirname(self._path) or ".", exist_ok=True)
        polls = 0
        while True:
            try:
                fd = os.open(self._lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                break
            except FileExistsError:
                pass
            try:
                age = time.time() - os.stat(self._lock).st_mtime
            except FileNotFoundError:   # released meanwhile
                continue
            if abs(age) > LOCK_STALE:     # also from the future: the clock stepped back
                log.warning("stale secrets.json.lock removed (%d s old)", age)
                try:
                    os.unlink(self._lock)
                except FileNotFoundError:
                    pass
                continue
            if polls >= round(LOCK_WAIT / LOCK_POLL):
                raise OSError("secrets.json is locked by another process")
            self._sleep(LOCK_POLL)
            polls += 1
        try:
            ours = os.fstat(fd).st_ino
        finally:
            os.close(fd)
        try:
            yield
        finally:
            try:    # a lock taken over as stale is the other process's now
                if os.stat(self._lock).st_ino == ours:
                    os.unlink(self._lock)
            except OSError:
                pass

    def token(self, cid: str) -> Optional[str]:
        return self._load().get(cid, {}).get("token")

    def set_token(self, cid: str, token: str) -> None:
        with self._locked():
            data, state = self._read()
            data.setdefault(cid, {})["token"] = token
            self._save(data, state)

    def password(self, cid: str) -> Optional[str]:
        return self._load().get(cid, {}).get("password")

    def set_password(self, cid: str, pw: Optional[str]) -> None:
        with self._locked():
            data, state = self._read()
            if pw is None:
                if cid not in data:
                    return
                data[cid].pop("password", None)
            else:
                data.setdefault(cid, {})["password"] = pw
            self._save(data, state)

    def drop_password(self, cid: str, pw: str) -> bool:
        """Deletes the saved password only while it is still ``pw`` (a setup in another
        process may have saved a newer one). True: deleted."""
        with self._locked():
            data, state = self._read()
            if data.get(cid, {}).get("password") != pw:
                return False
            del data[cid]["password"]
            self._save(data, state)
            return True

    def forget(self, cid: str) -> None:
        """Also removes leftovers that hold none of the connections still in the file."""
        with self._locked():
            data, state = self._read()
            if data.pop(cid, None) is not None:
                self._save(data, state)
                state = _OK
            self._drop_leftovers(set(data), state)

    def drop_leftovers(self, configured: Iterable[str]) -> None:
        """Service start: removes a ``.secrets-*.tmp`` a killed write left that holds no
        configured connection id, and ``secrets.json.bad`` once the current file is
        readable. Both keep tokens and passwords of removed connections."""
        if not os.path.isdir(os.path.dirname(self._path) or "."):
            return
        with self._locked():
            self._drop_leftovers(set(configured), self._read()[1])

    def _drop_leftovers(self, configured: Set[str], state: str) -> None:
        if state != _OK:    # a copy may hold a connection the unusable file no longer shows
            return
        folder = os.path.dirname(self._path) or "."
        for tmp in glob.glob(os.path.join(glob.escape(folder),
                                          _TMP_PREFIX + "*" + _TMP_SUFFIX)):
            if not configured & _ids_in(tmp):
                _unlink(tmp, "left-over secrets copy")
        if os.path.exists(self._path + ".bad"):
            _unlink(self._path + ".bad", "secrets.json.bad")

    def ids(self) -> List[str]:
        return sorted(self._load())

    def all_values(self) -> List[str]:
        return [v for entry in self._load().values()
                for k in ("token", "password")
                for v in [entry.get(k)] if isinstance(v, str) and v]


def _ids_in(path: str) -> Set[str]:
    """The connection ids a left-over copy holds; none if it was cut short."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return set()
    return set(data) if isinstance(data, dict) else set()


def _unlink(path: str, what: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        return
    except OSError as e:
        log.warning("%s not removed: %s", what, e)
        return
    log.info("%s removed", what)
