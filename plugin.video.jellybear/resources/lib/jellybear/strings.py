"""The add-on's user-facing texts: ids into strings.po, looked up through Kodi.

Texts with ``{fields}`` are filled with str.format; both languages carry the same fields.
"""
from __future__ import annotations

TITLE = 32000                   # Jellybear: notification and progress heading

# settings.xml
CAT_CONNECTION = 32001
SETUP = 32002                   # Verbindungen verwalten …: opens the manage dialog; root entry
SETUP_HELP = 32003
CAT_PLAYBACK = 32010
GROUP_SKIP = 32011
SEG_INTRO = 32012
SEG_RECAP = 32013
SEG_OUTRO = 32014
SEG_PREVIEW = 32015
SEG_COMMERCIAL = 32016
MODE_BUTTON = 32017
MODE_SKIP = 32018
MODE_NOTHING = 32019
SEG_INTRO_HELP = 32020
SEG_RECAP_HELP = 32021
SEG_OUTRO_HELP = 32022
SEG_PREVIEW_HELP = 32023
SEG_COMMERCIAL_HELP = 32024
CAT_ADVANCED = 32030
REBUILD = 32031
REBUILD_HELP = 32032

# connection setup
SERVER_HEADING = 32100
ENTER_ADDRESS = 32101
ADDRESS_HEADING = 32102
SERVER_LABEL = 32103            # {name} ({version})
TOO_OLD_LABEL = 32104           # {label} – zu alt
TOO_OLD_HEADING = 32105
TOO_OLD_TEXT = 32106            # {name} {version}
CERT_HEADING = 32107
CERT_TEXT = 32108
SERVER_UNREACHABLE = 32109      # also the service's outage notice
UNREACHABLE_TEXT = 32110        # {address}
SIGN_IN_HEADING = 32111
QUICK_CONNECT = 32112
USER_PASSWORD = 32113
QUICK_CONNECT_CODE = 32114      # {code}
QUICK_CONNECT_EXPIRED = 32115
USER_HEADING = 32116
OTHER_USER = 32117
USER_NAME = 32118
PASSWORD = 32119
SIGN_IN_FAILED = 32120
SIGN_IN_FAILED_TEXT = 32121
REMEMBER_HEADING = 32122
REMEMBER_TEXT = 32123
LIBRARIES_HEADING = 32124
DONE = 32125
LIBRARY_LABEL = 32126           # {name}: {mode}
LIB_SYNC = 32127
LIB_OFF = 32128
LIB_HELD = 32129                # {connection}
CONNECTION_LABEL = 32130        # {server} ({user})
FOREIGN_HEADING = 32131
FOREIGN_TEXT = 32132            # {addons}
FOREIGN_PKC = 32133
FOREIGN_JELLYFIN = 32134
SETUP_FAILED = 32136
SETUP_FAILED_TEXT = 32137

# service
RELOGIN = 32140                 # {name}
KODI_UNKNOWN = 32141
SYNC_PROGRESS = 32142           # {library} {done} {total}
ART_PROGRESS = 32339            # {done} {total}: images the precacher still loads

# rebuild
REBUILD_HEADING = 32150
REBUILD_TEXT = 32151
SERVICE_DOWN = 32152

# managing connections
MANAGE_HEADING = 32160
ADD_CONNECTION = 32161
REMEMBER_LABEL = 32162          # {state}
VERIFY_LABEL = 32163            # {state}
LIBRARIES_ENTRY = 32164
SIGN_IN_AGAIN = 32165
REMOVE_CONNECTION = 32166
REMOVE_HEADING = 32166          # the same text
REMOVE_TEXT = 32167             # {name}
STATE_ON = 32168
STATE_OFF = 32169
OTHER_USER_SIGNED_IN = 32170
CERT_STILL_REJECTED = 32171
LIB_UNSUPPORTED = 32172         # {name}
LIB_TAKEN = 32173               # {name} {connection}
NAME_LABEL = 32174              # {name}; menu entry
NAME_HEADING = 32175            # input heading
FAILED_LINE = 32180             # {count}
FAILED_HEADING = 32181
FAILED_TEXT = 32182             # {names}
FAILED_MORE = 32183             # {count}
RETRY_DONE = 32184              # {ok} {left}
RETRY_NONE = 32185
CONTEXT_LABEL = 32190
FAVORITE_ADD = 32191
FAVORITE_REMOVE = 32192
REFRESH = 32193
FAVORITE_ADDED = 32194
FAVORITE_REMOVED = 32195
REFRESH_STARTED = 32196
REFRESH_LOCAL_ONLY = 32197
NOT_OURS = 32198
SERVER_REFUSED = 32199
TRY_AGAIN = 32200
# add to playlist (32203-32212)
PLAYLIST_ADD = 32203            # menu entry
PLAYLIST_HEADING = 32204
PLAYLIST_NEW = 32205
PLAYLIST_ALREADY = 32206        # {name}
PLAYLIST_NAME = 32207
PLAYLIST_ADDED_ONE = 32208      # {name}
PLAYLIST_ADDED_MANY = 32209     # {count}
PLAYLIST_HAD_IT = 32210
PLAYLIST_FAILED = 32211         # {names}
PLAYLIST_NOTHING = 32212
# delete from server (32213-32222)
DELETE_ENTRY = 32213            # menu entry
DELETE_HEADING = 32214
DELETE_ONE = 32215              # {name}
DELETE_EPISODES = 32216         # {name} {count}
DELETE_SONGS = 32217            # {name} {count}
DELETED = 32218                 # {name}
DELETE_FAILED = 32219
DELETE_SETTING = 32220
DELETE_SETTING_HELP = 32221
CONTEXT_CATEGORY = 32222
# the play state of a Browse title (32223-32225), menu entries
MARK_WATCHED = 32223
MARK_UNWATCHED = 32224
RESET_RESUME = 32225

