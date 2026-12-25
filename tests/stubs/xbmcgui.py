from typing import Dict, List

_WINDOW_PROPS: Dict[int, Dict[str, str]] = {}
DIALOGS: List[tuple] = []           # every dialog call, in order
SELECT_MARKS: List[list] = []       # per select(): which ListItems were marked (None: plain strings)
ANSWERS: Dict[str, list] = {}       # scripted answers per dialog kind, popped in order

INPUT_ALPHANUM = 0
ALPHANUM_HIDE_INPUT = 2
DLG_YESNO_NO_BTN = 10
DLG_YESNO_YES_BTN = 11
NOTIFICATION_INFO = "info"
NOTIFICATION_WARNING = "warning"


def reset():
    _WINDOW_PROPS.clear()
    DIALOGS.clear()
    SELECT_MARKS.clear()
    ANSWERS.clear()
    DialogProgress.cancel_next = False


def _answer(kind, default):
    queue = ANSWERS.get(kind)
    return queue.pop(0) if queue else default


SCREEN_HEIGHT = 1080


def getScreenHeight():
    return SCREEN_HEIGHT


class Window:
    def __init__(self, window_id=10000):
        self.id = window_id

    def _props(self):
        return _WINDOW_PROPS.setdefault(self.id, {})

    def getProperty(self, key):
        return self._props().get(key, "")

    def setProperty(self, key, value):
        self._props()[key] = value

    def clearProperty(self, key):
        self._props().pop(key, None)


class Dialog:
    def notification(self, heading, message, icon="", time=5000, sound=True):
        DIALOGS.append(("notification", heading, message, icon, time, sound))

    def ok(self, heading, message):
        DIALOGS.append(("ok", heading, message))
        return True

    def yesno(self, heading, message, nolabel="", yeslabel="", autoclose=0,
              defaultbutton=DLG_YESNO_NO_BTN):
        DIALOGS.append(("yesno", heading, message, defaultbutton))
        return _answer("yesno", False)

    def yesnocustom(self, heading, message, customlabel, nolabel="", yeslabel="",
                    autoclose=0, defaultbutton=DLG_YESNO_NO_BTN):
        DIALOGS.append(("yesnocustom", heading, message, defaultbutton, customlabel,
                        nolabel, yeslabel))
        return _answer("yesnocustom", -1)

    def select(self, heading, list, autoclose=0, preselect=-1, useDetails=False):
        DIALOGS.append(("select", heading, [getattr(x, "label", str(x)) for x in list],
                        preselect))
        SELECT_MARKS.append([x.isSelected() for x in list]
                            if list and hasattr(list[0], "isSelected") else None)
        return _answer("select", -1)

    def multiselect(self, heading, options, autoclose=0, preselect=None, useDetails=False):
        DIALOGS.append(("multiselect", heading, [getattr(x, "label", str(x)) for x in options],
                        list(preselect or [])))
        return _answer("multiselect", None)

    def input(self, heading, defaultt="", type=INPUT_ALPHANUM, option=0, autoclose=0):
        DIALOGS.append(("input", heading, defaultt, type, option))
        return _answer("input", "")


class DialogProgress:
    cancel_next = False

    def create(self, heading, message=""):
        DIALOGS.append(("progress.create", heading, message))

    def update(self, percent, message=""):
        DIALOGS.append(("progress.update", percent, message))

    def iscanceled(self):
        return DialogProgress.cancel_next

    def close(self):
        DIALOGS.append(("progress.close",))


class DialogProgressBG:
    def create(self, heading, message=""):
        DIALOGS.append(("bg.create", heading, message))

    def update(self, percent=0, heading="", message=""):
        DIALOGS.append(("bg.update", percent, heading, message))

    def close(self):
        DIALOGS.append(("bg.close",))


VIDEO_TAG_METHODS = frozenset("""
setDbId setUniqueID setUniqueIDs setYear setEpisode setSeason setSortEpisode setSortSeason
setEpisodeGuide setTop250 setSetId setTrackNumber setRating setRatings setUserRating setPlaycount
setMpaa setPlot setPlotOutline setTitle setOriginalTitle setSortTitle setTagLine setTvShowTitle
setTvShowStatus setGenres setCountries setDirectors setStudios setWriters setDuration setPremiered
setSet setSetOverview setTags setProductionCode setFirstAired setLastPlayed setAlbum setVotes
setArtists setCast setFile setPath setIMDBNumber setDateAdded setMediaType setResumePoint
setTrailer addSeason addSeasons addVideoStream addAudioStream addSubtitleStream
""".split())
MUSIC_TAG_METHODS = frozenset("""
setDbId setURL setTitle setMediaType setArtist setAlbum setAlbumArtist setGenres setDuration
setTrack setDisc setLoved setYear setLyrics setPlayCount setLastPlayed setRating setUserRating
setComment setListeners setReleaseDate setAlbumReleaseType
""".split())


class RecordingTag:
    """Records every InfoTag setter as (name, args). Only the real Kodi 21 setters of its
    kind are accepted, so a misspelled one fails."""

    METHODS = frozenset()

    def __init__(self):
        self.calls: list = []

    def __getattr__(self, name):
        if name in self.METHODS:
            return lambda *args: self.calls.append((name, args))
        raise AttributeError(name)

    def args(self, name):
        return [a for n, a in self.calls if n == name]


class MusicInfoTag(RecordingTag):
    METHODS = MUSIC_TAG_METHODS

    def __init__(self, media_type="", db_id=-1):
        super().__init__()
        self._media_type, self._db_id = media_type, db_id

    def getMediaType(self):
        return self._media_type

    def getDbId(self):
        return self._db_id


class VideoInfoTag(RecordingTag):
    METHODS = VIDEO_TAG_METHODS

    def __init__(self, media_type="", db_id=-1):
        super().__init__()
        self._media_type, self._db_id = media_type, db_id

    def getMediaType(self):
        return self._media_type

    def getDbId(self):
        return self._db_id


class ListItem:
    def __init__(self, label="", label2="", path="", offscreen=False):
        self.label, self.label2, self.path = label, label2, path
        self.offscreen = offscreen
        self.video_tag = VideoInfoTag()
        self.recorded_music = MusicInfoTag()
        self.art: dict = {}
        self.is_folder = None
        self.props: Dict[str, str] = {}
        self.subtitles = []
        self.selected = False
        self.context_menu: list = []

    def addContextMenuItems(self, items, replaceItems=False):
        self.context_menu.extend(items)

    def setPath(self, path):
        self.path = path

    def getPath(self):
        return self.path

    def select(self, selected):
        self.selected = bool(selected)

    def isSelected(self):
        return self.selected

    def setProperty(self, key, value):
        self.props[key] = value

    def getProperty(self, key):
        return self.props.get(key, "")

    def getVideoInfoTag(self):
        return self.video_tag

    def setSubtitles(self, paths):
        self.subtitles = list(paths)

    def getMusicInfoTag(self):
        return self.recorded_music

    def setArt(self, art):
        self.art = dict(art)

    def setIsFolder(self, value):
        self.is_folder = value
