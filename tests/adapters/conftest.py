import os
import shutil
from types import SimpleNamespace

import pytest

from jellybear.adapters.kodi_db.schema import open_checked
from jellybear.adapters.kodi_db.video_writer import KodiVideoStore
from jellybear.adapters.mapping.store import SqliteMappingStore
from kodi_video_helpers import FIXTURES


@pytest.fixture(params=["MyVideos131.db", "MyVideos150.db"])
def db(request, tmp_path):
    path = str(tmp_path / request.param)
    shutil.copyfile(os.path.join(FIXTURES, request.param), path)
    jb_path = str(tmp_path / "jellybear.db")
    mapping = SqliteMappingStore(jb_path)
    conn, profile = open_checked(path)
    ns = SimpleNamespace(path=path, jb_path=jb_path, conn=conn, profile=profile, mapping=mapping)
    yield ns
    conn.close()
    mapping.close()


@pytest.fixture
def store(db):
    return KodiVideoStore(db.conn, db.profile, db.jb_path)
