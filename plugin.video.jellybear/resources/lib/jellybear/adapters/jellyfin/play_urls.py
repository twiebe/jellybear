"""The URLs Kodi opens to play an item, from the server's PlaybackInfo answer.

Kodi writes every URL it plays into kodi.log. Jellyfin serves a static stream and a subtitle
file without a token, so theirs carry none. A transcode is refused without one: its URL keeps
the server's ApiKey (a header option after ``|`` would be logged just the same).
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from jellybear import log
from jellybear.domain.errors import ItemError
from jellybear.domain.model import DIRECT, TRANSCODE, PlaySource

from .kodi_url import for_kodi

_LOG = log.get("play")


def _is_audio(source: dict) -> bool:
    """A song: the source has an audio stream and no video stream. A source whose streams
    are unknown or only subtitles stays a video, as before."""
    types = {s.get("Type") for s in source.get("MediaStreams") or []}
    return "Audio" in types and "Video" not in types


def play_source(info: dict, item_id: str, base_url: str,
                verify_tls: bool) -> PlaySource:
    base = base_url.rstrip("/")
    sources = info.get("MediaSources") or []
    if not sources:
        raise ItemError("no media source for %s" % item_id)
    source = sources[0]
    ms = source.get("Id", "")
    session = info.get("PlaySessionId", "")
    if source.get("TranscodingUrl") and not source.get("SupportsDirectStream"):
        method, url = TRANSCODE, base + source["TranscodingUrl"]
    else:
        method = DIRECT
        url = ("%s/%s/%s/stream?static=true&mediaSourceId=%s&playSessionId=%s"
               % (base, "Audio" if _is_audio(source) else "Videos", item_id, ms, session))
    if method == TRANSCODE:
        reasons = parse_qs(urlsplit(source["TranscodingUrl"]).query).get("TranscodeReasons", [""])
        _LOG.info("%s plays as %s (%s)", item_id, method, reasons[0] or "no reason given")
    else:
        _LOG.info("%s plays as %s", item_id, method)
    subs = []
    for s in source.get("MediaStreams") or []:
        if s.get("Type") != "Subtitle":
            continue
        if s.get("Index") is None:
            continue
        if not (s.get("IsExternal") or s.get("DeliveryMethod") == "External"):
            continue
        subs.append("%s/Videos/%s/%s/Subtitles/%s/0/Stream.%s"
                    % (base, item_id, ms, s.get("Index"), s.get("Codec", "srt")))
    return PlaySource(for_kodi(url, verify_tls), tuple(for_kodi(sub, verify_tls) for sub in subs),
                      session, method, ms)
