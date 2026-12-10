"""Connection setup (design 7.8), authenticated APIs and token renewal with backoff."""
from __future__ import annotations

import hashlib
import threading
import time
import uuid
from dataclasses import dataclass, replace
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from .. import log, strings
from ..domain.browse import BROWSE_TYPES, HIDDEN_TYPES
from ..domain.choice import blocked_by
from ..domain.errors import (AuthRejected, CertificateRejected, ConnectionLost, ServerRefused,
                             ServerTooOld)
from ..domain.model import Connection, Library, LibraryChoice, Mode
from ..ports.clock import Clock
from ..ports.mapping_store import MappingStore
from ..ports.media_server import MediaServer
from ..ports.secrets import Secrets
from ..ports.ui import UiPort
from .onboarding import Onboarding
from .sync_service import SYNCED_TYPES

_LOG = log.get("app.connection")

# Re-login attempts after the first failed one (design 7.8): keeps clear of Jellyfin's
# login lockout. Replaces the fork's once-a-minute retry.
BACKOFF_MINUTES = [1, 5, 15, 60]
# a disabled account (403 at sign-in) is asked again each minute: no lockout counts it
DISABLED_RETRY = 60.0
QUICK_CONNECT_POLL = 2.0
QUICK_CONNECT_LIMIT = 300.0
FOREIGN_ADDONS = (("plugin.video.plexkodiconnect", strings.FOREIGN_PKC),)
FOREIGN_HINT_KEY = "hint.foreign_shown"
# ids of leaving connections (comma-separated): removed in the dialog, or replaced in v0.1
# data. The service removes them and their rows in Kodi, also after a restart if it was not
# running when the plugin wrote the key. The key keeps its v0.1 name.
LEAVING_KEY = "connections.replaced"
# every connection id this jellybear.db stored (comma-separated), kept after removal. Kodi
# rows under our prefix of another id belong to another profile sharing Kodi's video
# database: the removal of orphans leaves them.
KNOWN_KEY = "connections.known"
# a refused saved password secrets.json could not lose (locked, read-only): its digest, so a
# restart does not send it again. A new sign-in ends it.
REJECTED_KEY = "password_rejected:%s"
DEVICE_ID_KEY = "device_id"     # this Kodi's: for connections stored without their own
FOUND_DEADLINE = 3.0            # seconds for checking every server discovery found
NAME_MAX = 60                   # characters of a connection name
LOGOUT_TIMEOUT = (3, 5)         # connect, read: a best-effort logout keeps a dialog waiting

MakeClient = Callable[..., object]      # (url, verify_tls, device_id, token=None) -> client
MakeApi = Callable[[object, Optional[str]], MediaServer]   # (client, user_id) -> api
Check = Callable[[object], Tuple[str, str, str]]           # client -> (id, name, version)


def urls_for(address: str) -> List[str]:
    """The URLs to try for an address in order. Without a scheme: https first, http only
    when https cannot connect (M12)."""
    if "://" in address:
        return [address]
    return ["https://" + address, "http://" + address]


_MODE_TEXT = {Mode.SYNC: strings.LIB_SYNC, Mode.BROWSE: strings.LIB_BROWSE,
              Mode.OFF: strings.LIB_OFF}


def _syncable(lib: Library, music_on: bool) -> bool:
    return lib.collection_type in SYNCED_TYPES and (music_on or lib.collection_type != "music")


def _next_mode(mode: Mode, synced: bool) -> Mode:
    """A synced type cycles sync, browse, off; a type only browse handles, browse and off."""
    if not synced:
        return Mode.OFF if mode is Mode.BROWSE else Mode.BROWSE
    return {Mode.SYNC: Mode.BROWSE, Mode.BROWSE: Mode.OFF, Mode.OFF: Mode.SYNC}[mode]


def connection_label(conn: Connection, text: Callable[..., str]) -> str:
    """How a connection is named to the user; ``text(string_id, **values)`` formats a string."""
    return conn.name or automatic_name(conn, text)


def automatic_name(conn: Connection, text: Callable[..., str]) -> str:
    """The name a connection has until the user gives it one: it follows server and user."""
    if not conn.user_name:
        return conn.server_name
    return text(strings.CONNECTION_LABEL, server=conn.server_name, user=conn.user_name)


def _digest(connection_id: str, password: str) -> str:
    return hashlib.sha256(("%s\0%s" % (connection_id, password)).encode("utf-8")).hexdigest()


