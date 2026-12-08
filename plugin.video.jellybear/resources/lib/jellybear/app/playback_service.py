"""Turn a Jellyfin item into something Kodi can play."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Callable, List, Optional

from jellybear.domain.errors import ItemError
from jellybear.ports.media_server import MediaServer

ID_PATTERN = re.compile(r"\A[0-9a-zA-Z-]+\Z")


@dataclass(frozen=True)
class Resolved:
    url: str
    subtitles: List[str]
    play_session_id: str
    method: str
    media_source_id: str

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, text: str) -> "Resolved":
        d = json.loads(text)
        return cls(str(d["url"]), [str(s) for s in d["subtitles"]], str(d["play_session_id"]),
                   str(d["method"]), str(d["media_source_id"]))


class PlaybackService:
    def __init__(self, server_of: Callable[[str], MediaServer], clock,
                 max_bitrate: Callable[[], Optional[int]] = lambda: None):
        """``max_bitrate``: the setting at the moment of each play, bit/s, None for no limit."""
        self._server_of = server_of
        self._clock = clock
        self._max_bitrate = max_bitrate

    def resolve(self, connection_id: str, item_id: str) -> Resolved:
        if not (ID_PATTERN.match(connection_id or "") and ID_PATTERN.match(item_id or "")):
            raise ItemError("invalid id")
        source = self._server_of(connection_id).play_source(item_id, self._max_bitrate())
        return Resolved(source.url, list(source.subtitles), source.play_session_id,
                        source.method, source.media_source_id)
