from jellybear.adapters.jellyfin.artwork import ART_AUTO_1080, ArtUrls

RAW = {"Id": "m1", "Type": "Movie",
       "ImageTags": {"Primary": "pt", "Logo": "lt", "Thumb": "tt", "Banner": "bt"},
       "BackdropImageTags": ["bd"]}


def _width(url):
    return int(url.rsplit("maxWidth=", 1)[1])


def test_url_form_and_kodi_keys():
    art = ArtUrls("http://s:8096/", 1080).for_item(RAW)
    assert art["poster"] == "http://s:8096/Items/m1/Images/Primary/0?tag=pt&maxWidth=400"
    assert art["fanart"] == "http://s:8096/Items/m1/Images/Backdrop/0?tag=bd&maxWidth=1920"
    assert set(art) == {"poster", "fanart", "thumb", "clearlogo", "banner", "landscape"}
    assert _width(art["clearlogo"]) == 800 and _width(art["landscape"]) == 640


def test_art_width_scales_with_gui_height():
    art = ArtUrls("http://s", 720).for_item(RAW)
    assert _width(art["poster"]) == round(ART_AUTO_1080["poster"] * 2 / 3)
    assert _width(art["thumb"]) == round(ART_AUTO_1080["thumb"] * 2 / 3)
    assert _width(art["clearlogo"]) == round(ART_AUTO_1080["logo"] * 2 / 3)
    assert _width(art["fanart"]) == 1280


def test_fanart_capped_at_screen_width():
    # 2160 lines: auto 3840 is capped at 16:9 screen width 3840; 1080 stays 1920
    assert _width(ArtUrls("http://s", 2160).for_item(RAW)["fanart"]) == 3840
    assert ART_AUTO_1080["fanart"] == 1920


def test_art_key_changes_with_height():
    assert ArtUrls("http://s", 720).key() != ArtUrls("http://s", 1080).key()
    assert ArtUrls("http://s", 1080).key() == ArtUrls("http://other", 1080).key()


def test_episode_uses_still_as_thumb_and_series_poster():
    raw = {"Id": "e1", "Type": "Episode", "ImageTags": {"Primary": "st"},
           "SeriesId": "s1", "SeriesPrimaryImageTag": "sp"}
    art = ArtUrls("http://s", 1080).for_item(raw)
    assert "/Items/e1/Images/Primary/0?tag=st&maxWidth=640" in art["thumb"]
    assert "/Items/s1/Images/Primary/0?tag=sp&maxWidth=400" in art["poster"]


def test_parent_fallbacks_for_fanart_and_logo():
    raw = {"Id": "e1", "Type": "Episode", "ParentBackdropItemId": "s1",
           "ParentBackdropImageTags": ["pb"], "ParentLogoItemId": "s1",
           "ParentLogoImageTag": "pl"}
    art = ArtUrls("http://s", 1080).for_item(raw)
    assert "/Items/s1/Images/Backdrop/0?tag=pb" in art["fanart"]
    assert "/Items/s1/Images/Logo/0?tag=pl" in art["clearlogo"]


def test_person_thumb_only_with_image():
    a = ArtUrls("http://s", 1080)
    assert a.person({"Id": "p1", "PrimaryImageTag": "t"}).startswith("http://s/Items/p1/Images/Primary/0?tag=t")
    assert a.person({"Id": "p1"}) is None


def test_set_height_changes_widths_and_key():
    art = ArtUrls("http://s", 1080)
    before = art.key()
    art.set_height(2160)
    assert art.widths()["poster"] == 800 and art.key() != before


def test_without_certificate_check_kodi_skips_it_too():
    art = ArtUrls("https://s:8920", 1080, verify_tls=False)
    urls = art.for_item(RAW)
    assert urls["poster"] == ("https://s:8920/Items/m1/Images/Primary/0?tag=pt&maxWidth=400"
                              "|verifypeer=false")
    assert all(u.endswith("|verifypeer=false") for u in urls.values())
    assert art.person({"Id": "p1", "PrimaryImageTag": "x"}).endswith("|verifypeer=false")
    # the art key is about sizes; a connection with the check keeps its URLs as they are
    assert art.key() == ArtUrls("https://s:8920", 1080).key()
    assert "|" not in ArtUrls("https://s:8920", 1080).for_item(RAW)["poster"]


def test_music_art_maps_primary_to_thumb_with_music_widths():
    raw = {"Id": "a1", "Type": "MusicAlbum", "ImageTags": {"Primary": "pt", "Logo": "lt"},
           "BackdropImageTags": ["bd"]}
    art = ArtUrls("http://s", 1080).music(raw)
    assert set(art) == {"thumb", "fanart", "clearlogo"}
    assert _width(art["thumb"]) == 640 and _width(art["fanart"]) == 1920
    assert _width(art["clearlogo"]) == 800
    assert ArtUrls("http://s", 1080).music({"Type": "Audio", "Id": "s", "ImageTags": {
        "Primary": "p"}}) == {}
    assert ArtUrls("http://s", 1080).music({"Type": "MusicArtist"}) == {}
