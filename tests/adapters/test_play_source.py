"""The URLs Kodi opens to play an item, built from the server's PlaybackInfo answer."""
import pytest

from jellybear.adapters.jellyfin import device_profile
from jellybear.adapters.jellyfin.api import JellyfinApi
from jellybear.domain.errors import ItemError

ITEM = "0a1b2c3d4e5f"


class FakeClient:
    def __init__(self, info, base_url="http://srv:8096", verify_tls=True):
        self.info, self.calls = info, []
        self.base_url, self.token, self.verify_tls = base_url, "TOK", verify_tls

    def post(self, path, json=None, params=None, timeout=None):
        self.calls.append((path, json, params))
        return self.info


def play(info, **kw):
    client = FakeClient(info, **kw)
    return JellyfinApi(client, "U1").play_source(ITEM), client


def test_direct_stream_url_has_apikey_and_session():
    source, client = play({"PlaySessionId": "ps1", "MediaSources": [
        {"Id": "ms1", "SupportsDirectStream": True, "MediaStreams": []}]})
    assert source.url == ("http://srv:8096/Videos/%s/stream?static=true&mediaSourceId=ms1"
                          "&playSessionId=ps1&ApiKey=TOK" % ITEM)
    assert (source.method, source.play_session_id, source.media_source_id) == (
        "DirectStream", "ps1", "ms1")
    path, body, params = client.calls[0]
    assert path == "/Items/%s/PlaybackInfo" % ITEM
    assert body["DeviceProfile"] == device_profile.build(None)
    assert params == {"userId": "U1"}


def test_transcode_url_taken_as_given():
    source, _ = play({"PlaySessionId": "ps2", "MediaSources": [
        {"Id": "ms1", "SupportsDirectStream": False,
         "TranscodingUrl": "/videos/x/master.m3u8?ApiKey=TOK&a=b"}]})
    assert source.url == "http://srv:8096/videos/x/master.m3u8?ApiKey=TOK&a=b"
    assert source.method == "Transcode"


def test_transcoding_url_ignored_when_direct_stream_supported():
    source, _ = play({"PlaySessionId": "p", "MediaSources": [
        {"Id": "m", "SupportsDirectStream": True, "TranscodingUrl": "/t"}]})
    assert source.method == "DirectStream"


def test_external_subtitles_listed():
    source, _ = play({"PlaySessionId": "p", "MediaSources": [{
        "Id": "m", "SupportsDirectStream": True, "MediaStreams": [
            {"Type": "Video", "Index": 0, "Codec": "h264"},
            {"Type": "Subtitle", "Index": 3, "Codec": "srt", "IsExternal": True},
            {"Type": "Subtitle", "Index": 4, "Codec": "ass", "DeliveryMethod": "External"},
            {"Type": "Subtitle", "Index": 5, "Codec": "pgssub", "IsExternal": False}]}]})
    assert source.subtitles == (
        "http://srv:8096/Videos/%s/m/Subtitles/3/0/Stream.srt?ApiKey=TOK" % ITEM,
        "http://srv:8096/Videos/%s/m/Subtitles/4/0/Stream.ass?ApiKey=TOK" % ITEM)


def test_subtitle_without_index_skipped():
    source, _ = play({"PlaySessionId": "p", "MediaSources": [{
        "Id": "m", "SupportsDirectStream": True,
        "MediaStreams": [{"Type": "Subtitle", "Codec": "srt", "IsExternal": True}]}]})
    assert source.subtitles == ()


def test_no_media_source_is_item_error():
    with pytest.raises(ItemError):
        play({"PlaySessionId": "p", "MediaSources": []})


UNCHECKED = dict(base_url="https://srv:8920", verify_tls=False)


def test_without_certificate_check_kodi_opens_every_url_without_it():
    # Kodi checks the certificate of what it opens unless the URL says otherwise
    streams = [{"Type": "Subtitle", "Index": 3, "Codec": "srt", "IsExternal": True}]
    source, _ = play({"PlaySessionId": "p", "MediaSources": [
        {"Id": "m", "SupportsDirectStream": True, "MediaStreams": streams}]}, **UNCHECKED)
    assert source.url == ("https://srv:8920/Videos/%s/stream?static=true&mediaSourceId=m"
                          "&playSessionId=p&ApiKey=TOK|verifypeer=false" % ITEM)
    assert source.subtitles == ("https://srv:8920/Videos/%s/m/Subtitles/3/0/Stream.srt"
                                "?ApiKey=TOK|verifypeer=false" % ITEM,)


def test_without_certificate_check_the_transcode_url_gets_it_after_its_options():
    source, _ = play({"PlaySessionId": "p", "MediaSources": [
        {"Id": "m", "SupportsDirectStream": False,
         "TranscodingUrl": "/videos/x/master.m3u8?ApiKey=TOK&a=b"}]}, **UNCHECKED)
    assert source.url == "https://srv:8920/videos/x/master.m3u8?ApiKey=TOK&a=b|verifypeer=false"


def test_kodi_options_join_an_existing_option_list():
    from jellybear.adapters.jellyfin.kodi_url import for_kodi
    assert for_kodi("http://s/a?x=1", False) == "http://s/a?x=1|verifypeer=false"
    assert for_kodi("http://s/a?x=1|User-Agent=k", False) == (
        "http://s/a?x=1|User-Agent=k&verifypeer=false")
    assert for_kodi("http://s/a?x=1", True) == "http://s/a?x=1"


