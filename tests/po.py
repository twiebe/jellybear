"""Read the add-on's strings.po files the way Kodi does: msgstr, or msgid when empty."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Dict, Tuple

LANGUAGE = Path(__file__).resolve().parents[1] / "plugin.video.jellybear" / "resources" / "language"

_ENTRY = re.compile(r'msgctxt "#(\d+)"\s*\nmsgid "((?:[^"\\]|\\.)*)"\s*\nmsgstr "((?:[^"\\]|\\.)*)"')


def _unquote(text: str) -> str:
    return text.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def entries(language: str) -> Dict[int, Tuple[str, str]]:
    path = LANGUAGE / ("resource.language.%s" % language) / "strings.po"
    text = path.read_text(encoding="utf-8")
    return {int(m.group(1)): (_unquote(m.group(2)), _unquote(m.group(3)))
            for m in _ENTRY.finditer(text)}


def lookup(language: str) -> Callable[[int], str]:
    table = entries(language)

    def text(string_id: int) -> str:
        msgid, msgstr = table[string_id]
        return msgstr or msgid
    return text
