import json
import urllib.parse

import pytest
import xbmc
import xbmcvfs

from jellybear.adapters.kodi.image_cache import KodiImageCache

URL = "http://jf:8096/Items/m1/Images/Primary/0?tag=p1&maxWidth=400"


def textures(found):
    def reply(request):
        return {"jsonrpc": "2.0", "id": 1,
                "result": {"textures": [{"textureid": 7, "url": request["params"]["filter"]["value"]}]
                           if found else []}}
    xbmc.JSONRPC_REPLY["value"] = reply


def wrapped(url):
    return "image://" + urllib.parse.quote(url, safe="") + "/"


def test_a_cached_url_is_not_opened():
    textures(found=True)
    assert KodiImageCache().cache(URL) is False
    assert xbmcvfs.OPENED == []
    request = json.loads(xbmc.JSONRPC[0])
    assert request["method"] == "Textures.GetTextures"
    assert request["params"]["filter"] == {"field": "url", "operator": "is", "value": URL}


def test_a_new_url_is_opened_wrapped():
    textures(found=False)
    xbmcvfs.CONTENT[wrapped(URL)] = b"\xff\xd8jpeg"
    assert KodiImageCache().cache(URL) is True
    assert xbmcvfs.OPENED == [wrapped(URL)]


def test_the_certificate_option_stays_in_the_url():
    url = URL + "|verifypeer=false"
    textures(found=False)
    xbmcvfs.CONTENT[wrapped(url)] = b"img"
    KodiImageCache().cache(url)
    assert json.loads(xbmc.JSONRPC[0])["params"]["filter"]["value"] == url
    assert "%7Cverifypeer%3Dfalse" in xbmcvfs.OPENED[0]


def test_nothing_read_raises():
    textures(found=False)
    with pytest.raises(OSError):
        KodiImageCache().cache(URL)


def test_cached_urls_lists_all_texture_urls():
    xbmc.JSONRPC_REPLY["value"] = lambda request: {"jsonrpc": "2.0", "id": 1, "result": {
        "textures": [{"textureid": 1, "url": "http://a"}, {"textureid": 2, "url": "http://b"}]}}
    assert KodiImageCache().cached_urls() == {"http://a", "http://b"}
    request = json.loads(xbmc.JSONRPC[0])
    assert request["method"] == "Textures.GetTextures"
    assert request["params"] == {"properties": ["url"], "filter": {
        "field": "url", "operator": "startswith", "value": "http"}}


def test_cached_urls_of_an_empty_cache():
    xbmc.JSONRPC_REPLY["value"] = lambda request: {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert KodiImageCache().cached_urls() == set()