def remember_connections(mapping: MappingStore, ids: Sequence[str] = ()) -> None:
    """Adds ``ids`` to KNOWN_KEY. A file from before the key gets the stored and leaving
    connections first; connections removed before that are not known any more."""
    with mapping.batch():
        value = mapping.meta_get(KNOWN_KEY)
        if value is None:
            known = [c.id for c in mapping.connections()]
            known += [cid for cid in (mapping.meta_get(LEAVING_KEY) or "").split(",")
                      if cid and cid not in known]
            _LOG.info("known connections recorded: %d", len(known))
        else:
            known = [cid for cid in value.split(",") if cid]
        added = known + [cid for cid in dict.fromkeys(ids) if cid not in known]
        if value is None or added != known:
            mapping.meta_set(KNOWN_KEY, ",".join(added))


@dataclass
class _Server:
    url: str
    verify_tls: bool
    server_id: str
    name: str


@dataclass
class _Outage:
    token: Optional[str]        # the token that was rejected
    attempts: int = 0           # failed re-logins with the saved password
    next_at: float = 0.0        # monotonic time of the next allowed attempt
    announced: bool = False
    rejected: bool = False      # the saved password was refused: never send it again


class _Cancelled(Exception):
    pass


class _Unverified(Exception):
    """The server whose certificate the user accepted stopped answering."""


