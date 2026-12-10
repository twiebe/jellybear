import inspect
from dataclasses import replace
from typing import Dict, List, Optional

import pytest

from fakes import FakeClock, FakeUi
from po import lookup
from jellybear import log, strings
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.adapters.secrets.file_secrets import FileSecrets
from jellybear.app.connection_service import (BACKOFF_MINUTES, KNOWN_KEY, LEAVING_KEY,
                                              REJECTED_KEY, ConnectionService,
                                              remember_connections)
from jellybear.domain.errors import (AuthRejected, CertificateRejected, ConnectionLost,
                                     ServerRefused, ServerTooOld)
from jellybear.domain.model import Connection, Library, LibraryChoice, Mode

DE = lookup("de_de")
NEW = "http://new:8096"
OLD = "http://old:8096"
SELF_SIGNED = "https://self:8920"
TRUSTED = "https://good:8920"


class Client:
    def __init__(self, url, verify, device_id, token):
        self.url, self.verify, self.device_id, self.token = url, verify, device_id, token


class Server:
    """The login side of Jellyfin. ``logins`` maps user -> password; a list of answers in
    ``auth_answers`` overrides it in order (an exception raises)."""

    def __init__(self) -> None:
        self.users: List[str] = []
        self.logins: Dict[str, str] = {"anna": "pw"}
        self.auth_answers: List[object] = []
        self.auth_calls: List[tuple] = []
        self.auth_devices: List[str] = []       # device id of each sign-in, QC included
        self.qc_enabled = False
        self.qc_states: List[bool] = []
        self.qc_polls = 0
        self.libs = [Library("m", "Filme", "movies"), Library("t", "Serien", "tvshows"),
                     Library("u", "Bücher", "books")]
        self.apis: List[tuple] = []
        self.libraries_error: Optional[Exception] = None
        self.qc_finish_error: Optional[Exception] = None
        self.me_name = "qc-user"
        self.me_error: Optional[Exception] = None
        self.logouts: List[tuple] = []          # (device id, token) of each logout
        self.logout_timeouts: list = []
        self.logout_error: Optional[Exception] = None

    def api(self, client, user_id):
        self.apis.append((client, user_id))
        return _Api(self, client, user_id)


class _Api:
    def __init__(self, server, client, user_id):
        self.s, self.client, self.user_id = server, client, user_id

    def public_users(self):
        return list(self.s.users)

    def authenticate(self, user, password):
        self.s.auth_calls.append((user, password, self.client.url))
        self.s.auth_devices.append(self.client.device_id)
        if self.s.auth_answers:
            answer = self.s.auth_answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
        elif self.s.logins.get(user) != password:
            raise AuthRejected("401")
        return "uid-" + user, "tok-" + user

    def logout(self, timeout=None):
        self.s.logouts.append((self.client.device_id, self.client.token))
        self.s.logout_timeouts.append(timeout)
        if self.s.logout_error:
            raise self.s.logout_error

    def quick_connect_enabled(self):
        return self.s.qc_enabled

    def quick_connect_start(self):
        return "secret", "123456"

    def quick_connect_state(self, secret):
        self.s.qc_polls += 1
        return self.s.qc_states.pop(0) if self.s.qc_states else False

    def user_name(self):
        assert self.user_id and self.client.token, "needs a signed-in api"
        if self.s.me_error:
            raise self.s.me_error
        return self.s.me_name

    def quick_connect_finish(self, secret):
        if self.s.qc_finish_error:
            raise self.s.qc_finish_error
        self.s.auth_devices.append(self.client.device_id)
        return "uid-qc", "tok-qc"

    def libraries(self):
        assert self.user_id and self.client.token, "libraries need a signed-in api"
        if self.s.libraries_error:
            raise self.s.libraries_error
        return list(self.s.libs)


INFO = {NEW: ("srv-new", "Wohnzimmer", "12.0.1"), OLD: ("srv-old", "Altserver", "10.11.11"),
        SELF_SIGNED: ("srv-self", "Keller", "12.0.0"), TRUSTED: ("srv-good", "Büro", "12.0.2")}


class Env:
    def __init__(self, tmp_path, found=(), onboarding=None):
        self.mapping = SqliteMappingStore(":memory:")
        self.secrets = FileSecrets(str(tmp_path / "secrets.json"))
        self.ui = FakeUi()
        self.clock = FakeClock()
        self.server = Server()
        self.clients: List[Client] = []
        self.checks: List[tuple] = []
        self.found = list(found)
        self.addons: set = set()
        self.unreachable: set = set()
        self.svc = ConnectionService(
            self.mapping, self.secrets, self.ui, self.make_client, self.server.api, self.clock,
            check=self.check, discover=lambda: list(self.found),
            has_addon=lambda a: a in self.addons, text=DE,
            offer_move=lambda: self.offers.append(len(self.ui.calls)),
            onboarding=onboarding, music_on=lambda: self.music_on)
        self.music_on = True
        self.offers: List[int] = []     # len(ui.calls) at each offer

    def make_client(self, url, verify, device_id, token=None):
        client = Client(url, verify, device_id, token)
        self.clients.append(client)
        return client

    def check(self, client):
        self.checks.append((client.url, client.verify))
        if client.url in self.unreachable:
            raise ConnectionLost("down")
        if client.url == SELF_SIGNED and client.verify:
            raise CertificateRejected("CERTIFICATE_VERIFY_FAILED")
        server_id, name, version = INFO[client.url]
        if version.startswith("10."):
            raise ServerTooOld(name, version)
        return server_id, name, version

    def address(self, url):
        """Script: enter an address (the server list only shows when servers were found)."""
        if self.found:
            self.ui.selects.append(DE(strings.ENTER_ADDRESS))
        self.ui.inputs.append(url)


def sign_in_with_password(env, url=NEW, user="anna", pw="pw"):
    env.address(url)
    env.ui.inputs.extend([user, pw])


def test_old_server_shows_message_and_no_login(tmp_path):
    env = Env(tmp_path)
    env.address(OLD)

    assert env.svc.setup() is None
    assert env.ui.of("ok") == [("ok", "Jellyfin 12 nötig",
                                "Altserver läuft mit Jellyfin 10.11.11. Jellybear braucht "
                                "Jellyfin 12 oder neuer. Bitte aktualisiere den Server und "
                                "verbinde dich dann erneut.")]
    assert env.server.auth_calls == [] and env.server.apis == []
    assert env.mapping.connections() == []


def test_found_servers_list_old_ones_greyed_out(tmp_path):
    env = Env(tmp_path, found=[("srv-new", "Wohnzimmer", NEW), ("srv-old", "Altserver", OLD)])
    env.ui.selects.append("Wohnzimmer")
    env.ui.inputs.extend(["anna", "pw"])

    conn = env.svc.setup()

    _, heading, options, preselect, disabled = env.ui.of("select")[0]
    assert heading == "Jellyfin-Server"
    assert options == ["Wohnzimmer (12.0.1)", "Altserver (10.11.11) – zu alt",
                       "Adresse eingeben …"]
    assert disabled == (1,)
    assert preselect == 0          # the only server that can be chosen
    assert conn.server_url == NEW and conn.server_name == "Wohnzimmer"


def test_no_server_found_asks_for_the_address(tmp_path):
    env = Env(tmp_path)
    env.unreachable.add("https://new:8096")
    env.ui.inputs.extend(["new:8096", "anna", "pw"])   # no scheme: https, then http

    conn = env.svc.setup()

    assert env.ui.of("select")[0][1] != "Jellyfin-Server"   # straight to the input
    assert env.ui.of("input")[0][1:3] == ("Adresse des Servers", "")    # no scheme given
    assert env.checks == [("https://new:8096", True), (NEW, True)]
    assert conn.server_url == NEW


def test_an_address_without_a_scheme_answering_on_https_keeps_it(tmp_path):
    env = Env(tmp_path)
    env.ui.inputs.extend([" good:8920/ ", "anna", "pw"])

    conn = env.svc.setup()

    assert env.checks == [(TRUSTED, True)]
    assert conn.server_url == TRUSTED


def test_a_certificate_error_on_https_asks_and_never_falls_back_to_http(tmp_path):
    env = Env(tmp_path)
    env.ui.inputs.extend(["self:8920", "anna", "pw"])
    env.ui.yesnos.append(False)                 # do not connect

    assert env.svc.setup() is None
    assert env.checks == [(SELF_SIGNED, True)]
    assert env.ui.of("yesno")[0][1] == DE(strings.CERT_HEADING)


def test_https_lost_after_the_certificate_was_accepted_does_not_fall_back(tmp_path):
    """The user agreed to an unverified https server: http is never tried behind it."""
    env = Env(tmp_path)
    real_check = env.check

    def check(client):
        if client.url == SELF_SIGNED and not client.verify:
            env.checks.append((client.url, client.verify))
            raise ConnectionLost("gone")
        return real_check(client)
    env.check = check
    env.svc._check = check
    env.ui.inputs.extend(["self:8920", NEW, "anna", "pw"])
    env.ui.yesnos.append(True)                  # connect anyway

    conn = env.svc.setup()

    assert env.checks[:2] == [(SELF_SIGNED, True), (SELF_SIGNED, False)]
    assert ("http://self:8920", True) not in env.checks
    assert env.ui.of("ok")[0][1:] == (
        "Server nicht erreichbar",
        "self:8920 antwortet nicht. Prüfe die Adresse und ob der Server läuft.")
    assert conn.server_url == NEW

def test_an_address_without_a_scheme_unreachable_both_ways_says_so(tmp_path):
    env = Env(tmp_path)
    env.unreachable.update({"https://typo:8096", "http://typo:8096"})
    env.ui.inputs.extend(["typo:8096", NEW, "anna", "pw"])

    conn = env.svc.setup()

    assert env.ui.of("ok")[0][1:] == (
        "Server nicht erreichbar",
        "typo:8096 antwortet nicht. Prüfe die Adresse und ob der Server läuft.")
    assert env.checks[:2] == [("https://typo:8096", True), ("http://typo:8096", True)]
    assert conn.server_url == NEW


def test_unreachable_address_says_so_and_asks_again(tmp_path):
    env = Env(tmp_path)
    env.unreachable.add("http://typo:8096")
    env.ui.inputs.extend(["http://typo:8096/", NEW, "anna", "pw"])

    conn = env.svc.setup()

    assert env.ui.of("ok")[0][1] == "Server nicht erreichbar"
    assert env.checks[0] == ("http://typo:8096", True)      # a given scheme stays
    assert conn.server_url == NEW


