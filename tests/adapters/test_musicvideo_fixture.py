"""The recorded Jellyfin answer for kdev's "Music Videos" library (tools/record_musicvideos.py).

Task 2 builds the music video DTO from this page; these tests pin what it holds.
"""
import json
from pathlib import Path

FIX = Path(__file__).parent.parent / "fixtures" / "jellyfin"


def _items():
    page = json.loads((FIX / "musicvideos_page.json").read_text(encoding="utf-8"))
    return {item["Name"]: item for item in page["Items"]}


def test_recorded_musicvideos():
    items = _items()
    assert set(items) == {"Kdev Clip One", "Kdev Clip Two", "Kdev Clip Three"}
    assert {item["Type"] for item in items.values()} == {"MusicVideo"}

    one, two, three = items["Kdev Clip One"], items["Kdev Clip Two"], items["Kdev Clip Three"]
    assert one["Artists"] == ["Neon Drift"]
    assert one["Album"] == "Afterglow Avenue"
    assert one["ProductionYear"] == 2019
    assert one["Genres"] == ["Synthwave"]
    assert {"Name": "Kdev Director", "Type": "Director"}.items() <= next(
        p for p in one["People"] if p["Type"] == "Director").items()

    assert sorted(two["Artists"]) == ["Kaito Mori", "Neon Drift"]
    assert sorted(a["Name"] for a in two["ArtistItems"]) == ["Kaito Mori", "Neon Drift"]
    assert not two.get("Album")

    assert three["Artists"] == ["Chrome Saints"]
    assert three["Album"] == "Signal Lost"
    assert [p["Name"] for p in three["People"] if p["Type"] == "Actor"] == ["Kdev Actor"]

