import inspect
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

from jellybear.adapters.jellyfin import auth, client as client_module
from jellybear.adapters.jellyfin.auth import header
from jellybear.adapters.jellyfin.client import JellyfinClient, check_server
from jellybear.domain.errors import (AuthRejected, CertificateRejected, ConnectionLost,
                                     ServerRefused, ServerTooOld)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "jellyfin"


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.content = b"" if body is None else json.dumps(body).encode()

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.error:
            raise self.error
        return self.response


def make(response=None, error=None, token=None):
    session = FakeSession(response, error)
    return JellyfinClient("http://jf:8096/", True, "d1", "Box", token, session), session


def client_for(name):
    body = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return make(FakeResponse(200, body))[0]


def test_header_without_and_with_token():
    assert header("d1", "Box", "0.1.0", None) == 'MediaBrowser Client="Jellybear", Device="Box", DeviceId="d1", Version="0.1.0"'
    assert header("d1", 'B"ox', "0.1.0", "t").endswith(', Token="t"')
    assert 'Device="Box"' in header("d1", 'B"ox', "0.1.0", "t")


def test_request_sends_header_timeout_and_url():
    c, s = make(FakeResponse(200, {"a": 1}), token="tok")
    assert c.get("/x", {"p": 1}) == {"a": 1}
    method, url, kw = s.calls[0]
    assert (method, url) == ("GET", "http://jf:8096/x")
    assert kw["timeout"] == (5, 30)
    assert kw["params"] == {"p": 1}
    assert kw["headers"]["Authorization"].endswith(', Token="tok"')


def test_post_and_delete_and_204():
    c, s = make(FakeResponse(204))
    assert c.post("/y", json={"k": 1}) is None
    assert c.delete("/z") is None
    assert [x[0] for x in s.calls] == ["POST", "DELETE"]
    assert s.calls[0][2]["json"] == {"k": 1}


def test_401_raises_auth_rejected():
    c, _ = make(FakeResponse(401))
    with pytest.raises(AuthRejected):
        c.get("/x")


@pytest.mark.parametrize("status", [403, 404, 500])
def test_other_http_errors_raise_server_refused(status):
    c, _ = make(FakeResponse(status))
    with pytest.raises(ServerRefused) as caught:
        c.get("/x")
    assert caught.value.status == status
    assert not isinstance(caught.value, OSError)     # a local OSError is no server answer


@pytest.mark.parametrize("exc", [requests.exceptions.TooManyRedirects("loop"),
                                 requests.exceptions.InvalidURL("bad")])
def test_other_request_errors_raise_connection_lost(exc):
    c, _ = make(error=exc)
    with pytest.raises(ConnectionLost):
        c.get("/x")


@pytest.mark.parametrize("exc", [requests.exceptions.ReadTimeout("slow"),
                                 requests.exceptions.ConnectTimeout("slow"),
                                 requests.exceptions.ConnectionError("refused"),
                                 requests.exceptions.ChunkedEncodingError("cut"),
                                 requests.exceptions.ContentDecodingError("bad gzip")])
def test_timeout_and_connection_errors_raise_connection_lost(exc):
    c, _ = make(error=exc)
    with pytest.raises(ConnectionLost) as e:
        c.get("/x")
    assert not isinstance(e.value, CertificateRejected)


def test_certificate_failure_is_its_own_error():
    c, _ = make(error=requests.exceptions.SSLError("[SSL: CERTIFICATE_VERIFY_FAILED] bad"))
    with pytest.raises(CertificateRejected) as e:
        c.get("/x")
    assert isinstance(e.value, ConnectionLost)


def test_other_ssl_error_is_plain_connection_lost():
    c, _ = make(error=requests.exceptions.SSLError("handshake failure"))
    with pytest.raises(ConnectionLost) as e:
        c.get("/x")
    assert not isinstance(e.value, CertificateRejected)


def test_server_date_from_header():
    c, _ = make(FakeResponse(200, {}, {"Date": "Sun, 29 Nov 2026 18:05:00 GMT"}))
    assert c.server_date() is None
    c.get("/x")
    assert c.server_date() == datetime(2026, 11, 29, 18, 5, tzinfo=timezone.utc)


def test_check_server_accepts_12():
    sid, name, version = check_server(client_for("system_info_public.json"))
    assert sid and name and version.startswith("12.")


def test_check_server_rejects_10_11():
    with pytest.raises(ServerTooOld) as e:
        check_server(client_for("system_info_public_10_11.json"))
    assert e.value.version == "10.11.11"


def test_check_server_rejects_other_products():
    body = {"ProductName": "Emby Server", "ServerName": "E", "Version": "12.0.0", "Id": "i"}
    with pytest.raises(ServerTooOld) as e:
        check_server(make(FakeResponse(200, body))[0])
    assert e.value.server_name == "E"


def test_no_legacy_auth_anywhere():
    for module in (client_module, auth):
        source = inspect.getsource(module)
        assert "X-Emby" not in source and "api_key" not in source


def test_non_json_200_raises_connection_lost():
    response = FakeResponse(200, {})
    response.content = b"<html>proxy login</html>"

    def not_json():
        raise requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)
    response.json = not_json
    c, _ = make(response)
    with pytest.raises(ConnectionLost):
        c.get("/x")


def test_auth_header_uses_package_version():
    import jellybear
    c, s = make(FakeResponse(200, {}), token="tok")
    c.get("/x")
    assert 'Version="%s"' % jellybear.__version__ in s.calls[0][2]["headers"]["Authorization"]
    assert not hasattr(client_module, "ADDON_VERSION")


def test_check_server_on_a_list_body_is_too_old():
    with pytest.raises(ServerTooOld) as e:
        check_server(make(FakeResponse(200, [{"Version": "12.0.0"}]))[0])
    assert (e.value.server_name, e.value.version) == ("", "")


def test_a_post_may_wait_less_than_the_default():
    c, session = make(FakeResponse(204))
    c.post("/Sessions/Logout", timeout=(3, 5))
    c.post("/Sessions/Logout")
    assert [call[2]["timeout"] for call in session.calls] == [(3, 5), client_module.TIMEOUT]


def test_a_get_may_wait_less_than_the_default():
    c, session = make(FakeResponse(200, {}))
    c.get("/MediaSegments/I", timeout=(3, 5))
    c.get("/Items")
    assert [call[2]["timeout"] for call in session.calls] == [(3, 5), client_module.TIMEOUT]
