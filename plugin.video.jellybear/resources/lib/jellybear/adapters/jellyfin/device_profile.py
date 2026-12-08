"""Device profile sent with PlaybackInfo."""
from __future__ import annotations

from typing import Optional

# Jellyfin takes 8 Mbit/s for a profile without MaxStaticBitrate and MaxStreamingBitrate:
# every Blu-ray rip went to a transcode. 1 Gbit/s leaves the choice to the files.
UNLIMITED = 1_000_000_000


def build(max_bitrate: Optional[int]) -> dict:
    profile = {
        "DirectPlayProfiles": [{"Type": "Video"}, {"Type": "Audio"}],
        "TranscodingProfiles": [{
            "Type": "Video", "Container": "ts", "VideoCodec": "h264,hevc",
            "AudioCodec": "aac,ac3,eac3,dts,mp3", "Protocol": "hls", "Context": "Streaming"}],
        "SubtitleProfiles": (
            [{"Format": f, "Method": "External"} for f in ("srt", "ass", "ssa", "vtt")]
            + [{"Format": f, "Method": "Embed"} for f in ("srt", "ass", "ssa", "pgssub", "dvdsub")]),
    }
    profile["MaxStaticBitrate"] = profile["MaxStreamingBitrate"] = max_bitrate or UNLIMITED
    return profile
