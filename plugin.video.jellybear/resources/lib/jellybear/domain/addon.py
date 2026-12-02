"""The add-on's id and the URL prefix of everything it serves: the plugin root, the play URLs
and the path rows it owns in Kodi. Domain, so the router, the browse view, the signal and the
SQL modules share one literal without an adapter importing another."""
from __future__ import annotations

ADDON_ID = "plugin.video.jellybear"
PLUGIN_URL = "plugin://%s/" % ADDON_ID
PLAY_URL = PLUGIN_URL + "play/"
# series rows and library tops: the add-on's medialibraryscanpath (addon.xml), so Kodi's clean
# asks check_exists for them alone, never for a file under play/
SHOW_URL = PLUGIN_URL + "show/"
