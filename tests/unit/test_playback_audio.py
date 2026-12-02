"""Songs play and report like videos; a song never holds sync."""
import queue

import xbmcgui

from jellybear.adapters.kodi.player import KodiPlayer
from jellybear.app.playback_reporter import PlaybackState, PlaybackWorker
from jellybear.app.playback_service import Resolved
from jellybear.domain import gate
from jellybear.domain.errors import ConnectionLost
from jellybear.domain.model import ItemKind, ItemRef, KodiRef, UserData
from fakes import FakeClock, FakeSignal, GuardedMapping
from music_fakes import FakeMusicServer, music_item, recorded

SONG = "e39e321eb6b1bf6bacd54045cc725978"
REF = ItemRef("c1", SONG)
KREF = KodiRef("song", 4, 0, 0)
RESOLVED = Resolved("http://srv/Audio/x/stream?static=true", [], "ps", "DirectStream", "src")
PLUGIN = "plugin://plugin.video.jellybear/play/c1/" + SONG


class _Store:
    in_transaction = False


class Rig:
    def __init__(self):
        self.events = queue.Queue()
        self.player = KodiPlayer(self.events)
        self.player.isPlayingVideo = lambda: False       # a song through PAPlayer
        self.server = FakeMusicServer()
        self.clock = FakeClock()
        self.mapping = GuardedMapping(_Store())
        self.signal = FakeSignal()
        self.state = PlaybackState(self.clock)
        self.worker = PlaybackWorker(lambda cid: self.server, self.mapping, self.signal,
                                     self.player, self.clock, self.state)
        self.mapping.put_item(REF, "lib", KREF, "e1", UserData(False, 0, 0.0, None, False),
                              kodi_db="music", runtime_seconds=20.0)
        self.server.raws["lib"] = [recorded("songs")[0]]

    def play(self):
        self.player.playing, self.player.file = True, PLUGIN
        self.player.time, self.player.total = 3.0, 20.0
        self.player.item = xbmcgui.ListItem(path=PLUGIN)
        self.player.item.setProperty("jellybear.session", RESOLVED.to_json())
        self.player.onAVStarted()
        self.run()

    def stop(self):
        self.player.playing = False
        self.player.onPlayBackStopped()
        self.run()

    def run(self):
        while not self.events.empty():
            self.worker.handle(self.events.get_nowait())
        self.worker.tick()

    def reports(self, name=None):
        return [n for n, _ in self.server.reports(name)]


def test_song_stop_report_and_play_count_follow():
    rig = Rig()
    rig.server.user_datas[SONG] = {"Played": True, "PlayCount": 3, "PlaybackPositionTicks": 0}
    rig.play()
    assert rig.reports() == ["report_start"]
    rig.stop()
    assert rig.reports() == ["report_start", "report_stop"]
    (kref, ud, total), = rig.signal.user_data
    assert (kref, ud.played, ud.play_count, total) == (KREF, True, 3, 20.0)
    assert rig.mapping.user_data_of(REF).play_count == 3



def test_the_play_state_after_a_stop_skips_a_row_kodi_gave_away():
    """I4: the song's row plays another file now: Kodi and the mapping keep their state."""
    rig = Rig()
    rig.server.user_datas[SONG] = {"Played": True, "PlayCount": 3, "PlaybackPositionTicks": 0}
    rig.signal.owners[("song", 4)] = None
    rig.play()
    rig.stop()
    assert rig.reports() == ["report_start", "report_stop"]
    assert rig.signal.user_data == []
    assert rig.mapping.user_data_of(REF).play_count == 0
    assert rig.signal.take_drift() is True

def test_song_stop_kept_while_server_down():
    rig = Rig()
    rig.server.fail_on["report_stop"] = ConnectionLost("down")
    rig.play()
    rig.stop()
    assert rig.signal.user_data == []                # the server has not heard of it
    rig.clock.advance(5)
    rig.worker.flush_kept("c1")
    assert rig.reports("report_stop") == ["report_stop", "report_stop"]
    assert len(rig.signal.user_data) == 1


def test_song_does_not_hold_sync():
    rig = Rig()
    rig.play()
    assert rig.state.playing == REF and not rig.state.video_playing
    st = gate.KodiState(video_playing=rig.state.video_playing, playing=rig.state.playing,
                        modal_dialog=False, idle_seconds=0, screensaver=False,
                        seconds_since_stop=rig.state.seconds_since_stop())
    assert gate.may_write_metadata(st)


def test_music_fake_serves_all_kinds_as_music_items():
    server = FakeMusicServer()
    server.raws["lib"] = recorded("artists") + recorded("albums") + recorded("songs")
    kinds = (ItemKind.MUSIC_ARTIST, ItemKind.MUSIC_ALBUM, ItemKind.AUDIO)
    items, total = server.items("lib", kinds, 0, 100)
    assert total == len(items) == 41
    assert {i.kind for i in items} == set(kinds) and all(i.item is not None for i in items)
    assert server.count("lib", (ItemKind.AUDIO,)) == 30
    page, total = server.items("lib", (ItemKind.AUDIO,), 5, 10)
    assert (len(page), total) == (10, 30)
    only, _ = server.items("lib", (ItemKind.AUDIO,), 0, 10, ids=[SONG])
    assert [i.id for i in only] == [SONG] and only[0].album_id
    assert music_item("x", "MusicAlbum")["Type"] == "MusicAlbum"