class ConnectionService:
    def __init__(self, mapping: MappingStore, secrets: Secrets, ui: UiPort,
                 make_client: MakeClient, make_api: MakeApi, clock: Clock, *,
                 check: Check, discover: Callable[[], List[Tuple[str, str, str]]],
                 has_addon: Callable[[str], bool] = lambda addon_id: False,
                 text: Callable[[int], str] = strings.get,
                 offer_move: Callable[[], None] = lambda: None,
                 onboarding: Optional[Onboarding] = None,
                 music_on: Callable[[], bool] = lambda: True) -> None:
        """``offer_move`` ends a setup. ``onboarding``: the welcome and the jellyfin-kodi
        check before the server step.
        ``music_on``: Kodi's music library is usable; without it a music library cannot be
        set to Sync."""
        self._mapping = mapping
        self._secrets = secrets
        self._ui = ui
        self._make_client = make_client
        self._make_api = make_api
        self._clock = clock
        self._check = check
        self._discover = discover
        self._has_addon = has_addon
        self._text = text
        self._offer_move = offer_move
        self._onboarding = onboarding
        self._music_on = music_on
        self._outages: Dict[str, _Outage] = {}
        self._address = ""          # the server the running setup talks to

    def _t(self, string_id: int, **values: object) -> str:
        return self._text(string_id).format(**values)

    # stored connections

    def has_connection(self) -> bool:
        return bool(self.connections())

    def connections(self) -> List[Connection]:
        """Stored connections without the leaving ones."""
        leaving = set(self.leaving())
        return [c for c in self._mapping.connections() if c.id not in leaving]

    def leaving(self) -> List[str]:
        """Connections removed (or replaced in v0.1) that the service has not removed yet."""
        return [cid for cid in (self._mapping.meta_get(LEAVING_KEY) or "").split(",") if cid]

    def _label(self, conn: Connection) -> str:
        return connection_label(conn, self._t)

    def _connection(self, connection_id: str) -> Connection:
        for conn in self._mapping.connections():
            if conn.id == connection_id:
                return conn
        raise KeyError(connection_id)

    def device_id(self) -> str:
        """This Kodi's device id, the fallback for a connection stored without its own."""
        device_id = self._mapping.meta_get(DEVICE_ID_KEY)
        if not device_id:
            device_id = uuid.uuid4().hex
            self._mapping.meta_set(DEVICE_ID_KEY, device_id)
        return device_id

    def _device_of(self, conn: Connection) -> str:
        return conn.device_id or self.device_id()

    def api_for(self, connection_id: str) -> MediaServer:
        conn = self._connection(connection_id)
        client = self._make_client(conn.server_url, conn.verify_tls, self._device_of(conn),
                                   self._secrets.token(conn.id))
        return self._make_api(client, conn.user_id)

    # renewal

    def renew(self, connection_id: str, now: bool = False) -> bool:
        """Called after the server rejected the token (401). True when a valid token is
        stored now: renewed with the saved password, or replaced by a new setup. ``now``:
        the user waits for it (a browse, a play), so the backoff does not hold it back."""
        conn = self._connection(connection_id)
        if conn.id in self.leaving():
            return False    # removed: its token was ended on purpose, nobody signs in again
        token = self._secrets.token(conn.id)
        outage = self._outages.get(conn.id)
        if outage is not None and token != outage.token:
            del self._outages[conn.id]      # signed in again through setup
            return True
        if outage is None:
            outage = self._outages[conn.id] = _Outage(token)
        password = self._secrets.password(conn.id)
        if password and self._mapping.meta_get(REJECTED_KEY % conn.id) == _digest(conn.id,
                                                                                 password):
            outage.rejected = True
        if outage.rejected or not password:
            self._announce(conn, outage)
            return False
        if not now and self._clock.monotonic() < outage.next_at:
            return False
        client = self._make_client(conn.server_url, conn.verify_tls, self._device_of(conn),
                                   None)
        try:
            _, new_token = self._make_api(client, None).authenticate(conn.user_name, password)
        except AuthRejected:
            # Jellyfin disables an account after a few failed logins: send it only once
            self._forget_rejected(conn, outage, password)
            self._announce(conn, outage)    # the user must act: once per outage
            return False
        except ConnectionLost as exc:
            _LOG.info("re-login of %s: server unreachable (%s)", conn.id, type(exc).__name__)
            return False
        except ServerRefused as exc:
            if exc.status != 403:
                self._back_off(conn, outage, "failed (%d)" % exc.status)
                return False
            # Jellyfin's answer for a disabled account: its token is gone for good, the
            # password is still right once the admin enables the account again
            outage.next_at = self._clock.monotonic() + DISABLED_RETRY
            _LOG.warning("re-login of %s refused (403, account disabled?), next try in 1 min",
                         conn.id)
            return False
        except Exception as exc:    # the server answered, so it counts
            self._back_off(conn, outage, "failed (%s)" % type(exc).__name__)
            return False
        self._secrets.set_token(conn.id, new_token)
        del self._outages[conn.id]
        _LOG.info("re-login of %s succeeded", conn.id)
        return True

    def _forget_rejected(self, conn: Connection, outage: _Outage, password: str) -> None:
        outage.rejected = True
        try:    # under the secrets lock: not a newer one a setup saved meanwhile
            deleted = self._secrets.drop_password(conn.id, password)
        except OSError as exc:
            _LOG.warning("re-login of %s: password rejected, could not delete it (%s)",
                         conn.id, type(exc).__name__)
            self._mapping.meta_set(REJECTED_KEY % conn.id, _digest(conn.id, password))
            return
        if not deleted:
            _LOG.warning("re-login of %s: password rejected, a newer password kept", conn.id)
            return
        _LOG.warning("re-login of %s: password rejected and deleted, waiting for a new sign-in",
                     conn.id)

    def _signed_in(self, connection_id: str) -> None:
        """A new sign-in stored its token and password: the outage and a refusal end."""
        self._outages.pop(connection_id, None)
        self._mapping.meta_delete(REJECTED_KEY % connection_id)

    def _back_off(self, conn: Connection, outage: _Outage, why: str) -> None:
        outage.attempts += 1
        wait = BACKOFF_MINUTES[min(outage.attempts, len(BACKOFF_MINUTES)) - 1]
        outage.next_at = self._clock.monotonic() + wait * 60
        _LOG.warning("re-login of %s %s, next try in %d min", conn.id, why, wait)

    def _announce(self, conn: Connection, outage: _Outage) -> None:
        if not outage.announced:
            outage.announced = True
            self._ui.notify(self._t(strings.RELOGIN, name=self._label(conn)))

    # setup

    def setup(self) -> Optional[Connection]:
        """The interactive flow. None when the user backed out or the server can't be used."""
        self._address = ""
        try:
            return self._setup()
        except _Cancelled:
            return None
        except ConnectionLost as exc:   # the server went away after it was checked
            _LOG.warning("setup: server lost (%s)", type(exc).__name__)
            self._ui.ok(self._t(strings.SERVER_UNREACHABLE),
                        self._t(strings.UNREACHABLE_TEXT, address=self._address))
            return None
        except Exception as exc:        # e.g. an HTTP error status: say so, store nothing
            # type and status only: a request URL may carry the Quick Connect secret
            _LOG.error("setup failed: %s %s", type(exc).__name__,
                       getattr(exc, "status", ""))
            self._ui.ok(self._t(strings.SETUP_FAILED), self._t(strings.SETUP_FAILED_TEXT))
            return None

    def _setup(self) -> Optional[Connection]:
        # a new connection gets its own device id: Jellyfin ties sessions and tokens to it,
        # so two users of one server must not share one
        device_id = uuid.uuid4().hex
        if self._onboarding is not None and not self._onboarding.start(
                first=not self.has_connection()):
            return None
        server = self._pick_server(device_id)
        if server is None:
            return None
        user_id, user_name, token, password, device_id = self._sign_in(server, device_id)
        signed_in = self._make_api(
            self._make_client(server.url, server.verify_tls, device_id, token), user_id)
        if not user_name:
            user_name = self._user_name(signed_in)
        known = self._known(server.server_id, user_id=user_id)
        # stored with the device id the token was issued for
        conn = Connection(known.id if known else uuid.uuid4().hex, server.server_id,
                          server.url, server.name, user_id, user_name, server.verify_tls,
                          device_id, known.name if known else "")
        # every question is answered before anything is stored: a failure or a back
        # until here leaves no half-made connection behind
        leaving = self.leaving()
        others_leaving = [cid for cid in leaving if cid != conn.id]
        choices, names = self._library_dialog(conn, signed_in, ignore=set(others_leaving))
        # back reads as empty here: it keeps the current name and the setup goes on
        conn = replace(conn, name=self._asked_name(conn, conn.name))
        remember_connections(self._mapping, [conn.id])     # before it is stored (M6)
        self._mapping.save_connection(conn)
        self._secrets.set_token(conn.id, token)
        self._secrets.set_password(conn.id, password)
        self._signed_in(conn.id)
        self._save_choices(conn, choices, names, set(others_leaving))
        if others_leaving != leaving:       # added again: it no longer leaves
            self._mapping.meta_set(LEAVING_KEY, ",".join(others_leaving))
        _LOG.info("connection %s to %s saved", conn.id, server.server_id)
        self._foreign_hint()
        try:
            self._offer_move()
        except Exception as exc:        # e.g. a busy jellybear.db: the connection is stored
            _LOG.warning("jellyfin-kodi removal not offered: %s", exc)
        return conn

    def _asked_name(self, conn: Connection, current: str) -> str:
        """What to store as ``conn``'s name: "" for the automatic one, else the typed text.
        Empty input keeps ``current``."""
        auto = automatic_name(conn, self._t)
        typed = self._ui.input(self._t(strings.NAME_HEADING), default=current or auto).strip()
        if not typed:
            return current
        # compared before the cap: an accepted long automatic name stays automatic
        return "" if typed == auto else typed[:NAME_MAX].strip()

    def _rename(self, conn: Connection) -> bool:
        name = self._asked_name(conn, conn.name)
        if name == conn.name:
            return False
        self._mapping.save_connection(replace(conn, name=name))
        return True

    @staticmethod
    def _user_name(api: MediaServer) -> str:
        try:
            return api.user_name()
        except Exception as exc:    # only a label: the connection works without it
            _LOG.info("user name not read: %s", type(exc).__name__)
            return ""

    def _known(self, server_id: str, *, user_id: str = "",
               user_name: str = "") -> Optional[Connection]:
        """The stored connection (leaving ones too) for this server and user."""
        for conn in self._mapping.connections():
            if conn.server_id != server_id:
                continue
            if user_id and conn.user_id == user_id:
                return conn
            if user_name and conn.user_name.casefold() == user_name.casefold():
                return conn
        return None

    # managing connections

    def manage(self) -> bool:
        """The dialog "Verbindungen verwalten". True when anything was stored."""
        if not self.has_connection():
            return self.setup() is not None
        changed = False
        while True:
            conns = self.connections()
            options = [self._label(c) for c in conns] + [self._t(strings.ADD_CONNECTION)]
            pick = self._ui.select(self._t(strings.MANAGE_HEADING), options)
            if pick < 0:
                return changed
            if pick < len(conns):
                changed = self.connection_menu(conns[pick]) or changed
            else:
                changed = self.setup() is not None or changed
                if self._onboarding is not None and self._onboarding.handed_over:
                    return changed      # jellyfin-kodi's own dialog follows: no select of ours

    def connection_menu(self, conn: Connection) -> bool:
        """What can be done with one connection. True when anything was stored."""
        changed = False
        pick = -1
        while True:
            conn = self._connection(conn.id)
            on = self._t(strings.STATE_ON)
            off = self._t(strings.STATE_OFF)
            entries: List[Tuple[str, Callable[[], bool]]] = [
                (self._t(strings.REMEMBER_LABEL,
                         state=on if self._secrets.password(conn.id) else off),
                 lambda: self._remember(conn))]
            if conn.server_url.startswith("https://"):
                entries.append((self._t(strings.VERIFY_LABEL, state=on if conn.verify_tls
                                        else off), lambda: self._verify(conn)))
            entries += [(self._t(strings.NAME_LABEL, name=self._label(conn)),
                         lambda: self._rename(conn)),
                        (self._t(strings.LIBRARIES_ENTRY), lambda: self.libraries(conn)),
                        (self._t(strings.SIGN_IN_AGAIN), lambda: self._sign_in_again(conn))]
            pick = self._ui.select(self._label(conn), [label for label, _ in entries]
                                   + [self._t(strings.REMOVE_CONNECTION)],
                                   preselect=max(pick, 0))
            if pick < 0:
                return changed
            if pick == len(entries):
                if self.remove(conn.id):
                    return True
                continue
            changed = self._attempt(conn, entries[pick][1]) or changed

    def _attempt(self, conn: Connection, action: Callable[[], bool]) -> bool:
        try:
            return action()
        except _Cancelled:
            return False
        except AuthRejected:
            self._ui.ok(self._t(strings.TITLE), self._t(strings.RELOGIN, name=self._label(conn)))
        except ConnectionLost as exc:
            _LOG.warning("%s: server lost (%s)", conn.id, type(exc).__name__)
            self._ui.ok(self._t(strings.SERVER_UNREACHABLE),
                        self._t(strings.UNREACHABLE_TEXT, address=conn.server_url))
        except Exception as exc:    # type and status only: a URL may carry a secret
            _LOG.error("%s: %s %s", conn.id, type(exc).__name__,
                       getattr(exc, "status", ""))
            self._ui.ok(self._t(strings.SETUP_FAILED), self._t(strings.SETUP_FAILED_TEXT))
        return False

    def _bare_api(self, conn: Connection) -> MediaServer:
        return self._make_api(self._make_client(conn.server_url, conn.verify_tls,
                                                self._device_of(conn)), None)

    def _remember(self, conn: Connection) -> bool:
        if self._secrets.password(conn.id):
            self._secrets.set_password(conn.id, None)
            return True
        if not self._ui.yesno(self._t(strings.REMEMBER_HEADING),
                              self._t(strings.REMEMBER_TEXT), default_yes=True):
            return False
        user_name = conn.user_name or self._user_name_of(conn)
        if not user_name:       # a Quick Connect connection whose name was never read
            user_name = self._ui.input(self._t(strings.USER_NAME)).strip()
            if not user_name:
                return False
        password = self._ui.input(self._t(strings.PASSWORD), hidden=True)
        if not password:
            return False
        try:
            user_id, token = self._bare_api(conn).authenticate(user_name, password)
        except AuthRejected:
            self._ui.ok(self._t(strings.SIGN_IN_FAILED), self._t(strings.SIGN_IN_FAILED_TEXT))
            return False
        if user_id != conn.user_id:
            self._ui.ok(self._t(strings.TITLE), self._t(strings.OTHER_USER_SIGNED_IN))
            return False
        if not conn.user_name:
            self._mapping.save_connection(replace(conn, user_name=user_name))
        self._secrets.set_token(conn.id, token)
        self._secrets.set_password(conn.id, password)
        self._signed_in(conn.id)
        return True

    def _user_name_of(self, conn: Connection) -> str:
        try:
            return self.api_for(conn.id).user_name()
        except Exception as exc:    # the name is asked for instead
            _LOG.info("user name not read: %s", type(exc).__name__)
            return ""

    def _logout(self, conn: Connection, device_id: str, user_id: str, token: str) -> None:
        """Ends a token we will not keep. Best effort, with a short timeout."""
        try:
            self._make_api(self._make_client(conn.server_url, conn.verify_tls, device_id,
                                             token), user_id).logout(timeout=LOGOUT_TIMEOUT)
        except Exception as exc:
            _LOG.info("logout of %s failed: %s", conn.id, type(exc).__name__)

    def _verify(self, conn: Connection) -> bool:
        if conn.verify_tls:
            if not self._ui.yesno(self._t(strings.CERT_HEADING), self._t(strings.CERT_TEXT)):
                return False
        else:
            try:
                self._check(self._make_client(conn.server_url, True, self._device_of(conn)))
            except CertificateRejected:
                self._ui.ok(self._t(strings.CERT_HEADING), self._t(strings.CERT_STILL_REJECTED))
                return False
        self._mapping.save_connection(replace(conn, verify_tls=not conn.verify_tls))
        return True

    def _sign_in_again(self, conn: Connection) -> bool:
        server = _Server(conn.server_url, conn.verify_tls, conn.server_id, conn.server_name)
        old_token = self._secrets.token(conn.id)
        # conn's own device id only for conn's own user name; never another connection's
        user_id, user_name, token, password, device_id = self._sign_in(
            server, uuid.uuid4().hex, only=conn)
        if user_id != conn.user_id:
            self._logout(conn, device_id, user_id, token)
            self._ui.ok(self._t(strings.TITLE), self._t(strings.OTHER_USER_SIGNED_IN))
            return False
        self._mapping.save_connection(replace(conn, device_id=device_id,
                                              user_name=conn.user_name or user_name))
        self._secrets.set_token(conn.id, token)
        self._secrets.set_password(conn.id, password)
        self._signed_in(conn.id)
        if old_token and device_id != conn.device_id:
            self._logout(conn, conn.device_id or self.device_id(), conn.user_id, old_token)
        return True

    def remove(self, connection_id: str) -> bool:
        """Asks, marks the connection leaving, signs it out and forgets its token and
        password at once: the service may not run with sync on for a long time. The
        service removes its rows in Kodi and its mapping (store writes stay there). A
        setup that adds it again stores new secrets."""
        conn = self._connection(connection_id)
        if not self._ui.yesno(self._t(strings.REMOVE_HEADING),
                              self._t(strings.REMOVE_TEXT, name=self._label(conn))):
            return False
        leaving = self.leaving()
        if conn.id not in leaving:
            self._mapping.meta_set(LEAVING_KEY, ",".join(leaving + [conn.id]))
        _LOG.info("connection %s marked leaving", conn.id)
        token = self._secrets.token(conn.id)
        if token:
            self._logout(conn, self._device_of(conn), conn.user_id, token)
        try:
            self._secrets.forget(conn.id)
        except OSError as exc:      # the service forgets them when it removes the connection
            _LOG.warning("secrets of %s not forgotten: %s", conn.id, exc)
        self._outages.pop(conn.id, None)
        return True

    # step 1-3: server

    def _pick_server(self, device_id: str) -> Optional[_Server]:
        found = self._found(device_id)
        while True:
            address = self._choose_address(found)
            for url in urls_for(address):
                self._address = url
                try:
                    return self._checked(url, device_id)
                except _Unverified as exc:      # its certificate was accepted: no http
                    _LOG.info("%s does not answer: %s", url, exc)
                    break
                except ConnectionLost as exc:   # not a certificate error: that asks
                    _LOG.info("%s does not answer: %s", url, type(exc).__name__)
            self._ui.ok(self._t(strings.SERVER_UNREACHABLE),
                        self._t(strings.UNREACHABLE_TEXT, address=address))

    def _found(self, device_id: str) -> List[Tuple[str, str, bool]]:
        """(address, label, too old) per server in the LAN. The servers are checked at the
        same time; one without an answer by FOUND_DEADLINE is listed by its name."""
        found = self._discover()
        servers = [(address, name or address, False) for _, name, address in found]

        def check(i: int, name: str, address: str) -> None:
            try:
                _, name, version = self._check(self._make_client(address, True, device_id))
                servers[i] = (address, self._t(strings.SERVER_LABEL, name=name,
                                               version=version), False)
            except ServerTooOld as exc:
                servers[i] = (address, self._t(strings.TOO_OLD_LABEL, label=self._t(
                    strings.SERVER_LABEL, name=exc.server_name or name, version=exc.version)),
                    True)
            except Exception as exc:    # e.g. unreachable: the check after the choice tells
                _LOG.debug("found server not checked: %s", type(exc).__name__)

        threads = [threading.Thread(target=check, args=(i, name, address), daemon=True)
                   for i, (_, name, address) in enumerate(found)]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + FOUND_DEADLINE
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        return list(servers)

    def _choose_address(self, found: List[Tuple[str, str, bool]]) -> str:
        if found:
            options = [label for _, label, _ in found] + [self._t(strings.ENTER_ADDRESS)]
            disabled = [i for i, (_, _, old) in enumerate(found) if old]
            usable = [i for i in range(len(found)) if i not in disabled]
            pick = self._ui.select(self._t(strings.SERVER_HEADING), options,
                                   preselect=usable[0] if len(usable) == 1 else -1,
                                   disabled=disabled)
            if pick < 0:
                raise _Cancelled()
            if pick < len(found):
                return found[pick][0]
        # empty: an address without a scheme tries https first
        address = self._ui.input(self._t(strings.ADDRESS_HEADING),
                                 "").strip().rstrip("/")
        if address in ("", "http:", "http://", "https:", "https://"):
            raise _Cancelled()
        return address

    def _checked(self, url: str, device_id: str) -> Optional[_Server]:
        verify = True
        try:
            try:
                server_id, name, _ = self._check(self._make_client(url, True, device_id))
            except CertificateRejected:
                if not self._ui.yesno(self._t(strings.CERT_HEADING), self._t(strings.CERT_TEXT)):
                    raise _Cancelled()
                verify = False
                try:
                    server_id, name, _ = self._check(self._make_client(url, False, device_id))
                except ConnectionLost as exc:
                    raise _Unverified(type(exc).__name__) from exc
        except ServerTooOld as exc:
            self._ui.ok(self._t(strings.TOO_OLD_HEADING),
                        self._t(strings.TOO_OLD_TEXT, name=exc.server_name or url,
                                version=exc.version))
            raise _Cancelled()
        return _Server(url, verify, server_id, name)

    # step 4-6: sign-in

    def _sign_in(self, server: _Server, device_id: str, only: Optional[Connection] = None
                 ) -> Tuple[str, str, str, Optional[str], str]:
        """(user id, user name, token, password to keep, device id the token is for). A
        user set up before signs in with the device id stored for them; a device id is
        never reused for another user id. ``only``: no other connection's device id is
        used, just this one's, and only for its own user name."""
        def bare(device: str) -> MediaServer:
            return self._make_api(self._make_client(server.url, server.verify_tls, device),
                                  None)

        api = bare(device_id)
        if api.quick_connect_enabled():
            methods = [self._t(strings.QUICK_CONNECT), self._t(strings.USER_PASSWORD)]
            pick = self._ui.select(self._t(strings.SIGN_IN_HEADING), methods, preselect=0)
            if pick < 0:
                raise _Cancelled()
            if pick == 0:
                user_id, token = self._quick_connect(api)
                return user_id, "", token, None, device_id
        while True:
            user = self._user(api)
            password = self._ui.input(self._t(strings.PASSWORD), hidden=True)
            if only is None:
                known = self._known(server.server_id, user_name=user)
            else:
                known = only if user.casefold() == only.user_name.casefold() else None
            device = (known.device_id if known else "") or device_id
            try:
                user_id, token = (bare(device) if device != device_id else api).authenticate(
                    user, password)
                if known is not None and known.user_id != user_id and device != device_id:
                    # same name, another user (made again): sign in with an own device id
                    device = device_id
                    user_id, token = api.authenticate(user, password)
            except AuthRejected:
                self._ui.ok(self._t(strings.SIGN_IN_FAILED), self._t(strings.SIGN_IN_FAILED_TEXT))
                continue
            keep = None
            if password and self._ui.yesno(self._t(strings.REMEMBER_HEADING),
                                           self._t(strings.REMEMBER_TEXT), default_yes=True):
                keep = password
            return user_id, user, token, keep, device

    def _user(self, api: MediaServer) -> str:
        users = [u for u in api.public_users() if u]
        if users:
            options = users + [self._t(strings.OTHER_USER)]
            pick = self._ui.select(self._t(strings.USER_HEADING), options, preselect=-1)
            if pick < 0:
                raise _Cancelled()
            if pick < len(users):
                return users[pick]
        user = self._ui.input(self._t(strings.USER_NAME), "").strip()
        if not user:
            raise _Cancelled()
        return user

    def _quick_connect(self, api: MediaServer) -> Tuple[str, str]:
        secret, code = api.quick_connect_start()
        text = self._t(strings.QUICK_CONNECT_CODE, code=code)
        self._ui.wait_open(self._t(strings.QUICK_CONNECT), text)
        waited = 0.0
        try:
            while waited < QUICK_CONNECT_LIMIT:
                if self._ui.wait_update(int(waited * 100 / QUICK_CONNECT_LIMIT), text):
                    raise _Cancelled()
                if self._clock.wait(QUICK_CONNECT_POLL):
                    raise _Cancelled()
                waited += QUICK_CONNECT_POLL
                if api.quick_connect_state(secret):
                    return api.quick_connect_finish(secret)
        finally:
            self._ui.wait_close()
        self._ui.ok(self._t(strings.QUICK_CONNECT), self._t(strings.QUICK_CONNECT_EXPIRED))
        raise _Cancelled()

    # step 8: libraries

    def libraries(self, conn: Connection) -> bool:
        """The library dialog for a stored connection. True when a choice changed."""
        def run() -> bool:
            ignore = set(self.leaving())
            choices, names = self._library_dialog(conn, self.api_for(conn.id), ignore)
            return self._save_choices(conn, choices, names, ignore)
        return self._attempt(conn, run)

    def _library_dialog(self, conn: Connection, api: MediaServer,
                        ignore: Set[str] = frozenset()
                        ) -> Tuple[List[LibraryChoice], Dict[str, str]]:
        """Asks, stores nothing. ``ignore``: connections on their way out, which hold no
        library back. Returns the choices and the library names."""
        libraries = [lib for lib in api.libraries() if lib.collection_type not in HIDDEN_TYPES]
        held = [c for c in self._mapping.choices() if c.connection_id not in ignore]
        others = [c for c in self._mapping.connections()
                  if c.id != conn.id and c.id not in ignore]
        names = {c.id: self._label(c) for c in others}
        # design 8: a further connection to the same server starts with everything off
        further = any(c.server_id == conn.server_id for c in others)
        mine = {c.library_id: c.mode for c in held if c.connection_id == conn.id}
        music_on = self._music_on()
        modes: Dict[str, Mode] = {}
        locked: Dict[str, str] = {}
        unsupported: Set[str] = set()
        for lib in libraries:
            other = blocked_by(held, conn.server_id, lib.id, conn.id)
            if other is not None:
                locked[lib.id] = names.get(other, other)
            elif _syncable(lib, music_on):
                modes[lib.id] = mine.get(lib.id, Mode.OFF if further else Mode.SYNC)
            elif lib.collection_type == "music" and mine.get(lib.id) is Mode.SYNC:
                modes[lib.id] = Mode.SYNC       # stored so: shown as it is, never rewritten
            elif lib.collection_type in BROWSE_TYPES:
                modes[lib.id] = Mode.BROWSE if mine.get(lib.id) is Mode.BROWSE else Mode.OFF
            else:
                unsupported.add(lib.id)
                modes[lib.id] = Mode.OFF
        pick = -1
        while True:
            options = [self._t(strings.DONE)] + [
                self._library_label(lib, modes, locked, unsupported) for lib in libraries]
            disabled = [i + 1 for i, lib in enumerate(libraries)
                        if lib.id in locked or lib.id in unsupported]
            on = [i + 1 for i, lib in enumerate(libraries)
                  if modes.get(lib.id, Mode.OFF) is not Mode.OFF]
            pick = self._ui.select(self._t(strings.LIBRARIES_HEADING), options,
                                   preselect=max(pick, 0), disabled=disabled, marked=on)
            if pick <= 0:          # done, or back: keep what is shown
                break
            lib = libraries[pick - 1]
            modes[lib.id] = _next_mode(modes[lib.id], _syncable(lib, music_on))
        return ([LibraryChoice(conn.server_id, lib.id, conn.id, modes[lib.id])
                 for lib in libraries if lib.id in modes],
                {lib.id: lib.name for lib in libraries})

    def _library_label(self, lib: Library, modes: Dict[str, Mode],
                       locked: Dict[str, str], unsupported: Set[str]) -> str:
        if lib.id in unsupported:
            return self._t(strings.LIB_UNSUPPORTED, name=lib.name)
        if lib.id in locked:
            mode = self._t(strings.LIB_HELD, connection=locked[lib.id])
        else:
            mode = self._t(_MODE_TEXT[modes[lib.id]])
            if lib.collection_type not in SYNCED_TYPES:     # homevideos, mixed: never Sync
                mode = self._t(strings.LIB_BROWSE_ONLY, mode=mode)
        return self._t(strings.LIBRARY_LABEL, name=lib.name, mode=mode)

    def _save_choices(self, conn: Connection, choices: List[LibraryChoice],
                      names: Dict[str, str], ignore: Set[str]) -> bool:
        """True when a choice changed. A library another connection took since the dialog
        stays with it (it holds the row; ours is off) and is announced."""
        before = set(self._mapping.choices())
        taken = {(c.server_id, c.library_id) for c in choices if c.mode is not Mode.OFF}
        for held in before:
            if (held.connection_id in ignore and held.mode is not Mode.OFF
                    and (held.server_id, held.library_id) in taken):
                # lets this connection take the library; the service removes the rest
                self._mapping.set_choice(LibraryChoice(held.server_id, held.library_id,
                                                       held.connection_id, Mode.OFF))
        lost: List[str] = []
        for choice in choices:
            try:
                self._mapping.set_choice(choice)
            except ValueError:
                if choice.mode is Mode.OFF:     # left off: nothing was asked of the library
                    continue
                other = blocked_by(self._mapping.choices(), choice.server_id,
                                   choice.library_id, conn.id)
                lost.append(self._t(strings.LIB_TAKEN,
                                    name=names.get(choice.library_id, choice.library_id),
                                    connection=self._holder_label(other) if other else "?"))
        if lost:
            self._ui.ok(self._t(strings.LIBRARIES_HEADING), "\n".join(lost))
        return set(self._mapping.choices()) != before

    def _holder_label(self, connection_id: str) -> str:
        try:
            return self._label(self._connection(connection_id))
        except KeyError:
            return connection_id

    # step 9: other library add-ons

    def _foreign_hint(self) -> None:
        if self._mapping.meta_get(FOREIGN_HINT_KEY):
            return
        names = [self._t(sid) for addon_id, sid in FOREIGN_ADDONS if self._has_addon(addon_id)]
        if not names:
            return
        self._ui.ok(self._t(strings.FOREIGN_HEADING),
                    self._t(strings.FOREIGN_TEXT, addons=names[0]))
        self._mapping.meta_set(FOREIGN_HINT_KEY, "1")
