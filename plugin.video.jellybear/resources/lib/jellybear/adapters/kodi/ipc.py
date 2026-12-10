"""Loopback IPC between the plugin process and the service: one JSON line in, one out."""
from __future__ import annotations

import hmac
import json
import secrets
import socket
import socketserver
import threading
from typing import Callable, Optional

import xbmcgui

from jellybear import log

_LOG = log.get("ipc")
PORT_PROP = "jellybear.ipc.port"
TOKEN_PROP = "jellybear.ipc.token"
_MAX_LINE = 1 << 20           # a request
MAX_BROWSE_ANSWER = 64 << 20  # a browse answer: a whole playlist can pass 1 MiB
READ_TIMEOUT = 5.0


class IpcError(Exception):
    """The service could not be reached or answered badly."""


class IpcServiceDown(IpcError):
    """No service runs: no port published, or nothing listens on it."""


class IpcTimeout(IpcError):
    """The service runs but did not answer in time."""


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class IpcServer:
    def __init__(self, handler: Callable[[dict], dict]):
        self._handler = handler
        self._token = secrets.token_hex(16)
        self._server = None
        self._thread = None
        self.port = 0

    def start(self) -> None:
        outer = self

        class Handle(socketserver.StreamRequestHandler):
            timeout = READ_TIMEOUT

            def handle(self):
                outer._serve(self.rfile, self.wfile)

        self._server = _Server(("127.0.0.1", 0), Handle)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, name="jellybear-ipc",
                                        daemon=True)
        self._thread.start()
        win = xbmcgui.Window(10000)
        win.setProperty(PORT_PROP, str(self.port))
        win.setProperty(TOKEN_PROP, self._token)

    def stop(self) -> None:
        win = xbmcgui.Window(10000)
        win.clearProperty(PORT_PROP)
        win.clearProperty(TOKEN_PROP)
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(5)
            self._thread = None

    def _serve(self, rfile, wfile) -> None:
        try:
            msg = json.loads(rfile.readline(_MAX_LINE).decode("utf-8"))
            if not isinstance(msg, dict):
                raise ValueError("not an object")
        except Exception:
            answer = {"ok": False, "error": "bad request"}
        else:
            token = msg.pop("token", "")
            if not isinstance(token, str) or not hmac.compare_digest(
                    token.encode("utf-8"), self._token.encode("utf-8")):
                answer = {"ok": False, "error": "denied"}
            else:
                try:
                    answer = self._handler(msg)
                except Exception as exc:
                    _LOG.error("handler failed for op %s: %s", msg.get("op"), type(exc).__name__)
                    answer = {"ok": False, "error": "failed"}
        wfile.write((json.dumps(answer) + "\n").encode("utf-8"))
        wfile.flush()


def request(msg: dict, timeout: float = 5.0, max_answer: int = _MAX_LINE) -> dict:
    win = xbmcgui.Window(10000)
    port, token = win.getProperty(PORT_PROP), win.getProperty(TOKEN_PROP)
    if not port or not token:
        raise IpcServiceDown("service not running")
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall((json.dumps(dict(msg, token=token)) + "\n").encode("utf-8"))
            with sock.makefile("rb") as reader:
                line = reader.readline(max_answer)
        answer = json.loads(line.decode("utf-8"))
    except ConnectionRefusedError:
        raise IpcServiceDown("service not running")
    except socket.timeout:
        raise IpcTimeout("service did not answer in %s s" % timeout)
    except (OSError, ValueError) as exc:
        raise IpcError("ipc failed: %s" % type(exc).__name__)
    if not isinstance(answer, dict):
        raise IpcError("bad answer")
    return answer


def resolve_handler(service, before_play: Optional[Callable[[str, str, str], None]] = None
                    ) -> Callable[[dict], dict]:
    """IPC handler for op "resolve"; the service wires this into IpcServer.
    ``before_play(connection_id, item_id, url)`` runs before the answer goes back, while
    Kodi waits for the URL (the bookmarks of that URL)."""
    def handle(msg: dict) -> dict:
        if msg.get("op") != "resolve":
            return {"ok": False, "error": "unknown op"}
        cid, item_id = str(msg.get("connection_id", "")), str(msg.get("item_id", ""))
        resolved = service.resolve(cid, item_id)
        if before_play is not None:
            before_play(cid, item_id, resolved.url)
        return {"ok": True, "resolved": resolved.to_json()}
    return handle