def test_certificate_prompt_sets_verify_off_for_this_connection_only(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env, SELF_SIGNED)
    env.ui.yesnos.append(True)                 # connect anyway

    conn = env.svc.setup()

    question = env.ui.of("yesno")[0]
    assert question[2] == ("Das Zertifikat des Servers ist nicht vertrauenswürdig "
                           "(selbst signiert?). Trotzdem verbinden?")
    assert env.checks == [(SELF_SIGNED, True), (SELF_SIGNED, False)]
    assert conn.verify_tls is False
    assert env.mapping.connections()[0].verify_tls is False
    assert all(not c.verify for c in env.clients[1:])     # login and api skip it too

    # the next connection checks certificates again
    env.checks.clear()
    sign_in_with_password(env, TRUSTED)
    env.ui.yesnos.append(True)                  # remember
    second = env.svc.setup()
    assert env.checks == [(TRUSTED, True)]
    assert second.verify_tls is True
    assert {c.server_url: c.verify_tls for c in env.mapping.connections()} == {
        SELF_SIGNED: False, TRUSTED: True}


def test_certificate_declined_stops_setup(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env, SELF_SIGNED)
    env.ui.yesnos.append(False)

    assert env.svc.setup() is None
    assert env.server.auth_calls == [] and env.mapping.connections() == []


def test_quick_connect_polls_until_authenticated_or_cancel(tmp_path):
    env = Env(tmp_path)
    env.server.qc_enabled = True
    env.server.qc_states = [False, False, True]
    env.address(NEW)
    env.ui.selects.append(0)                    # sign in with: Quick Connect

    conn = env.svc.setup()

    method = env.ui.of("select")[0]
    assert method[2] == ["Quick Connect", "Benutzername und Passwort"] and method[3] == 0
    assert env.ui.of("wait_open")[0][2] == ("Gib diesen Code in Jellyfin unter "
                                            "„Quick Connect“ ein: 123456")
    assert env.server.qc_polls == 3
    assert env.clock.waits == [2, 2, 2]
    assert env.ui.of("wait_close")
    assert conn.user_id == "uid-qc" and conn.user_name == "qc-user"
    assert env.mapping.connections()[0].user_name == "qc-user"
    assert env.secrets.token(conn.id) == "tok-qc"

    # cancelled: nothing stored
    env2 = Env(tmp_path / "b")
    env2.server.qc_enabled = True
    env2.ui.cancel_wait_after = 2
    env2.address(NEW)
    env2.ui.selects.append(0)
    assert env2.svc.setup() is None
    assert env2.server.qc_polls == 2
    assert env2.ui.of("wait_close")
    assert env2.mapping.connections() == []


def test_quick_connect_user_name_falls_back_to_empty(tmp_path):
    env = Env(tmp_path)
    env.server.qc_enabled = True
    env.server.qc_states = [True]
    env.server.me_error = ConnectionLost("gone")
    env.address(NEW)
    env.ui.selects.append(0)

    conn = env.svc.setup()

    assert conn.user_id == "uid-qc" and conn.user_name == ""


def test_quick_connect_gives_up_after_300_seconds(tmp_path):
    env = Env(tmp_path)
    env.server.qc_enabled = True
    env.address(NEW)
    env.ui.selects.append(0)

    assert env.svc.setup() is None
    assert env.server.qc_polls == 150 and sum(env.clock.waits) == 300
    assert env.ui.of("ok")[0][2] == "Der Code ist abgelaufen. Bitte versuche es noch einmal."


def test_without_quick_connect_no_method_question(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)

    env.svc.setup()

    assert all(c[2] != ["Quick Connect", "Benutzername und Passwort"]
               for c in env.ui.of("select"))


def test_public_users_can_be_picked(tmp_path):
    env = Env(tmp_path)
    env.server.users = ["anna", "ben"]
    env.address(NEW)
    env.ui.selects.append("anna")
    env.ui.inputs.append("pw")

    conn = env.svc.setup()

    users = [c for c in env.ui.of("select") if c[1] == "Benutzer"][0]
    assert users[2] == ["anna", "ben", "Anderer Benutzer …"]
    assert env.server.auth_calls == [("anna", "pw", NEW)]
    assert conn.user_name == "anna"
    assert env.ui.of("input")[-2][3] is True      # the password is typed hidden


def test_setup_remembers_the_connection_id_for_good(tmp_path):
    """M6: rows under our prefix of an id this file never knew are another profile's."""
    env = Env(tmp_path)
    old = Connection("c0", "srv-old", "http://old:8096", "Alt", "uid-x", "x", True, "dev0")
    env.mapping.save_connection(old)                # from before v0.2.1: no known key yet
    env.mapping.meta_set(LEAVING_KEY, "v01gone")
    sign_in_with_password(env)

    conn = env.svc.setup()

    assert env.mapping.meta_get(KNOWN_KEY).split(",") == ["c0", "v01gone", conn.id]
    env.mapping.remove_connection(conn.id)
    assert env.mapping.meta_get(KNOWN_KEY).split(",") == ["c0", "v01gone", conn.id]


def test_remember_connections_appends_once_and_seeds_only_a_missing_key(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "s", NEW, "W", "u", "a", True, "d"))
    remember_connections(env.mapping)
    assert env.mapping.meta_get(KNOWN_KEY) == "c1"
    remember_connections(env.mapping, ["c2", "c1"])
    assert env.mapping.meta_get(KNOWN_KEY) == "c1,c2"
    env.mapping.meta_set(KNOWN_KEY, "")             # seeded with nothing: stays so
    remember_connections(env.mapping)
    assert env.mapping.meta_get(KNOWN_KEY) == ""


def test_wrong_password_says_so_and_asks_again(tmp_path):
    env = Env(tmp_path)
    env.address(NEW)
    env.ui.inputs.extend(["anna", "wrong", "anna", "pw"])

    conn = env.svc.setup()

    assert env.ui.of("ok")[0][1:] == ("Anmeldung fehlgeschlagen",
                                      "Benutzername oder Passwort stimmt nicht.")
    assert conn is not None and env.secrets.token(conn.id) == "tok-anna"


def test_password_saved_by_default_yes(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)

    conn = env.svc.setup()

    remember = env.ui.of("yesno")[0]
    assert remember[1] == "Passwort merken"
    assert remember[2] == ("Meldet Jellybear wieder an, wenn der Server die Anmeldung beendet "
                           "hat. Das Passwort liegt unverschlüsselt in den Add-on-Daten.")
    assert remember[3] is True
    assert env.secrets.password(conn.id) == "pw"
    assert env.secrets.token(conn.id) == "tok-anna"
    assert env.mapping.connections() == [conn]

    env2 = Env(tmp_path / "b")
    sign_in_with_password(env2)
    env2.ui.yesnos.append(False)
    conn2 = env2.svc.setup()
    assert env2.secrets.password(conn2.id) is None
    assert env2.secrets.token(conn2.id) == "tok-anna"


def test_no_password_question_for_quick_connect(tmp_path):
    env = Env(tmp_path)
    env.server.qc_enabled = True
    env.server.qc_states = [True]
    env.address(NEW)
    env.ui.selects.append(0)

    conn = env.svc.setup()

    assert env.ui.of("yesno") == []
    assert env.secrets.password(conn.id) is None

    # nor for a user without a password
    env2 = Env(tmp_path / "b")
    env2.server.logins = {"kid": ""}
    sign_in_with_password(env2, user="kid", pw="")
    conn2 = env2.svc.setup()
    assert env2.ui.of("yesno") == []
    assert env2.secrets.password(conn2.id) is None and env2.secrets.token(conn2.id) == "tok-kid"


def test_connection_is_stored_with_its_own_device_id(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)
    conn = env.svc.setup()

    device_id = conn.device_id
    assert len(device_id) == 32 and int(device_id, 16) >= 0
    assert conn == Connection(conn.id, "srv-new", NEW, "Wohnzimmer", "uid-anna", "anna", True,
                              device_id)
    assert env.mapping.connections() == [conn]
    # sign-in and the signed-in api use it
    assert all(c.device_id == device_id for c in env.clients if c.token is not None)

    # signing in again as the same user keeps the connection and the device id
    sign_in_with_password(env)
    again = env.svc.setup()
    assert again.id == conn.id and again.device_id == device_id
    assert len(env.mapping.connections()) == 1


def test_libraries_default_to_movies_and_shows_and_can_be_toggled(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)

    conn = env.svc.setup()

    libs = [c for c in env.ui.of("select") if c[1] == "Bibliotheken"][0]
    assert libs[2] == ["Fertig", "Filme: Synchronisieren", "Serien: Synchronisieren",
                       "Bücher: kommt in einer späteren Version"]
    assert {(c.library_id, c.mode) for c in env.mapping.choices()} == {
        ("m", Mode.SYNC), ("t", Mode.SYNC), ("u", Mode.OFF)}
    assert all(c.connection_id == conn.id and c.server_id == "srv-new"
               for c in env.mapping.choices())

    env2 = Env(tmp_path / "b")
    sign_in_with_password(env2)
    env2.ui.selects.extend(["Serien", "Serien", "Fertig"])
    env2.svc.setup()
    shown = [c for c in env2.ui.of("select") if c[1] == "Bibliotheken"]
    assert shown[2][2][2] == "Serien: Aus"
    assert {(c.library_id, c.mode) for c in env2.mapping.choices()} == {
        ("m", Mode.SYNC), ("t", Mode.OFF), ("u", Mode.OFF)}


def test_setup_for_another_user_adds_a_second_connection(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("other", "srv-new", NEW, "Wohnzimmer", "uid-x", "x",
                                           True, "d"))
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "other", Mode.SYNC))
    sign_in_with_password(env)

    conn = env.svc.setup()

    assert [c.id for c in env.mapping.connections()] == ["other", conn.id]
    assert not env.mapping.meta_get(LEAVING_KEY)
    assert [c[1] for c in env.ui.of("yesno")] == ["Passwort merken"]   # no replace question
    # the other connection keeps its library; a further user of the server starts all off
    libs = [c for c in env.ui.of("select") if c[1] == "Bibliotheken"][0]
    assert libs[2][1:] == ["Filme: Schon über Wohnzimmer (x) gewählt", "Serien: Aus",
                           "Bücher: kommt in einer späteren Version"]
    assert LibraryChoice("srv-new", "m", "other", Mode.SYNC) in env.mapping.choices()


def test_two_connections_to_the_same_server_get_their_own_device_ids(tmp_path):
    env = Env(tmp_path)
    env.server.logins = {"anna": "pw", "ben": "pw"}
    sign_in_with_password(env)
    first = env.svc.setup()
    sign_in_with_password(env, user="ben")
    second = env.svc.setup()

    assert first.device_id != second.device_id
    assert all(len(d) == 32 and int(d, 16) >= 0 for d in (first.device_id, second.device_id))
    # each signed in with the device id it is stored with
    assert env.server.auth_devices == [first.device_id, second.device_id]
    assert {c.device_id: c.server_url for c in env.mapping.connections()} == {
        first.device_id: NEW, second.device_id: NEW}


