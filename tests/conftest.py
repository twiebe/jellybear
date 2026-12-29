import os
import socketserver
import sqlite3

import pytest

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs


@pytest.fixture(autouse=True)
def _reset_stubs():
    xbmc.reset()
    xbmcgui.reset()
    xbmcplugin.reset()
    xbmcaddon.Addon.SETTINGS.clear()
    xbmcvfs.PROFILE = None
    xbmcvfs.reset()
    yield
    xbmcvfs.PROFILE = None


_connect = sqlite3.connect


def _connect_without_fsync(*args, **kwargs):
    db = _connect(*args, **kwargs)
    timeout = kwargs.get("timeout", args[1] if len(args) > 1 else 5.0)
    try:
        # the pragma reads the schema: a database a test keeps locked must not wait for it
        db.execute("PRAGMA busy_timeout=0")
        db.execute("PRAGMA synchronous=OFF")
    except sqlite3.Error:
        pass
    finally:
        db.execute("PRAGMA busy_timeout=%d" % int(timeout * 1000))
    return db


@pytest.fixture(autouse=True)
def _no_fsync(request, monkeypatch):
    """The files of the tests are thrown away: waiting for the disk on every commit took most
    of the run. Not for the kdev tests, which open those of a running Kodi."""
    if "kdev" not in request.keywords:
        monkeypatch.setattr(sqlite3, "connect", _connect_without_fsync)
        monkeypatch.setattr(os, "fsync", lambda fd: None)


@pytest.fixture(autouse=True)
def _quick_shutdown(monkeypatch):
    """A server looks only every half second whether it should stop, and every test with a service
    waits for that."""
    monkeypatch.setattr(socketserver.BaseServer.serve_forever, "__defaults__", (0.01,))


@pytest.fixture
def kodi_profile(tmp_path):
    xbmcvfs.PROFILE = tmp_path
    return tmp_path
