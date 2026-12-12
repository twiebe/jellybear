import json

from jellybear.adapters.playlist_types import FilePlaylistTypes


def test_types_survive_a_new_instance(tmp_path):
    path = tmp_path / "data" / "playlist_types.json"
    FilePlaylistTypes(str(path)).put({"c1/a": "Audio"})
    types = FilePlaylistTypes(str(path))
    assert types.get("c1/a") == "Audio"
    assert types.get("c1/b") is None
    types.put({"c1/b": "Video"})
    assert json.loads(path.read_text()) == {"c1/a": "Audio", "c1/b": "Video"}


def test_a_broken_file_reads_as_empty(tmp_path):
    path = tmp_path / "playlist_types.json"
    path.write_text("{nope")
    types = FilePlaylistTypes(str(path))
    assert types.get("c1/a") is None
    types.put({"c1/a": "Audio"})
    assert json.loads(path.read_text()) == {"c1/a": "Audio"}


def test_nothing_found_writes_nothing(tmp_path):
    path = tmp_path / "playlist_types.json"
    FilePlaylistTypes(str(path)).put({})
    assert not path.exists()