def test_a_connection_set_up_again_keeps_its_device_id(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)
    first = env.svc.setup()
    sign_in_with_password(env)

    again = env.svc.setup()

    assert again.id == first.id and again.device_id == first.device_id
    # the new token is issued for that device id
    login = [c for c in env.clients if c.token is None][-1]
    assert login.device_id == first.device_id


def test_quick_connect_again_stores_the_device_id_of_the_new_token(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "Wohnzimmer", "uid-qc",
                                           "qc-user", True, "dev"))
    env.server.qc_enabled = True
    env.server.qc_states = [True]
    env.address(NEW)
    env.ui.selects.append(0)

    conn = env.svc.setup()

    assert conn.id == "c1"
    assert conn.device_id == env.server.auth_devices[-1] != "dev"
    assert env.mapping.connections()[0].device_id == conn.device_id


def test_password_again_without_stored_user_name_stores_the_new_device_id(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "Wohnzimmer", "uid-anna", "",
                                           True, "dev"))      # stored by QC, name not read
    sign_in_with_password(env)

    conn = env.svc.setup()

    assert conn.id == "c1"
    assert conn.device_id == env.server.auth_devices[-1] != "dev"


def test_a_stored_device_id_is_reused_only_for_the_same_user_id(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "Wohnzimmer", "uid-old",
                                           "Anna", True, "dev"))   # anna deleted and made again
    sign_in_with_password(env)

    conn = env.svc.setup()

    assert conn.id != "c1" and conn.user_id == "uid-anna"
    assert conn.device_id != "dev"
    # tried with the stored id, then signed in again with its own: the token is for that one
    assert env.server.auth_devices == ["dev", conn.device_id]
    assert len({c.device_id for c in env.mapping.connections()}) == 2


def test_a_known_user_without_stored_device_id_gets_a_fresh_one(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "Wohnzimmer", "uid-anna",
                                           "anna", True, ""))
    sign_in_with_password(env)

    conn = env.svc.setup()

    assert conn.id == "c1" and len(conn.device_id) == 32
    assert env.server.auth_devices == [conn.device_id]
    assert env.mapping.meta_get("device_id") is None     # nothing written before the questions


def test_a_connection_stored_without_device_id_falls_back_to_this_kodis(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "Wohnzimmer", "uid-anna",
                                           "anna", True, ""))
    env.secrets.set_token("c1", "t")

    api = env.svc.api_for("c1")

    assert api.client.device_id == env.mapping.meta_get("device_id")
    assert len(api.client.device_id) == 32


def test_adding_a_leaving_connection_again_keeps_it(tmp_path):
    from jellybear.domain.model import ItemRef, KodiRef, UserData
    env = Env(tmp_path)
    c1 = Connection("c1", "srv-new", NEW, "Wohnzimmer", "uid-anna", "anna", True, "dev")
    env.mapping.save_connection(c1)
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c1", Mode.SYNC))
    env.mapping.put_item(ItemRef("c1", "i1"), "m", KodiRef("movie", 7, 8, 9), "e",
                         UserData(False, 0, 0.0, None, False), kodi_db="video")
    env.mapping.meta_set(LEAVING_KEY, "c1")
    before = env.mapping.get_item(ItemRef("c1", "i1"))
    sign_in_with_password(env)

    conn = env.svc.setup()

    assert conn.id == "c1" and conn.device_id == "dev"
    assert env.mapping.meta_get(LEAVING_KEY) == ""
    assert env.mapping.connections() == [c1]
    assert env.mapping.get_item(ItemRef("c1", "i1")) == before
    assert LibraryChoice("srv-new", "m", "c1", Mode.SYNC) in env.mapping.choices()


def test_a_library_a_leaving_connection_holds_can_be_taken(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("old", "srv-new", NEW, "Wohnzimmer", "uid-x", "x",
                                           True, "d"))
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "old", Mode.SYNC))
    env.mapping.set_choice(LibraryChoice("srv-good", "z", "old", Mode.SYNC))
    env.mapping.meta_set(LEAVING_KEY, "old")
    sign_in_with_password(env)

    conn = env.svc.setup()

    libs = [c for c in env.ui.of("select") if c[1] == "Bibliotheken"][0]
    assert libs[2][1:] == ["Filme: Synchronisieren", "Serien: Synchronisieren",
                           "Bücher: kommt in einer späteren Version"]
    assert LibraryChoice("srv-new", "m", conn.id, Mode.SYNC) in env.mapping.choices()
    # what the new connection does not take stays as it was
    assert LibraryChoice("srv-good", "z", "old", Mode.SYNC) in env.mapping.choices()
    assert env.mapping.meta_get(LEAVING_KEY) == "old"


def two_users(env):
    """Srv (tester) and Srv (nopass), as the kodi-dev server has them."""
    for cid, user in (("c1", "tester"), ("c2", "nopass")):
        env.mapping.save_connection(Connection(cid, "srv-new", NEW, "Srv", "uid-" + user, user,
                                               True, "dev-" + cid))
        env.secrets.set_token(cid, "tok-" + cid)
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c2", Mode.SYNC))
    env.mapping.set_choice(LibraryChoice("srv-new", "t", "c2", Mode.OFF))


def test_manage_without_connection_runs_setup(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)

    assert env.svc.manage() is True

    assert env.ui.of("select")[0][1] == "Bibliotheken"      # no manage list first
    assert len(env.mapping.connections()) == 1

    # backed out of that setup: nothing stored, nothing to tell
    env2 = Env(tmp_path / "b")
    assert env2.svc.manage() is False
    assert env2.ui.of("input")[0][1] == "Adresse des Servers"
    assert env2.mapping.connections() == []


