"""playlist_types.json: ``{"<cid>/<playlist id>": "Audio"}``. Only the service writes it."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from typing import Dict, Optional

from ..log import get

_LOG = get(__name__)


class FilePlaylistTypes:
    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._known: Optional[Dict[str, str]] = None

    def _load(self) -> Dict[str, str]:
        if self._known is None:
            try:
                with open(self._path, encoding="utf-8") as fh:
                    data = json.load(fh)
                self._known = {str(k): str(v) for k, v in data.items()} \
                    if isinstance(data, dict) else {}
            except FileNotFoundError:
                self._known = {}
            except (OSError, ValueError) as error:     # a broken file is asked again
                _LOG.warning("playlist types not read: %s", type(error).__name__)
                self._known = {}
        return self._known

    def get(self, key: str) -> Optional[str]:
        with self._lock:
            return self._load().get(key)

    def put(self, found: Dict[str, str]) -> None:
        if not found:
            return
        with self._lock:
            known = self._load()
            known.update(found)
            folder = os.path.dirname(self._path) or "."
            tmp = ""
            try:
                os.makedirs(folder, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=folder, prefix=".playlist-types-", suffix=".tmp")
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(known, fh, sort_keys=True)
                os.replace(tmp, self._path)
            except OSError as error:        # kept in memory, asked again after a restart
                _LOG.warning("playlist types not written: %s", type(error).__name__)
                if tmp:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