def test_kodi_options_drop_the_certificate_option_and_keep_the_others():
    from jellybear.adapters.jellyfin.kodi_url import for_kodi
    assert for_kodi("http://s/a|verifypeer=false", True) == "http://s/a"
    assert for_kodi("http://s/a|User-Agent=k&verifypeer=false", True) == "http://s/a|User-Agent=k"
    assert for_kodi("http://s/a|verifypeer=false", False) == "http://s/a|verifypeer=false"


def test_device_profile_shape():
    p = device_profile.build(None)
    assert device_profile.build(8000000)["MaxStreamingBitrate"] == 8000000
    assert p["DirectPlayProfiles"] == [{"Type": "Video"}, {"Type": "Audio"}]
    assert p["TranscodingProfiles"][0]["Protocol"] == "hls"
    assert {"Format": "vtt", "Method": "External"} in p["SubtitleProfiles"]
    assert {"Format": "dvdsub", "Method": "Embed"} in p["SubtitleProfiles"]


# Songs: a media source without a video stream is audio
def _audio_info(**source):
    import json
    from pathlib import Path
    path = Path(__file__).parent.parent / "fixtures" / "jellyfin" / "playback_info_audio.json"
    info = json.loads(path.read_text(encoding="utf-8"))
    info["MediaSources"][0].update(source)
    return info


def test_audio_source_resolves_to_the_audio_stream():
    info = _audio_info()
    ms, session = info["MediaSources"][0]["Id"], info["PlaySessionId"]
    source, _ = play(info)
    assert source.url == ("http://srv:8096/Audio/%s/stream?static=true&mediaSourceId=%s"
                          "&playSessionId=%s&ApiKey=TOK" % (ITEM, ms, session))
    assert (source.method, source.subtitles) == ("DirectStream", ())


def test_audio_stream_carries_verifypeer_without_check():
    source, _ = play(_audio_info(), **UNCHECKED)
    assert source.url.startswith("https://srv:8920/Audio/%s/stream?static=true" % ITEM)
    assert source.url.endswith("&ApiKey=TOK|verifypeer=false")


def test_audio_transcode_keeps_the_server_url():
    source, _ = play(_audio_info(SupportsDirectStream=False,
                                 TranscodingUrl="/audio/x/stream.mp3?ApiKey=TOK&a=b"))
    assert source.url == "http://srv:8096/audio/x/stream.mp3?ApiKey=TOK&a=b"
    assert source.method == "Transcode"


def test_a_source_with_a_video_stream_stays_a_video():
    info = _audio_info()
    info["MediaSources"][0]["MediaStreams"].append({"Type": "Video", "Index": 1})
    source, _ = play(info)
    assert "/Videos/%s/stream" % ITEM in source.url


def test_profile_allows_direct_audio():
    assert {"Type": "Audio"} in device_profile.build(None)["DirectPlayProfiles"]


def test_the_profile_lifts_jellyfins_8_mbit_default():
    """Without them Jellyfin takes 8 Mbit/s for both: a Blu-ray rip transcoded to AAC
    (measured on Jellyfin 12, reasons ContainerBitrateExceedsLimit, AudioCodecNotSupported)."""
    p = device_profile.build(None)
    assert p["MaxStaticBitrate"] == p["MaxStreamingBitrate"] == device_profile.UNLIMITED
    assert device_profile.UNLIMITED >= 400_000_000
    limited = device_profile.build(20_000_000)
    assert limited["MaxStaticBitrate"] == limited["MaxStreamingBitrate"] == 20_000_000


def _logged(caplog, info) -> str:
    """What play_source logs (jellybear loggers do not propagate to caplog's root)."""
    import logging
    logger = logging.getLogger("jellybear.play")
    logger.addHandler(caplog.handler)
    try:
        play(info)
    finally:
        logger.removeHandler(caplog.handler)
    return caplog.text


def test_a_transcode_logs_jellyfins_reasons(caplog):
    text = _logged(caplog, {"PlaySessionId": "ps2", "MediaSources": [
        {"Id": "ms1", "SupportsDirectStream": False, "TranscodingUrl":
         "/videos/x/master.m3u8?ApiKey=TOK&TranscodeReasons=AudioCodecNotSupported,"
         "ContainerBitrateExceedsLimit"}]})
    assert ("%s plays as Transcode (AudioCodecNotSupported,ContainerBitrateExceedsLimit)"
            % ITEM) in text
    assert "TOK" not in text


def test_a_direct_play_logs_its_method(caplog):
    text = _logged(caplog, {"PlaySessionId": "ps1", "MediaSources": [
        {"Id": "ms1", "SupportsDirectStream": True, "MediaStreams": []}]})
    assert "%s plays as DirectStream" % ITEM in text


def test_a_transcode_keeps_every_audio_codec_a_ts_carries():
    """Jellyfin transcodes the video for a bitrate limit: the DTS track stays as it is, so
    Kodi decodes it or passes it through (TrueHD does not fit in TS)."""
    codecs = device_profile.build(None)["TranscodingProfiles"][0]["AudioCodec"].split(",")
    assert codecs == ["aac", "ac3", "eac3", "dts", "mp3"]


def test_the_bitrate_setting_reaches_playback_info():
    client = FakeClient({"PlaySessionId": "p", "MediaSources": [
        {"Id": "ms1", "SupportsDirectStream": True, "MediaStreams": []}]})
    JellyfinApi(client, "U1").play_source(ITEM, 20_000_000)
    _, body, params = client.calls[0]
    assert params == {"userId": "U1", "maxStreamingBitrate": 20_000_000}
    assert body["DeviceProfile"]["MaxStaticBitrate"] == 20_000_000