def test_manage_lists_connections_without_leaving_ones(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.save_connection(Connection("c3", "srv-good", TRUSTED, "Büro", "uid-y", "",
                                           True, "d"))

    assert env.svc.manage() is False

    (_, heading, options, _, _), = env.ui.of("select")
    assert heading == "Verbindungen verwalten"
    assert options == ["Srv (tester)", "Srv (nopass)", "Büro", "Verbindung hinzufügen"]

    env.mapping.meta_set(LEAVING_KEY, "c3,c1")
    env.ui.calls.clear()
    env.svc.manage()
    assert env.ui.of("select")[0][2] == ["Srv (nopass)", "Verbindung hinzufügen"]
    assert [c.id for c in env.svc.connections()] == ["c2"]


def test_manage_with_only_leaving_connections_runs_setup(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.meta_set(LEAVING_KEY, "c1,c2")

    assert env.svc.has_connection() is False
    env.svc.manage()
    assert env.ui.of("input")[0][1] == "Adresse des Servers"


def test_manage_adds_a_connection(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.ui.selects.append("Verbindung hinzufügen")
    sign_in_with_password(env)

    assert env.svc.manage() is True

    assert len(env.mapping.connections()) == 3
    # back in the list, which shows the new connection; back ends the dialog
    last = [c for c in env.ui.of("select") if c[1] == "Verbindungen verwalten"][-1]
    assert last[2] == ["Srv (tester)", "Srv (nopass)", "Wohnzimmer (anna)",
                       "Verbindung hinzufügen"]


def test_remove_asks_first_and_marks_leaving(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    choices = env.mapping.choices()
    env.ui.selects.extend(["Srv (nopass)", "Verbindung entfernen"])
    env.ui.yesnos.append(True)

    assert env.svc.manage() is True

    menu = env.ui.of("select")[1]
    assert menu[1] == "Srv (nopass)" and menu[2][-1] == "Verbindung entfernen"
    (_, heading, text, default_yes), = env.ui.of("yesno")
    assert heading == "Verbindung entfernen"
    assert text == ("Srv (nopass) wird entfernt. Ihre Titel verschwinden aus Kodi, und "
                    "Jellybear meldet sich am Server ab. Fortfahren?")
    assert default_yes is False
    assert env.mapping.meta_get(LEAVING_KEY) == "c2"
    # R8: its choices stay; the service removes rows and the mapping
    assert env.mapping.choices() == choices
    # signed out and forgotten at once, also while the service cannot remove the rows
    assert env.server.logouts == [("dev-c2", "tok-c2")]
    assert env.secrets.token("c2") is None and env.secrets.token("c1") == "tok-c1"
    assert [c.id for c in env.mapping.connections()] == ["c1", "c2"]
    # the list after the removal no longer shows it
    assert env.ui.of("select")[-1][2] == ["Srv (tester)", "Verbindung hinzufügen"]

    # a second removal appends
    env.ui.yesnos.append(True)
    assert env.svc.remove("c1") is True
    assert env.mapping.meta_get(LEAVING_KEY) == "c2,c1"


def test_remove_signs_out_quickly_and_forgets_even_when_the_server_is_gone(tmp_path):
    from jellybear.app.connection_service import LOGOUT_TIMEOUT
    env = Env(tmp_path)
    two_users(env)
    env.secrets.set_password("c2", "pw")
    env.server.logout_error = ConnectionLost("down")
    env.ui.yesnos.append(True)

    assert env.svc.remove("c2") is True

    assert env.server.logout_timeouts == [LOGOUT_TIMEOUT]
    assert LOGOUT_TIMEOUT[1] <= 5
    assert env.secrets.token("c2") is None and env.secrets.password("c2") is None
    assert env.mapping.meta_get(LEAVING_KEY) == "c2"


def test_remove_survives_a_secrets_file_that_cannot_be_written(tmp_path, monkeypatch):
    env = Env(tmp_path)
    two_users(env)

    def broken(cid):
        raise OSError("read-only")
    monkeypatch.setattr(env.secrets, "forget", broken)
    env.ui.yesnos.append(True)

    assert env.svc.remove("c2") is True         # the service forgets them later
    assert env.mapping.meta_get(LEAVING_KEY) == "c2"
    assert env.secrets.token("c2") == "tok-c2"


def test_a_leaving_connection_is_not_renewed_nor_announced(tmp_path):
    # the service may meet a 401 of the token remove() ended before it sees the key
    env = Env(tmp_path)
    stored(env)
    env.mapping.meta_set(LEAVING_KEY, "c1")

    assert env.svc.renew("c1") is False
    assert env.server.auth_calls == [] and env.ui.of("notify") == []


def test_remove_declined_changes_nothing(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    choices = env.mapping.choices()
    env.ui.yesnos.append(False)

    assert env.svc.remove("c2") is False

    assert not env.mapping.meta_get(LEAVING_KEY)
    assert env.mapping.choices() == choices
    assert len(env.svc.connections()) == 2
    assert env.server.logouts == [] and env.secrets.token("c2") == "tok-c2"

    # backing out of the connection menu does nothing either
    env.ui.selects.extend(["Srv (nopass)", None])
    assert env.svc.manage() is False
    assert not env.mapping.meta_get(LEAVING_KEY)


def test_found_servers_are_checked_in_parallel(tmp_path):
    import threading
    servers = {"http://a:8096": ("a", "A", "12.0.1"), "http://b:8096": ("b", "B", "12.0.1"),
               "http://c:8096": ("c", "C", "12.0.1")}
    barrier = threading.Barrier(3, timeout=2)
    env = Env(tmp_path, found=[(sid, name, url) for url, (sid, name, _) in servers.items()])

    def check(client):
        barrier.wait()          # passes only when all three checks run at the same time
        return servers[client.url]
    env.svc._check = check

    assert env.svc.setup() is None          # back in the server list

    assert env.ui.of("select")[0][2] == ["A (12.0.1)", "B (12.0.1)", "C (12.0.1)",
                                         "Adresse eingeben …"]


def test_found_servers_without_answer_by_the_deadline_are_listed_by_name(tmp_path, monkeypatch):
    import threading
    from jellybear.app import connection_service
    monkeypatch.setattr(connection_service, "FOUND_DEADLINE", 0.2)
    release = threading.Event()
    env = Env(tmp_path, found=[("a", "Langsam", "http://a:8096"), ("srv-new", "W", NEW)])

    def check(client):
        if client.url == "http://a:8096":
            release.wait(5)
        return INFO[NEW]
    env.svc._check = check
    try:
        env.svc.setup()
    finally:
        release.set()

    assert env.ui.of("select")[0][2] == ["Langsam", "Wohnzimmer (12.0.1)", "Adresse eingeben …"]


def test_setting_up_the_same_server_and_user_again_replaces_nothing(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)
    first = env.svc.setup()
    sign_in_with_password(env)

    again = env.svc.setup()

    assert again.id == first.id
    assert [c[1] for c in env.ui.of("yesno")] == ["Passwort merken", "Passwort merken"]
    assert not env.mapping.meta_get(LEAVING_KEY)


def test_foreign_addon_hint_once(tmp_path):
    env = Env(tmp_path)
    env.addons = {"plugin.video.plexkodiconnect"}
    sign_in_with_password(env)
    env.svc.setup()

    hints = env.ui.of("ok")
    assert len(hints) == 1
    assert "PlexKodiConnect" in hints[0][2]
    assert "löscht auch Jellybear-Titel" in hints[0][2]
    assert env.mapping.meta_get("hint.foreign_shown") == "1"

    sign_in_with_password(env)
    env.svc.setup()
    assert len(env.ui.of("ok")) == 1

    env2 = Env(tmp_path / "b")
    sign_in_with_password(env2)
    env2.svc.setup()
    assert env2.ui.of("ok") == [] and env2.mapping.meta_get("hint.foreign_shown") is None


def test_foreign_hint_names_plexkodiconnect(tmp_path):
    env = Env(tmp_path)
    env.addons = {"plugin.video.plexkodiconnect"}
    sign_in_with_password(env)
    env.svc.setup()
    assert "PlexKodiConnect" in env.ui.of("ok")[0][2]


def stored(env, password: Optional[str] = "pw") -> Connection:
    conn = Connection("c1", "srv-new", NEW, "Wohnzimmer", "uid-anna", "anna", True, "dev")
    env.mapping.save_connection(conn)
    env.secrets.set_token("c1", "old-token")
    env.secrets.set_password("c1", password)
    return conn


def test_api_for_signs_in_with_the_stored_token(tmp_path):
    env = Env(tmp_path)
    stored(env)

    api = env.svc.api_for("c1")

    assert api.user_id == "uid-anna"
    c = api.client
    assert (c.url, c.verify, c.device_id, c.token) == (NEW, True, "dev", "old-token")
    with pytest.raises(KeyError):
        env.svc.api_for("nope")


def test_renew_sends_a_rejected_password_once_and_never_again(tmp_path):
    env = Env(tmp_path)
    stored(env)
    env.server.logins = {"anna": "changed"}     # the saved password no longer works

    assert env.svc.renew("c1") is False
    assert len(env.server.auth_calls) == 1
    assert env.server.auth_calls[0][:2] == ("anna", "pw")
    assert env.clients[-1].token is None        # a fresh client without the dead token
    assert env.secrets.password("c1") is None   # the rejected password is gone
    assert env.ui.of("notify") == [("notify", "Wohnzimmer (anna): bitte neu anmelden")]

    for _ in range(3):
        env.clock.advance(24 * 3600)
        assert env.svc.renew("c1") is False
    assert len(env.server.auth_calls) == 1
    assert len(env.ui.of("notify")) == 1        # one notice for the outage

    # after a restart: a new service, same secrets
    env.svc = ConnectionService(
        env.mapping, env.secrets, env.ui, env.make_client, env.server.api, env.clock,
        check=env.check, discover=lambda: [], has_addon=lambda a: False, text=DE)
    assert env.svc.renew("c1") is False
    assert len(env.server.auth_calls) == 1

    # a new sign-in through setup ends the outage
    env.secrets.set_token("c1", "tok-new")
    assert env.svc.renew("c1") is True


def test_renew_keeps_a_password_that_was_changed_meanwhile(tmp_path, caplog):
    env = Env(tmp_path)
    stored(env)
    env.server.logins = {"anna": "changed"}
    api_auth = env.server.api

    def api(client, user_id):
        env.secrets.set_password("c1", "newer")     # setup writes while we sign in
        return api_auth(client, user_id)
    env.svc = ConnectionService(
        env.mapping, env.secrets, env.ui, env.make_client, api, env.clock,
        check=env.check, discover=lambda: [], has_addon=lambda a: False, text=DE)

    logger = log.get("app.connection")      # does not propagate: hook the capture in
    logger.addHandler(caplog.handler)
    try:
        assert env.svc.renew("c1") is False
    finally:
        logger.removeHandler(caplog.handler)
    assert env.secrets.password("c1") == "newer"
    lines = [r.getMessage() for r in caplog.records]
    assert not any("deleted" in m for m in lines)
    assert any("newer password kept" in m for m in lines)


def test_renew_survives_a_secrets_file_that_cannot_be_written(tmp_path, monkeypatch, caplog):
    env = Env(tmp_path)
    stored(env)
    env.server.logins = {"anna": "changed"}

    def locked(cid, pw):
        raise OSError("secrets.json is locked by another process")
    monkeypatch.setattr(env.secrets, "drop_password", locked)     # compare and delete

    logger = log.get("app.connection")      # does not propagate: hook the capture in
    logger.addHandler(caplog.handler)
    try:
        assert env.svc.renew("c1") is False             # no exception
        env.clock.advance(24 * 3600)
        assert env.svc.renew("c1") is False
    finally:
        logger.removeHandler(caplog.handler)
    assert len(env.server.auth_calls) == 1          # still not sent again
    assert len(env.ui.of("notify")) == 1
    assert len([r for r in caplog.records if "could not delete" in r.getMessage()]) == 1


def _restart(env):
    env.svc = ConnectionService(
        env.mapping, env.secrets, env.ui, env.make_client, env.server.api, env.clock,
        check=env.check, discover=lambda: [], has_addon=lambda a: False, text=DE)


def _rejected_and_not_deleted(env, monkeypatch):
    stored(env)
    env.server.logins = {"anna": "changed"}

    def locked(cid, pw):
        raise OSError("secrets.json is locked by another process")
    monkeypatch.setattr(env.secrets, "drop_password", locked)
    assert env.svc.renew("c1") is False
    monkeypatch.undo()
    assert env.secrets.password("c1") == "pw"       # still on file


def test_a_rejected_password_not_deleted_is_not_sent_again_after_a_restart(tmp_path,
                                                                           monkeypatch):
    env = Env(tmp_path)
    _rejected_and_not_deleted(env, monkeypatch)

    for _ in range(3):
        _restart(env)
        assert env.svc.renew("c1") is False
    assert len(env.server.auth_calls) == 1
    remembered = env.mapping.meta_get(REJECTED_KEY % "c1")
    assert remembered and "pw" not in remembered      # a digest, never the password


def test_signing_in_again_ends_a_remembered_rejection(tmp_path, monkeypatch):
    env = Env(tmp_path)
    _rejected_and_not_deleted(env, monkeypatch)
    env.server.logins = {"anna": "pw"}              # the account works again
    env.ui.selects.extend(["Neu anmelden", None])
    env.ui.inputs.extend(["anna", "pw"])
    assert env.svc.connection_menu(env.mapping.connections()[0]) is True
    assert env.mapping.meta_get(REJECTED_KEY % "c1") is None

    _restart(env)
    env.secrets.set_token("c1", "old-token")        # later rejected again
    assert env.svc.renew("c1") is True
    assert env.server.auth_calls[-1][:2] == ("anna", "pw")


def test_renew_5xx_keeps_the_password_and_the_backoff_1_5_15_60(tmp_path):
    env = Env(tmp_path)
    stored(env)
    env.server.auth_answers = [ServerRefused(503)] * 20

    assert env.svc.renew("c1") is False
    assert len(env.server.auth_calls) == 1
    calls = 1
    for minutes in BACKOFF_MINUTES + [60, 60]:
        env.clock.advance(minutes * 60 - 1)
        assert env.svc.renew("c1") is False
        assert len(env.server.auth_calls) == calls      # not yet
        env.clock.advance(1)
        assert env.svc.renew("c1") is False
        calls += 1
        assert len(env.server.auth_calls) == calls
    assert BACKOFF_MINUTES == [1, 5, 15, 60]
    assert env.secrets.password("c1") == "pw"
    assert env.ui.of("notify") == []

    env.server.auth_answers = []
    env.clock.advance(3600)
    assert env.svc.renew("c1") is True
    assert env.secrets.token("c1") == "tok-anna"


def test_renew_succeeds_at_once_with_the_saved_password(tmp_path):
    env = Env(tmp_path)
    stored(env)

    assert env.svc.renew("c1") is True
    assert env.secrets.token("c1") == "tok-anna"
    assert env.ui.of("notify") == []


def test_renew_unreachable_server_does_not_count_as_a_failed_login(tmp_path):
    env = Env(tmp_path)
    stored(env)
    env.server.auth_answers = [ConnectionLost("down")]

    assert env.svc.renew("c1") is False
    assert env.svc.renew("c1") is True          # no backoff: the server just came back
    assert len(env.server.auth_calls) == 2


def test_renew_without_password_announces_once_per_outage(tmp_path):
    env = Env(tmp_path)
    stored(env, password=None)

    assert env.svc.renew("c1") is False
    assert env.svc.renew("c1") is False
    assert env.server.auth_calls == []
    assert env.ui.of("notify") == [("notify", "Wohnzimmer (anna): bitte neu anmelden")]

    # the user signed in again through setup: a new token, the outage is over
    env.secrets.set_token("c1", "fresh")
    assert env.svc.renew("c1") is True
    env.secrets.set_token("c1", "fresh")
    assert env.svc.renew("c1") is False         # rejected again: a new outage, a new notice
    assert len(env.ui.of("notify")) == 2


def test_has_connection(tmp_path):
    env = Env(tmp_path)
    assert env.svc.has_connection() is False
    stored(env)
    assert env.svc.has_connection() is True


def http_error(status):
    return ServerRefused(status, "%d for url: http://new:8096/QuickConnect/Connect?secret=s3"
                         % status)


def nothing_stored(env):
    assert env.mapping.connections() == [] and env.mapping.choices() == []
    assert env.secrets.all_values() == []
    assert env.svc.has_connection() is False     # so the plugin root offers setup again


def test_libraries_failing_stores_nothing(tmp_path):
    env = Env(tmp_path)
    env.server.libraries_error = ConnectionLost("gone")
    sign_in_with_password(env)

    assert env.svc.setup() is None
    assert env.ui.of("ok")[-1][1:] == ("Server nicht erreichbar",
                                       "http://new:8096 antwortet nicht. Prüfe die Adresse "
                                       "und ob der Server läuft.")
    nothing_stored(env)


def test_back_in_the_library_dialog_still_stores_the_connection(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)
    env.ui.selects.append(None)

    assert env.svc.setup() is not None
    assert len(env.mapping.choices()) == 3


@pytest.mark.parametrize("where", ["auth", "quick_connect", "libraries"])
def test_http_error_says_so_and_stores_nothing(tmp_path, where):
    import xbmc
    env = Env(tmp_path)
    if where == "auth":
        env.server.auth_answers = [http_error(500)]
        sign_in_with_password(env)
    elif where == "quick_connect":
        env.server.qc_enabled = True
        env.server.qc_states = [True]
        env.server.qc_finish_error = http_error(404)
        env.address(NEW)
        env.ui.selects.append(0)
    else:
        env.server.libraries_error = http_error(500)
        sign_in_with_password(env)

    assert env.svc.setup() is None
    assert env.ui.of("ok")[-1][1:] == (
        "Einrichtung fehlgeschlagen", "Der Server hat mit einem Fehler geantwortet. Es wurde "
        "nichts gespeichert. Bitte versuche es später noch einmal.")
    nothing_stored(env)
    assert not any("s3" in msg for msg, _ in xbmc.LOGGED)
    assert any("ServerRefused" in msg for msg, _ in xbmc.LOGGED)


def test_renew_server_error_counts_in_the_backoff(tmp_path):
    env = Env(tmp_path)
    stored(env)
    env.server.auth_answers = [http_error(503), http_error(503)]

    assert env.svc.renew("c1") is False
    assert env.svc.renew("c1") is False             # not again at once
    assert len(env.server.auth_calls) == 1
    env.clock.advance(60)
    assert env.svc.renew("c1") is False
    assert len(env.server.auth_calls) == 2
    env.clock.advance(5 * 60 - 1)
    assert env.svc.renew("c1") is False
    assert len(env.server.auth_calls) == 2          # second failure: 5 minutes
    env.clock.advance(1)
    assert env.svc.renew("c1") is True
    assert env.ui.of("notify") == []                # the password was not rejected


def test_foreign_hint_names_only_plexkodiconnect_next_to_jellyfin_kodi(tmp_path):
    env = Env(tmp_path)
    env.addons = {"plugin.video.plexkodiconnect", "plugin.video.jellyfin"}
    sign_in_with_password(env)
    env.svc.setup()
    assert env.ui.of("ok")[0][2] == (
        "Neben Jellybear ist PlexKodiConnect installiert. Ein Reset "
        "dort löscht auch Jellybear-Titel, und Jellybear holt sie selbst zurück.")


def test_relogin_notice_names_the_connection(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "Wohnzimmer", "uid-q", "",
                                           True, "dev"))
    env.secrets.set_token("c1", "t")

    assert env.svc.renew("c1") is False
    assert env.ui.of("notify") == [("notify", "Wohnzimmer: bitte neu anmelden")]


# per-connection settings (Task 4)


def test_the_menu_lists_the_options_in_order(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.save_connection(Connection("c3", "srv-good", TRUSTED, "Büro", "uid-z", "z",
                                           True, "d"))
    env.ui.selects.extend(["Srv (tester)", None, None])
    env.svc.manage()
    assert env.ui.of("select")[1][2] == ["Passwort merken: Aus", "Name: Srv (tester)",
                                         "Bibliotheken …", "Neu anmelden",
                                         "Verbindung entfernen"]

    env.ui.calls.clear()
    env.ui.selects.extend(["Büro", None, None])
    env.svc.manage()
    assert env.ui.of("select")[1][2] == [
        "Passwort merken: Aus", "HTTPS-Zertifikat prüfen: An", "Name: Büro (z)",
        "Bibliotheken …", "Neu anmelden", "Verbindung entfernen"]


def test_certificate_switch_only_for_https(tmp_path):
    env = Env(tmp_path)
    two_users(env)      # http
    env.ui.selects.append(None)

    assert env.svc.connection_menu(env.svc.connections()[0]) is False

    assert not any("Zertifikat" in o for o in env.ui.of("select")[0][2])


def test_remember_password_on_checks_and_stores_it(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.server.logins["tester"] = "pw"
    env.ui.selects.extend(["Passwort merken", None])
    env.ui.yesnos.append(True)
    env.ui.inputs.append("pw")

    assert env.svc.connection_menu(env.svc.connections()[0]) is True

    (_, heading, text, _), = env.ui.of("yesno")
    assert (heading, text) == (DE(strings.REMEMBER_HEADING), DE(strings.REMEMBER_TEXT))
    assert env.ui.of("input")[0][3] is True           # hidden
    assert env.server.auth_calls == [("tester", "pw", NEW)]
    assert env.server.auth_devices == ["dev-c1"]      # the device id the token is for
    assert env.secrets.password("c1") == "pw" and env.secrets.token("c1") == "tok-tester"
    assert env.ui.of("select")[-1][2][0] == "Passwort merken: An"


def test_remember_password_declined_asks_nothing_more(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.ui.selects.extend(["Passwort merken", None])
    env.ui.yesnos.append(False)

    assert env.svc.connection_menu(env.svc.connections()[0]) is False

    assert env.ui.of("input") == [] and env.secrets.password("c1") is None


def test_remember_password_wrong_password_stays_off(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.ui.selects.extend(["Passwort merken", None])
    env.ui.yesnos.append(True)
    env.ui.inputs.append("wrong")

    assert env.svc.connection_menu(env.svc.connections()[0]) is False

    assert env.ui.of("ok") == [("ok", DE(strings.SIGN_IN_FAILED), DE(strings.SIGN_IN_FAILED_TEXT))]
    assert env.secrets.password("c1") is None and env.secrets.token("c1") == "tok-c1"
    assert env.ui.of("select")[-1][2][0] == "Passwort merken: Aus"


def test_remember_password_as_another_user_stores_nothing(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    conn = env.svc.connections()[0]
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "Srv", "uid-other", "tester",
                                           True, "dev-c1"))
    env.server.logins["tester"] = "pw"
    env.ui.selects.extend(["Passwort merken", None])
    env.ui.yesnos.append(True)
    env.ui.inputs.append("pw")

    assert env.svc.connection_menu(conn) is False

    assert env.ui.of("ok")[0][2] == DE(strings.OTHER_USER_SIGNED_IN)
    assert env.secrets.password("c1") is None and env.secrets.token("c1") == "tok-c1"


def test_remember_password_off_forgets_it(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.secrets.set_password("c1", "pw")
    env.ui.selects.extend(["Passwort merken: An", None])

    assert env.svc.connection_menu(env.svc.connections()[0]) is True

    assert env.secrets.password("c1") is None and env.secrets.token("c1") == "tok-c1"
    assert env.ui.of("yesno") == [] and env.server.auth_calls == []
    assert env.ui.of("select")[-1][2][0] == "Passwort merken: Aus"


def https_conn(env, url=TRUSTED, server_id="srv-good", verify=True):
    conn = Connection("h1", server_id, url, "Büro", "uid-h", "h", verify, "dev-h")
    env.mapping.save_connection(conn)
    env.secrets.set_token("h1", "tok-h")
    return conn


def test_certificate_off_asks_first(tmp_path):
    env = Env(tmp_path)
    conn = https_conn(env)
    env.ui.selects.extend(["HTTPS-Zertifikat", None])
    env.ui.yesnos.append(False)

    assert env.svc.connection_menu(conn) is False
    (_, heading, text, _), = env.ui.of("yesno")
    assert (heading, text) == (DE(strings.CERT_HEADING), DE(strings.CERT_TEXT))
    assert env.mapping.connections()[0].verify_tls is True

    env.ui.selects.extend(["HTTPS-Zertifikat", None])
    env.ui.yesnos.append(True)
    assert env.svc.connection_menu(conn) is True
    assert env.mapping.connections()[0].verify_tls is False
    assert env.ui.of("select")[-1][2][1] == "HTTPS-Zertifikat prüfen: Aus"


def test_certificate_on_checks_the_server_with_verification(tmp_path):
    env = Env(tmp_path)
    conn = https_conn(env, verify=False)
    env.ui.selects.extend(["HTTPS-Zertifikat", None])

    assert env.svc.connection_menu(conn) is True

    assert env.checks == [(TRUSTED, True)]
    assert env.mapping.connections()[0].verify_tls is True
    assert env.ui.of("yesno") == []


def test_certificate_on_still_rejected_stays_off(tmp_path):
    env = Env(tmp_path)
    conn = https_conn(env, SELF_SIGNED, "srv-self", verify=False)
    env.ui.selects.extend(["HTTPS-Zertifikat", None])

    assert env.svc.connection_menu(conn) is False

    assert env.ui.of("ok") == [("ok", DE(strings.CERT_HEADING), DE(strings.CERT_STILL_REJECTED))]
    assert env.mapping.connections()[0].verify_tls is False


def test_certificate_on_unreachable_server_says_so(tmp_path):
    env = Env(tmp_path)
    conn = https_conn(env, verify=False)
    env.unreachable.add(TRUSTED)
    env.ui.selects.extend(["HTTPS-Zertifikat", None])

    assert env.svc.connection_menu(conn) is False

    assert env.ui.of("ok")[0][1] == DE(strings.SERVER_UNREACHABLE)
    assert env.mapping.connections()[0].verify_tls is False


def test_sign_in_again_as_the_same_user_stores_the_token(tmp_path):
    env = Env(tmp_path)
    conn = stored(env, password=None)
    env.ui.selects.extend(["Neu anmelden", None])
    env.ui.inputs.extend(["anna", "pw"])

    assert env.svc.connection_menu(conn) is True

    assert env.secrets.token("c1") == "tok-anna" and env.secrets.password("c1") == "pw"
    assert env.server.auth_calls == [("anna", "pw", NEW)]
    assert env.mapping.connections() == [conn]      # same device id, same everything


def test_sign_in_again_stores_the_device_id_the_sign_in_used(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "Wohnzimmer", "uid-qc", "",
                                           True, "dev"))
    env.secrets.set_token("c1", "old")
    env.secrets.set_password("c1", "stale")
    env.server.qc_enabled = True
    env.server.qc_states = [True]
    env.ui.selects.extend(["Neu anmelden", 0, None])

    assert env.svc.connection_menu(env.svc.connections()[0]) is True

    assert env.secrets.token("c1") == "tok-qc" and env.secrets.password("c1") is None
    stored_conn = env.mapping.connections()[0]
    assert stored_conn.device_id == env.server.auth_devices[-1] != "dev"
    assert stored_conn.user_id == "uid-qc"


def test_sign_in_again_as_another_user_stores_nothing(tmp_path):
    env = Env(tmp_path)
    conn = stored(env)
    env.server.logins["ben"] = "pw"
    env.ui.selects.extend(["Neu anmelden", None])
    env.ui.inputs.extend(["ben", "pw"])

    assert env.svc.connection_menu(conn) is False

    assert env.ui.of("ok") == [("ok", DE(strings.TITLE), DE(strings.OTHER_USER_SIGNED_IN))]
    assert env.secrets.token("c1") == "old-token" and env.secrets.password("c1") == "pw"
    assert env.mapping.connections() == [conn]
    assert env.server.auth_devices[-1] != "dev"     # never a device id for another user
    assert env.server.logouts == [(env.server.auth_devices[-1], "tok-ben")]


def test_sign_in_again_cancelled_stores_nothing(tmp_path):
    env = Env(tmp_path)
    conn = stored(env)
    env.ui.selects.extend(["Neu anmelden", None])

    assert env.svc.connection_menu(conn) is False
    assert env.secrets.token("c1") == "old-token"


def test_remove_in_the_menu_ends_it(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.ui.selects.append("Verbindung entfernen")
    env.ui.yesnos.append(True)

    assert env.svc.connection_menu(env.svc.connections()[0]) is True
    assert len(env.ui.of("select")) == 1
    assert env.mapping.meta_get(LEAVING_KEY) == "c1"


def lib_options(env, n=-1):
    return [c for c in env.ui.of("select") if c[1] == "Bibliotheken"][n]


def one_user(env):
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "Srv", "uid-a", "a", True, "d"))
    env.secrets.set_token("c1", "t")
    return env.svc.connections()[0]


def test_library_cycles_sync_browse_off(tmp_path):
    env = Env(tmp_path)
    conn = one_user(env)
    env.ui.selects.extend(["Filme", "Filme", "Filme", None])

    assert env.svc.libraries(conn) is True

    shown = [c[2][1] for c in env.ui.of("select")]
    assert shown == ["Filme: Synchronisieren", "Filme: Durchsuchen", "Filme: Aus",
                     "Filme: Synchronisieren"]

    env.ui.selects.extend(["Filme", None])
    env.svc.libraries(conn)
    assert LibraryChoice("srv-new", "m", "c1", Mode.BROWSE) in env.mapping.choices()

    env.ui.selects.extend(["Filme", None])
    env.svc.libraries(conn)
    assert lib_options(env, -2)[2][1] == "Filme: Durchsuchen"
    assert LibraryChoice("srv-new", "m", "c1", Mode.OFF) in env.mapping.choices()


def test_music_without_a_usable_music_library_offers_browse_and_off(tmp_path):
    env = Env(tmp_path)
    env.music_on = False
    env.server.libs.append(Library("mu", "Musik", "music"))
    conn = one_user(env)
    env.ui.selects.extend(["Musik", "Musik", "Musik", None])

    env.svc.libraries(conn)

    shown = [[o for o in c[2] if o.startswith("Musik")][0] for c in env.ui.of("select")]
    assert shown == ["Musik: Aus", "Musik: Durchsuchen", "Musik: Aus", "Musik: Durchsuchen"]


def test_music_stored_on_sync_stays_and_is_shown_as_it_is(tmp_path):
    env = Env(tmp_path)
    env.music_on = False
    env.server.libs.append(Library("mu", "Musik", "music"))
    conn = one_user(env)
    env.mapping.set_choice(LibraryChoice("srv-new", "mu", "c1", Mode.SYNC))
    env.ui.selects.append(None)

    env.svc.libraries(conn)
    assert "Musik: Synchronisieren" in lib_options(env, 0)[2]
    assert LibraryChoice("srv-new", "mu", "c1", Mode.SYNC) in env.mapping.choices()

    env.ui.selects.extend(["Musik", None])
    env.svc.libraries(conn)
    assert LibraryChoice("srv-new", "mu", "c1", Mode.BROWSE) in env.mapping.choices()


def test_mixed_library_offers_browse_only(tmp_path):
    env = Env(tmp_path)
    env.server.libs.append(Library("x", "Gemischt", ""))
    conn = one_user(env)
    env.ui.selects.extend(["Gemischt", "Gemischt", "Gemischt", None])

    env.svc.libraries(conn)

    shown = [c[2][4] for c in env.ui.of("select")]
    assert shown == ["Gemischt: Aus · nur Durchsuchen", "Gemischt: Durchsuchen · nur Durchsuchen",
                     "Gemischt: Aus · nur Durchsuchen", "Gemischt: Durchsuchen · nur Durchsuchen"]
    assert 4 not in lib_options(env, 0)[4]
    assert LibraryChoice("srv-new", "x", "c1", Mode.BROWSE) in env.mapping.choices()


def test_home_videos_offer_browse_and_off_with_the_hint(tmp_path):
    env = Env(tmp_path)
    env.server.libs.append(Library("h", "Heim", "homevideos"))
    conn = one_user(env)
    env.ui.selects.extend(["Heim", "Heim", "Heim", None])

    env.svc.libraries(conn)

    shown = [c[2][4] for c in env.ui.of("select")]
    assert shown == ["Heim: Aus · nur Durchsuchen", "Heim: Durchsuchen · nur Durchsuchen",
                     "Heim: Aus · nur Durchsuchen", "Heim: Durchsuchen · nur Durchsuchen"]
    assert LibraryChoice("srv-new", "h", "c1", Mode.BROWSE) in env.mapping.choices()
    assert Mode.SYNC not in {c.mode for c in env.mapping.choices() if c.library_id == "h"}


def test_synced_types_carry_no_browse_only_hint(tmp_path):
    env = Env(tmp_path)
    env.server.libs.append(Library("mu", "Musik", "music"))
    conn = one_user(env)
    env.ui.selects.extend(["Musik", None])

    env.svc.libraries(conn)

    options = lib_options(env, 0)[2]
    assert not [o for o in options if "nur Durchsuchen" in o]



def test_playlists_view_is_not_listed(tmp_path):
    env = Env(tmp_path)
    env.server.libs.append(Library("p", "Wiedergabelisten", "playlists"))
    conn = one_user(env)

    env.svc.libraries(conn)

    assert not any("Wiedergabelisten" in o for o in lib_options(env, 0)[2])
    assert "p" not in {c.library_id for c in env.mapping.choices()}


def test_unsupported_library_is_greyed_and_saved_off(tmp_path):
    env = Env(tmp_path)
    conn = one_user(env)            # u: Bücher

    env.svc.libraries(conn)

    options, disabled = lib_options(env, 0)[2], lib_options(env, 0)[4]
    assert options[3] == "Bücher: kommt in einer späteren Version" and disabled == (3,)
    assert LibraryChoice("srv-new", "u", "c1", Mode.OFF) in env.mapping.choices()


@pytest.mark.parametrize("kind, name", [("music", "Musik"), ("musicvideos", "Musikvideos")])
def test_music_libraries_cycle_sync_browse_off(tmp_path, kind, name):
    """Synced since v0.3: music and music videos get the three-way cycle too."""
    env = Env(tmp_path)
    env.server.libs.append(Library("x", name, kind))
    conn = one_user(env)
    env.ui.selects.extend([name, name, name, None])

    env.svc.libraries(conn)

    shown = [c[2][4] for c in env.ui.of("select")]
    assert shown == [name + ": Synchronisieren", name + ": Durchsuchen", name + ": Aus",
                     name + ": Synchronisieren"]
    assert 4 not in lib_options(env, 0)[4]
    assert LibraryChoice("srv-new", "x", "c1", Mode.SYNC) in env.mapping.choices()


def test_browse_choice_holds_the_library(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c2", Mode.BROWSE))

    env.svc.libraries(env.svc.connections()[0])      # tester

    options, disabled = lib_options(env, 0)[2], lib_options(env, 0)[4]
    assert options[1] == "Filme: Schon über Srv (nopass) gewählt" and 1 in disabled
    assert LibraryChoice("srv-new", "m", "c2", Mode.BROWSE) in env.mapping.choices()


def test_library_held_by_the_other_user_is_greyed(tmp_path):
    env = Env(tmp_path)
    two_users(env)      # c2 holds m
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c2", Mode.OFF))
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c1", Mode.SYNC))

    env.svc.libraries(env.svc.connections()[1])      # nopass

    options, disabled = lib_options(env, 0)[2], lib_options(env, 0)[4]
    assert options[1] == "Filme: Schon über Srv (tester) gewählt" and 1 in disabled
    assert LibraryChoice("srv-new", "m", "c1", Mode.SYNC) in env.mapping.choices()


def test_further_connection_to_the_same_server_defaults_off(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c2", Mode.OFF))
    env.mapping.set_choice(LibraryChoice("srv-new", "t", "c2", Mode.OFF))
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c1", Mode.SYNC))

    env.svc.libraries(env.svc.connections()[1])

    assert lib_options(env, 0)[2][2] == "Serien: Aus"
    assert LibraryChoice("srv-new", "t", "c2", Mode.OFF) in env.mapping.choices()


def test_library_taken_meanwhile_stays_off_and_says_so(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c2", Mode.OFF))
    real = env.mapping.set_choice

    def racing(choice):
        if choice.library_id == "m" and choice.connection_id == "c2":
            real(LibraryChoice("srv-new", "m", "c1", Mode.SYNC))    # tester is quicker
        real(choice)

    env.mapping.set_choice = racing
    env.ui.selects.extend(["Filme", "Serien", None])

    assert env.svc.libraries(env.svc.connections()[1]) is True

    held = {c.library_id: (c.connection_id, c.mode) for c in env.mapping.choices()}
    assert held["m"] == ("c1", Mode.SYNC)
    assert held["t"] == ("c2", Mode.SYNC)            # the other choices are saved
    assert env.ui.of("ok") == [("ok", DE(strings.LIBRARIES_HEADING),
                                "Filme wurde inzwischen über Srv (tester) gewählt und bleibt "
                                "hier aus.")]


def test_browse_choice_is_kept_unless_toggled(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "Srv", "uid-a", "a", True, "d"))
    env.secrets.set_token("c1", "t")
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c1", Mode.BROWSE))
    conn = env.svc.connections()[0]

    env.svc.libraries(conn)
    assert lib_options(env, 0)[2][1] == "Filme: Durchsuchen"
    assert LibraryChoice("srv-new", "m", "c1", Mode.BROWSE) in env.mapping.choices()

    env.ui.selects.extend(["Filme", None])
    env.svc.libraries(conn)
    assert LibraryChoice("srv-new", "m", "c1", Mode.OFF) in env.mapping.choices()


def test_libraries_in_the_menu_ignore_leaving_holders(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c2", Mode.SYNC))
    env.mapping.meta_set(LEAVING_KEY, "c2")
    env.ui.selects.extend(["Bibliotheken", None, None])

    env.svc.connection_menu(env.svc.connections()[0])

    assert lib_options(env, 0)[2][1] == "Filme: Synchronisieren"    # not held back by c2
    assert LibraryChoice("srv-new", "m", "c1", Mode.SYNC) in env.mapping.choices()


def test_libraries_unreachable_server_says_so(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.server.libraries_error = ConnectionLost("gone")

    assert env.svc.libraries(env.svc.connections()[0]) is False
    assert env.ui.of("ok")[0][1] == DE(strings.SERVER_UNREACHABLE)


def test_sign_in_again_never_uses_another_connections_device_id(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.server.logins["nopass"] = "pw"
    env.mapping.meta_set(LEAVING_KEY, "c2")         # leaving ones count too
    env.ui.selects.extend(["Neu anmelden", None])
    env.ui.inputs.extend(["nopass", "pw"])

    assert env.svc.connection_menu(env.svc.connections()[0]) is False

    assert "dev-c2" not in env.server.auth_devices
    assert env.secrets.token("c2") == "tok-c2"
    assert env.ui.of("ok")[0][2] == DE(strings.OTHER_USER_SIGNED_IN)
    assert env.server.logouts == [(env.server.auth_devices[-1], "tok-nopass")]


def test_sign_in_again_with_a_fresh_device_id_ends_the_old_token(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "W", "uid-qc", "", True, "dev"))
    env.secrets.set_token("c1", "old")
    env.server.qc_enabled = True
    env.server.qc_states = [True]
    env.ui.selects.extend(["Neu anmelden", 0, None])

    env.svc.connection_menu(env.svc.connections()[0])

    assert env.server.logouts == [("dev", "old")]
    # the same device id again: the new token replaced the old one, no logout
    env2 = Env(tmp_path / "b")
    conn = stored(env2)
    env2.ui.selects.extend(["Neu anmelden", None])
    env2.ui.inputs.extend(["anna", "pw"])
    env2.svc.connection_menu(conn)
    assert env2.server.logouts == []


def test_remember_password_reads_a_missing_user_name_first(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "W", "uid-qc-user", "", True,
                                           "dev"))
    env.secrets.set_token("c1", "t")
    env.server.me_name = "anna"
    env.server.logins["anna"] = "pw"
    env.ui.selects.extend(["Passwort merken", None])
    env.ui.inputs.append("pw")
    env.ui.yesnos.append(True)
    # server user id for anna is uid-anna: make the stored one match
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "W", "uid-anna", "", True,
                                           "dev"))

    assert env.svc.connection_menu(env.svc.connections()[0]) is True

    assert env.server.auth_calls == [("anna", "pw", NEW)]
    assert env.mapping.connections()[0].user_name == "anna"
    assert env.secrets.password("c1") == "pw"


def test_remember_password_asks_for_the_name_when_it_cannot_be_read(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "W", "uid-anna", "", True,
                                           "dev"))
    env.secrets.set_token("c1", "t")
    env.server.me_error = ConnectionLost("x")
    env.ui.selects.extend(["Passwort merken", None])
    env.ui.yesnos.append(True)
    env.ui.inputs.extend(["anna", "pw"])

    assert env.svc.connection_menu(env.svc.connections()[0]) is True
    assert env.server.auth_calls == [("anna", "pw", NEW)]


def test_a_library_left_off_that_was_taken_is_skipped_silently(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.set_choice(LibraryChoice("srv-new", "t", "c2", Mode.OFF))
    real = env.mapping.set_choice

    def racing(choice):
        if choice.library_id == "t" and choice.connection_id == "c1":
            real(LibraryChoice("srv-new", "t", "c2", Mode.SYNC))    # taken meanwhile
        real(choice)

    env.mapping.set_choice = racing

    env.svc.libraries(env.svc.connections()[0])     # t defaults off: a further connection

    assert env.ui.of("ok") == []


def test_several_taken_libraries_get_one_line_each(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c2", Mode.OFF))
    env.mapping.set_choice(LibraryChoice("srv-new", "t", "c2", Mode.OFF))
    real = env.mapping.set_choice

    def racing(choice):
        if choice.connection_id == "c2" and choice.mode is Mode.SYNC:
            real(LibraryChoice("srv-new", choice.library_id, "c1", Mode.SYNC))
        real(choice)

    env.mapping.set_choice = racing
    env.ui.selects.extend(["Filme", "Serien", None])

    env.svc.libraries(env.svc.connections()[1])

    assert env.ui.of("ok")[0][2] == (
        "Filme wurde inzwischen über Srv (tester) gewählt und bleibt hier aus.\n"
        "Serien wurde inzwischen über Srv (tester) gewählt und bleibt hier aus.")


def test_a_plain_save_keeps_a_leaving_holders_library(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c2", Mode.SYNC))
    env.mapping.meta_set(LEAVING_KEY, "c2")
    env.ui.selects.extend(["Filme", "Filme", None])     # Filme off: nothing is asked of m

    env.svc.libraries(env.svc.connections()[0])

    assert LibraryChoice("srv-new", "m", "c2", Mode.SYNC) in env.mapping.choices()


def test_a_401_in_the_library_dialog_asks_to_sign_in_again(tmp_path):
    from jellybear.domain.errors import AuthRejected
    env = Env(tmp_path)
    two_users(env)
    env.server.libraries_error = AuthRejected("401")

    assert env.svc.libraries(env.svc.connections()[0]) is False

    assert env.ui.of("ok") == [("ok", DE(strings.TITLE), "Srv (tester): bitte neu anmelden")]


def test_a_corrupt_secrets_file_announces_the_relogin_once_per_connection(tmp_path):
    env = Env(tmp_path)
    for cid, user in (("c1", "tester"), ("c2", "nopass")):
        env.mapping.save_connection(Connection(cid, "srv-new", NEW, "Srv", "uid-" + user,
                                               user, True, "dev-" + cid))
    (tmp_path / "secrets.json").write_text("{not json")     # no token, no password: 401s
    for _ in range(3):
        assert env.svc.renew("c1") is False
        assert env.svc.renew("c2") is False
    assert env.ui.of("notify") == [("notify", "Srv (tester): bitte neu anmelden"),
                                   ("notify", "Srv (nopass): bitte neu anmelden")]
    assert (tmp_path / "secrets.json").read_text() == "{not json"    # renew never writes


# jellyfin-kodi's removal offered after the setup (R-M7); its settings are never read


def jfk_source(tmp_path, installed=True, server=NEW, user="anna"):
    from jellybear.adapters.jellyfin_kodi.source import JellyfinKodiSource
    data = tmp_path / "jfk"
    data.mkdir()
    (data / "settings.xml").write_text(
        '<settings version="2"><setting id="server">%s</setting>'
        '<setting id="username">%s</setting><setting id="useDirectPaths">0</setting>'
        '</settings>' % (server, user), encoding="utf-8")
    (data / "data.json").write_text('{"Servers": [{"AccessToken": "jfk-token"}]}',
                                    encoding="utf-8")
    return JellyfinKodiSource(str(tmp_path / "db"), str(data),
                              lambda addon_id: installed and addon_id == "plugin.video.jellyfin",
                              lambda addon_id: installed and addon_id == "plugin.video.jellyfin")


def test_setup_never_reads_jellyfin_kodi_settings(tmp_path):
    jfk_source(tmp_path, server=NEW + "/", user="anna")   # its settings.xml sits on disk, unread
    env = Env(tmp_path)
    env.server.users = ["anna", "ben"]
    env.server.logins["anna"] = "pw"
    env.ui.inputs.extend([NEW, "pw"])
    env.ui.selects.append("anna")

    env.svc.setup()

    address = env.ui.of("input")[0]
    assert address[1:3] == ("Adresse des Servers", "")
    users = [c for c in env.ui.of("select") if c[1] == "Benutzer"][0]
    assert users[3] == -1
    assert "jfk_source" not in inspect.signature(ConnectionService).parameters
    from jellybear.adapters.jellyfin_kodi.source import JellyfinKodiSource
    from jellybear.ports.jellyfin_kodi import JfkSource
    for surface in (JellyfinKodiSource, JfkSource):
        assert not hasattr(surface, "server") and not hasattr(surface, "user_name")


def test_setup_without_public_users_starts_both_inputs_empty(tmp_path):
    jfk_source(tmp_path, server=NEW + "/", user="anna")
    env = Env(tmp_path)
    env.server.users = []
    sign_in_with_password(env)

    env.svc.setup()

    assert [c[2] for c in env.ui.of("input")[:2]] == ["", ""]


def test_foreign_hint_no_longer_names_jellyfin_kodi(tmp_path):
    env = Env(tmp_path)
    env.addons = {"plugin.video.jellyfin", "plugin.video.plexkodiconnect"}
    sign_in_with_password(env)

    env.svc.setup()

    hint, = env.ui.of("ok")
    assert "PlexKodiConnect" in hint[2] and "Jellyfin für Kodi" not in hint[2]
    assert env.offers == [len(env.ui.calls)]

    (tmp_path / "b").mkdir()
    env = Env(tmp_path / "b")
    env.addons = {"plugin.video.jellyfin"}
    sign_in_with_password(env)

    env.svc.setup()

    assert env.ui.of("ok") == []


class Onb:
    def __init__(self, answer=True, handed_over=False):
        self.calls = []
        self.answer = answer
        self.handed_over = handed_over

    def start(self, first):
        self.calls.append(first)
        return self.answer


def test_setup_runs_onboarding_before_the_server_step(tmp_path):
    onb = Onb()
    env = Env(tmp_path, onboarding=onb)
    sign_in_with_password(env)

    assert env.svc.setup() is not None
    assert onb.calls == [True]


def test_setup_stops_when_onboarding_says_no(tmp_path):
    onb = Onb(answer=False)
    env = Env(tmp_path, onboarding=onb)
    sign_in_with_password(env)

    assert env.svc.setup() is None
    assert env.mapping.connections() == []
    assert env.ui.of("input") == [] and env.ui.of("select") == []


def test_manage_ends_after_a_hand_over_to_jellyfin_kodi(tmp_path):
    onb = Onb(answer=False, handed_over=True)
    env = Env(tmp_path, onboarding=onb)
    two_users(env)
    env.ui.selects.append("Verbindung hinzufügen")

    assert env.svc.manage() is False

    assert onb.calls == [False]
    assert len(env.ui.of("select")) == 1        # no manage list racing jellyfin-kodi's


def test_add_connection_runs_the_check_without_welcome(tmp_path):
    onb = Onb()
    env = Env(tmp_path, onboarding=onb)
    sign_in_with_password(env)
    assert env.svc.setup() is not None
    sign_in_with_password(env)

    env.svc.setup()

    assert onb.calls == [True, False]


def test_no_offer_when_the_setup_stops(tmp_path):
    env = Env(tmp_path)
    env.ui.inputs.append("")                    # no address: back

    assert env.svc.setup() is None
    assert env.offers == []


def test_no_token_taken(tmp_path):
    jfk_source(tmp_path)        # its data.json holds "jfk-token"
    env = Env(tmp_path)
    env.ui.inputs.extend([NEW, "anna", "pw"])

    conn = env.svc.setup()

    assert env.secrets.token(conn.id) == "tok-anna"     # the token of the sign-in
    assert [c[2] for c in env.server.auth_calls] == [NEW]
    assert "jfk-token" not in (tmp_path / "secrets.json").read_text()


def test_a_failing_offer_does_not_stop_the_setup(tmp_path):
    import sqlite3
    import xbmc
    env = Env(tmp_path)

    def busy():
        raise sqlite3.OperationalError("database is locked")
    env.svc._offer_move = busy
    sign_in_with_password(env)

    conn = env.svc.setup()

    assert conn is not None and env.mapping.connections() == [conn]
    assert any("not offered" in msg and "database is locked" in msg
               for msg, _ in xbmc.LOGGED)


# a name for each connection (0.3.2)

AUTO = Connection("c1", "srv-new", NEW, "Srv", "uid-a", "anna", True, "d")


def test_label_is_the_name_when_set_else_the_automatic_one():
    from jellybear.app.connection_service import connection_label

    def text(string_id, **values):
        return DE(string_id).format(**values)
    assert connection_label(AUTO, text) == "Srv (anna)"
    assert connection_label(replace(AUTO, name="Büro"), text) == "Büro"
    assert connection_label(replace(AUTO, user_name=""), text) == "Srv"
    assert connection_label(replace(AUTO, user_name="", name="Büro"), text) == "Büro"


def test_setup_asks_for_the_name_prefilled_with_the_automatic_one(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)
    env.ui.inputs.append("")

    conn = env.svc.setup()

    asked = [c for c in env.ui.of("input") if c[1] == "Name der Verbindung"]
    assert asked == [("input", "Name der Verbindung", "Wohnzimmer (anna)", False)]
    assert conn.name == "" and env.mapping.connections() == [conn]


def test_setup_stores_the_typed_name_stripped(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)
    env.ui.inputs.append("  Mein Jelly ")

    conn = env.svc.setup()

    assert conn.name == "Mein Jelly" and env.mapping.connections()[0].name == "Mein Jelly"


def test_setup_stores_nothing_for_the_unchanged_name(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)
    env.ui.inputs.append("Wohnzimmer (anna)")

    assert env.svc.setup().name == ""


def test_setup_again_keeps_the_stored_name(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(replace(stored(env), name="Büro"))
    sign_in_with_password(env)
    env.ui.inputs.append("")

    conn = env.svc.setup()

    assert conn.id == "c1" and conn.name == "Büro"
    assert env.mapping.connections()[0].name == "Büro"
    assert [c[2] for c in env.ui.of("input") if c[1] == "Name der Verbindung"] == ["Büro"]


def test_setup_caps_the_name_at_60_characters(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)
    env.ui.inputs.append("x" * 100)

    assert env.svc.setup().name == "x" * 60


def test_setup_name_is_asked_after_the_library_dialog_and_before_storing(tmp_path):
    env = Env(tmp_path)
    sign_in_with_password(env)
    seen = []
    real = env.mapping.save_connection
    env.mapping.save_connection = lambda c: (seen.append(len(env.ui.of("input"))), real(c))[1]

    env.svc.setup()

    kinds = [c[0] for c in env.ui.calls]
    last_select = max(i for i, k in enumerate(kinds) if k == "select")
    name_at = next(i for i, c in enumerate(env.ui.calls)
                   if c[0] == "input" and c[1] == "Name der Verbindung")
    assert last_select < name_at and seen == [4]


def test_menu_has_the_name_entry_before_libraries(tmp_path):
    env = Env(tmp_path)
    conn = one_user(env)
    env.ui.selects.append(None)

    env.svc.connection_menu(conn)

    options = env.ui.of("select")[0][2]
    assert options[options.index("Bibliotheken …") - 1] == "Name: Srv (a)"


def rename(env, conn, text):
    env.ui.selects.extend(["Name: " + env.svc._label(conn), None])
    env.ui.inputs.append(text)
    return env.svc.connection_menu(conn)


def test_menu_rename_stores_the_stripped_text_and_says_changed(tmp_path):
    env = Env(tmp_path)
    conn = one_user(env)

    assert rename(env, conn, " Büro ") is True

    assert env.mapping.connections()[0].name == "Büro"
    assert env.ui.of("input") == [("input", "Name der Verbindung", "Srv (a)", False)]
    assert env.ui.of("select")[1][1] == "Büro"          # the heading shows the new name


def test_menu_rename_prefills_with_the_current_name(tmp_path):
    env = Env(tmp_path)
    one_user(env)
    env.mapping.save_connection(replace(env.svc.connections()[0], name="Büro"))

    rename(env, env.svc.connections()[0], "")

    assert env.ui.of("input")[0][2] == "Büro"


@pytest.mark.parametrize("text", ["", "   "])
def test_menu_rename_with_empty_input_keeps_the_name(tmp_path, text):
    env = Env(tmp_path)
    one_user(env)
    env.mapping.save_connection(replace(env.svc.connections()[0], name="Büro"))

    assert rename(env, env.svc.connections()[0], text) is False

    assert env.mapping.connections()[0].name == "Büro"


def test_menu_rename_to_the_automatic_name_stores_empty(tmp_path):
    env = Env(tmp_path)
    one_user(env)
    env.mapping.save_connection(replace(env.svc.connections()[0], name="Büro"))

    assert rename(env, env.svc.connections()[0], "Srv (a)") is True

    assert env.mapping.connections()[0].name == ""


def test_menu_rename_to_the_current_custom_name_is_no_change(tmp_path):
    env = Env(tmp_path)
    one_user(env)
    env.mapping.save_connection(replace(env.svc.connections()[0], name="Büro"))

    assert rename(env, env.svc.connections()[0], "Büro") is False


def test_menu_rename_caps_the_name_at_60_characters(tmp_path):
    env = Env(tmp_path)
    conn = one_user(env)

    assert rename(env, conn, " " + "y" * 80) is True
    assert env.mapping.connections()[0].name == "y" * 60


def test_menu_accepting_a_long_automatic_name_keeps_it_automatic(tmp_path):
    env = Env(tmp_path)
    env.mapping.save_connection(Connection("c1", "srv-new", NEW, "S" * 70, "uid-a", "a", True,
                                           "d"))
    env.secrets.set_token("c1", "t")
    conn = env.svc.connections()[0]

    assert rename(env, conn, "S" * 70 + " (a)") is False
    assert env.mapping.connections()[0].name == ""


def test_menu_rename_to_the_same_name_is_no_change(tmp_path):
    env = Env(tmp_path)
    conn = one_user(env)

    assert rename(env, conn, "Srv (a)") is False
    assert env.mapping.connections()[0].name == ""


def test_library_held_by_a_named_connection_shows_its_name(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.save_connection(replace(env.svc.connections()[0], name="Büro"))
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c2", Mode.OFF))
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c1", Mode.SYNC))

    env.svc.libraries(env.svc.connections()[1])

    assert lib_options(env, 0)[2][1] == "Filme: Schon über Büro gewählt"


def lib_marks(env):
    return [m for c, m in zip(env.ui.of("select"), env.ui.marks) if c[1] == "Bibliotheken"]


def test_library_marks_follow_the_modes_and_focus_stays_on_the_clicked_row(tmp_path):
    env = Env(tmp_path)
    conn = one_user(env)        # m Filme, t Serien sync; u Bücher unsupported
    env.ui.selects.extend(["Filme", "Filme", "Filme", None])

    env.svc.libraries(conn)

    calls = [c for c in env.ui.of("select") if c[1] == "Bibliotheken"]
    assert [c[3] for c in calls] == [0, 1, 1, 1]            # the clicked row, Done first
    # sync, browse, off, sync again: marked while on, never Done, never the unsupported row
    assert lib_marks(env)[0] == (1, 2)
    assert lib_marks(env)[1] == (1, 2)       # Filme now browse: still on
    assert lib_marks(env)[2] == (2,)         # off: unmarked
    assert 0 not in {i for m in lib_marks(env) for i in m}


def test_library_held_rows_are_not_marked(tmp_path):
    env = Env(tmp_path)
    two_users(env)
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c2", Mode.OFF))
    env.mapping.set_choice(LibraryChoice("srv-new", "m", "c1", Mode.SYNC))

    env.svc.libraries(env.svc.connections()[1])

    assert 1 not in lib_marks(env)[0]


def test_renew_of_a_disabled_account_tries_again_each_minute(tmp_path):
    """Jellyfin answers 403 to the sign-in of a disabled account. That is no wrong password
    (no lockout counts it): the account comes back when the admin enables it."""
    env = Env(tmp_path)
    stored(env)
    env.server.auth_answers = [http_error(403)] * 5

    for calls in range(1, 5):
        assert env.svc.renew("c1") is False
        assert len(env.server.auth_calls) == calls
        env.clock.advance(59)
        assert env.svc.renew("c1") is False
        assert len(env.server.auth_calls) == calls      # not before the minute
        env.clock.advance(1)
    assert env.secrets.password("c1") == "pw"

    env.server.auth_answers = []                          # enabled again
    assert env.svc.renew("c1") is True


def test_renew_now_skips_the_wait(tmp_path):
    """A browse or a play the user starts asks at once, not at the next step of the wait."""
    env = Env(tmp_path)
    stored(env)
    env.server.auth_answers = [http_error(503)]

    assert env.svc.renew("c1") is False
    assert env.svc.renew("c1") is False                   # waits its minute
    assert env.svc.renew("c1", now=True) is True
    assert len(env.server.auth_calls) == 2
