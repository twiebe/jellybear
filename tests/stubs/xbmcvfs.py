import os
from pathlib import Path
from typing import Optional

PROFILE: Optional[Path] = None


def translatePath(path):
    if path.startswith("special://database/"):
        path = "special://profile/Database/" + path[len("special://database/"):]
    if path.startswith("special://userdata/"):     # the master profile, the only one here
        path = "special://profile/" + path[len("special://userdata/"):]
    if path.startswith("special://profile/"):
        if PROFILE is None:
            raise RuntimeError("use the kodi_profile fixture")
        return str(PROFILE / path[len("special://profile/"):])
    return path


def exists(path):
    return os.path.exists(path)


def mkdirs(path):
    os.makedirs(path, exist_ok=True)
    return True


OPENED = []         # every File(path)
CONTENT = {}        # path -> bytes File(path).readBytes() returns


def reset():
    OPENED.clear()
    CONTENT.clear()


class File:
    def __init__(self, path, mode=None):
        self._path = path
        OPENED.append(path)

    def readBytes(self, numBytes=0):
        return CONTENT.get(self._path, b"")

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
