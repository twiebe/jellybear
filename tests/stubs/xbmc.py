from typing import List, Tuple

LOGDEBUG, LOGINFO, LOGWARNING, LOGERROR, LOGFATAL = 0, 1, 2, 3, 4

LOGGED: List[Tuple[str, int]] = []
BUILTINS: List[str] = []
JSONRPC: List[str] = []
INFO_LABELS: dict = {}
COND_VISIBILITY: dict = {}
SKIN_DIR = "skin.estuary"
JSONRPC_REPLY = {"value": None}  # callable(request dict) -> reply dict
IDLE_TIME = {"value": 0}
PLAYED: List[tuple] = []   # every Player.play(item, listitem) call
PLAYLIST_MUSIC, PLAYLIST_VIDEO = 0, 1


def reset():
    LOGGED.clear()
    BUILTINS.clear()
    JSONRPC.clear()
    JSONRPC_REPLY["value"] = None
    INFO_LABELS.clear()
    COND_VISIBILITY.clear()
    IDLE_TIME["value"] = 0
    PLAYED.clear()
    global SKIN_DIR
    SKIN_DIR = "skin.estuary"


def log(msg, level=LOGDEBUG):
    LOGGED.append((msg, level))


def executebuiltin(function, wait=False):
    BUILTINS.append(function)


def executeJSONRPC(request):
    JSONRPC.append(request)
    handler = JSONRPC_REPLY["value"]
    if handler is not None:
        import json
        return json.dumps(handler(json.loads(request)))
    return '{"jsonrpc": "2.0", "id": 1, "result": {}}'


def getInfoLabel(cond):
    return INFO_LABELS.get(cond, "")


def getCondVisibility(cond):
    return bool(COND_VISIBILITY.get(cond, False))


def getGlobalIdleTime():
    return IDLE_TIME["value"]


def getSkinDir():
    return SKIN_DIR


class Monitor:
    def __init__(self):
        self.aborted = False

    def abortRequested(self):
        return self.aborted

    def waitForAbort(self, timeout=0):
        return self.aborted

    def onNotification(self, sender, method, data):
        pass

    def onSettingsChanged(self):
        pass


class Player:
    """Like Kodi, the getters raise RuntimeError while nothing plays."""

    def __init__(self):
        self.playing = False
        self.time = 0.0
        self.total = 0.0
        self.file = ""
        self.item = None      # xbmcgui.ListItem of the playing item

    def _check(self):
        if not self.playing:
            raise RuntimeError("Kodi is not playing any media file")

    def isPlaying(self):
        return self.playing

    def isPlayingVideo(self):
        return self.playing

    def getTime(self):
        self._check()
        return self.time

    def getTotalTime(self):
        self._check()
        return self.total

    def getPlayingFile(self):
        self._check()
        return self.file

    def getPlayingItem(self):
        self._check()
        if self.item is None:
            import xbmcgui
            self.item = xbmcgui.ListItem(path=self.file)
        return self.item

    def seekTime(self, seconds):
        self.time = seconds

    def play(self, item="", listitem=None, windowed=False, startpos=-1):
        PLAYED.append((item, listitem))
        self.playing = True


class Actor:
    def __init__(self, name="", role="", order=-1, thumbnail=""):
        self.name, self.role, self.order, self.thumbnail = name, role, order, thumbnail


class VideoStreamDetail:
    def __init__(self, width=0, height=0, aspect=0.0, duration=0, codec="", stereomode="",
                 language="", hdrtype=""):
        self.width, self.height, self.aspect, self.duration = width, height, aspect, duration
        self.codec, self.stereomode, self.language, self.hdrtype = codec, stereomode, language, hdrtype


class AudioStreamDetail:
    def __init__(self, channels=-1, codec="", language=""):
        self.channels, self.codec, self.language = channels, codec, language


class SubtitleStreamDetail:
    def __init__(self, language=""):
        self.language = language


class PlayList:
    def __init__(self, playlist=PLAYLIST_VIDEO):
        self.type = playlist
        self.entries: list = []

    def clear(self):
        self.entries.clear()

    def add(self, url, listitem=None, index=-1):
        self.entries.append((url, listitem))

    def size(self):
        return len(self.entries)