# jellybear.db the service and the plugin cannot use
MAPPING_NEWER = 32201
MAPPING_DAMAGED = 32202

# browse
LIB_BROWSE = 32240
LIB_BROWSE_ONLY = 32331         # {mode}; a library type that never syncs
BROWSE_PLAYLISTS = 32241
BROWSE_UNREACHABLE = 32244      # {name}
BROWSE_WITH_CONNECTION = 32245  # {name} {connection}
# the browse filter (docs/browse-filter.md)
FILTER_ENTRY = 32246            # context menu entry
FILTER_HEADING = 32247
FILTER_SHOW = 32248             # {count}
FILTER_CLEAR = 32249
FILTER_ANY = 32250
FILTER_WATCHED = 32251
FILTER_GENRE = 32252
FILTER_RES = 32253
FILTER_HDR = 32254
FILTER_AUDIO = 32255
FILTER_CHANNELS = 32256
FILTER_STUDIO = 32257
FILTER_UNWATCHED = 32258
FILTER_INPROGRESS = 32259
FILTER_SEEN = 32260
FILTER_HDR_ANY = 32261
FILTER_STEREO = 32262
# removing what jellyfin-kodi put into the Kodi library (32280-32299)
MOVE_ENTRY = 32280              # root entry and dialog heading
MOVE_TEXT = 32281
MOVE_OFFER = 32282
MOVE_STARTED = 32283
MOVE_DONE = 32284               # {count}
MOVE_ADVICE = 32285             # {count}
MOVE_NOTHING = 32286
MOVE_UNREADABLE = 32287
MOVE_KEPT = 32288               # {count}
MOVE_KEPT_MUSIC = 32289         # {count}

# setup welcome and Jellyfin for Kodi check (32300-32319)
WELCOME_HEADING = 32300
WELCOME_TEXT = 32301
WELCOME_GO = 32302
CANCEL = 32303
JFK_FOUND_HEADING = 32304
JFK_FOUND_TEXT = 32305
JFK_OPEN = 32306
JFK_CONTINUE = 32307
JFK_EMPTY_TEXT = 32308

# rows of a former install or another profile, removed on request (32320-32323)
STRANGERS_ENTRY = 32320         # {count}; root entry
STRANGERS_HEADING = 32321
STRANGERS_TEXT = 32322          # {count}
STRANGERS_STARTED = 32323

# Kodi on MySQL/MariaDB (32324-32339)
MYSQL_VIDEO = 32324             # sync off
MYSQL_MUSIC = 32325             # music off

# SyncService(text=...) keys
_SYNC_KEYS = {"sync_progress": SYNC_PROGRESS}
# browse_view.TEXT keys
_BROWSE_KEYS = {"playlists": BROWSE_PLAYLISTS, "unreachable": BROWSE_UNREACHABLE,
                "with_connection": BROWSE_WITH_CONNECTION, "filter": FILTER_ENTRY,
                "add_to_playlist": PLAYLIST_ADD, "delete": DELETE_ENTRY,
                "mark_watched": MARK_WATCHED, "mark_unwatched": MARK_UNWATCHED,
                "reset_resume": RESET_RESUME}


def get(string_id: int) -> str:
    import xbmcaddon
    return xbmcaddon.Addon().getLocalizedString(string_id)


def text(string_id: int, **values: object) -> str:
    return get(string_id).format(**values)


def sync_text(key: str, values: dict) -> str:
    """The ``text`` callable SyncService takes."""
    return text(_SYNC_KEYS[key], **values)


def browse_text(key: str, values: dict) -> str:
    """The ``text`` callable the router and browse_view take."""
    return text(_BROWSE_KEYS[key], **values)
