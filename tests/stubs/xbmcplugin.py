from typing import List, Tuple

ITEMS: List[Tuple[int, str, object, bool]] = []
RESOLVED: List[Tuple[int, bool, object]] = []
ENDED: List[Tuple[int, bool]] = []
CONTENT: List[Tuple[int, str]] = []
SORTS: List[Tuple[int, int]] = []
END_CACHE: List[bool] = []     # cacheToDisc of every endOfDirectory
BATCHES: List[int] = []        # the size of every addDirectoryItems call
CATEGORY: List[Tuple[int, str]] = []
PROPERTIES: dict = {}          # container properties of the last listing

SORT_METHOD_UNSORTED, SORT_METHOD_LABEL_IGNORE_THE = 0, 1
SORT_METHOD_VIDEO_YEAR, SORT_METHOD_DATEADDED = 2, 3
SORT_METHOD_VIDEO_RATING, SORT_METHOD_VIDEO_RUNTIME = 4, 5
SORT_METHOD_LASTPLAYED, SORT_METHOD_PLAYCOUNT = 6, 7


def reset():
    ITEMS.clear()
    RESOLVED.clear()
    ENDED.clear()
    CONTENT.clear()
    SORTS.clear()
    END_CACHE.clear()
    BATCHES.clear()
    CATEGORY.clear()
    PROPERTIES.clear()


def setPluginCategory(handle, category):
    CATEGORY.append((handle, category))


def setProperty(handle, key, value):
    PROPERTIES[key] = value


def addDirectoryItem(handle, url, listitem, isFolder=False, totalItems=0):
    ITEMS.append((handle, url, listitem, isFolder))
    return True


def addDirectoryItems(handle, items, totalItems=0):
    BATCHES.append(len(items))
    for url, listitem, is_folder in items:
        ITEMS.append((handle, url, listitem, is_folder))
    return True


def endOfDirectory(handle, succeeded=True, updateListing=False, cacheToDisc=True):
    ENDED.append((handle, succeeded))
    END_CACHE.append(cacheToDisc)


def setResolvedUrl(handle, succeeded, listitem):
    RESOLVED.append((handle, succeeded, listitem))


def setContent(handle, content):
    CONTENT.append((handle, content))


def addSortMethod(handle, sortMethod):
    SORTS.append((handle, sortMethod))
