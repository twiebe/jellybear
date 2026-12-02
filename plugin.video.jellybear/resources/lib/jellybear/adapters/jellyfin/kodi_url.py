"""Kodi's protocol options on the URLs Kodi opens itself (stream, subtitles, art)."""
from __future__ import annotations

NO_VERIFY = "verifypeer=false"


def for_kodi(url: str, verify_tls: bool) -> str:
    """``url`` as Kodi should open it. Kodi checks the server's certificate unless the
    URL says otherwise; options follow one ``|`` and are joined with ``&``. Other options
    stay; the certificate option is added or dropped, so a stored URL can be redone."""
    base, sep, options = url.partition("|")
    kept = [o for o in options.split("&") if o and o != NO_VERIFY] if sep else []
    if not verify_tls:
        kept.append(NO_VERIFY)
    return base + ("|" + "&".join(kept) if kept else "")
