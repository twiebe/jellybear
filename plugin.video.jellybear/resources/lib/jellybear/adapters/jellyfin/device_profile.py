"""Device profile sent with PlaybackInfo."""
from __future__ import annotations

from typing import Optional


def build(max_bitrate: Optional[int]) -> dict:
    profile = {
        "DirectPlayProfiles": [{"Type": "Video"}, {"Type": "Audio"}],
        "TranscodingProfiles": [{
            "Type": "Video", "Container": "ts", "VideoCodec": "h264,hevc",
            "AudioCodec": "aac,ac3,eac3", "Protocol": "hls", "Context": "Streaming"}],
        "SubtitleProfiles": (
            [{"Format": f, "Method": "External"} for f in ("srt", "ass", "ssa", "vtt")]
            + [{"Format": f, "Method": "Embed"} for f in ("srt", "ass", "ssa", "pgssub", "dvdsub")]),
    }
    if max_bitrate:
        profile["MaxStreamingBitrate"] = max_bitrate
    return profile
