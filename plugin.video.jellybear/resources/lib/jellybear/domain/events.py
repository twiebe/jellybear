from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Dict, Iterable, Optional

from .model import ItemRef, UserData


class ChangeKind(Enum):
    REMOVED = 3
    UPDATED = 2
    USERDATA = 1


@dataclass(frozen=True)
class Change:
    ref: ItemRef
    kind: ChangeKind
    user_data: Optional[UserData] = None


def coalesce(changes: Iterable[Change]) -> Dict[ItemRef, Change]:
    """One change per item, folded in order.

    REMOVED beats UPDATED, except an UPDATED after a REMOVED: the item came back (Jellyfin
    ids derive from the path, so a delete and re-add at the same path keep the id).
    USERDATA never beats either, but its user data rides on the surviving change, so play
    state is not held back behind metadata. Between equal kinds the later one wins.
    """
    out: Dict[ItemRef, Change] = {}
    for change in changes:
        old = out.get(change.ref)
        out[change.ref] = change if old is None else _fold(old, change)
    return out


def _fold(old: Change, new: Change) -> Change:
    if new.kind is ChangeKind.REMOVED:
        return new
    if new.kind is ChangeKind.USERDATA:
        if old.kind is ChangeKind.REMOVED:
            return old
        return replace(old, user_data=new.user_data if new.user_data is not None
                       else old.user_data)
    # UPDATED: replaces a REMOVED (the item came back) and keeps the latest user data
    if new.user_data is None and old.kind is not ChangeKind.REMOVED:
        return replace(new, user_data=old.user_data)
    return new
