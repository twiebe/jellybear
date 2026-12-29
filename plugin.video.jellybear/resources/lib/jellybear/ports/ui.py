"""What the app shows the user."""
from __future__ import annotations

from typing import List, Optional, Protocol, Sequence


class UiPort(Protocol):
    def progress(self, title: str, percent: int, text: str) -> None:
        """Show or update the background progress bar."""

    def progress_close(self) -> None: ...

    def notify(self, message: str) -> None:
        """A short notification under the add-on's name."""

    def ok(self, heading: str, text: str) -> None: ...

    def yesno(self, heading: str, text: str, default_yes: bool = False) -> bool:
        """True for yes. ``default_yes`` puts the focus on yes; back answers no."""

    def ask(self, heading: str, text: str, no_label: str, yes_label: str,
            default_yes: bool = False) -> Optional[bool]:
        """A yes/no dialog with its own button labels. True yes, False no, None back."""

    def choose(self, heading: str, text: str, no_label: str, yes_label: str,
               custom_label: str, default_yes: bool = False) -> int:
        """A dialog with three buttons: Kodi's answer, 1 yes, 2 the custom button, 0 no
        (also a dialog closed from outside), -1 back."""

    def select(self, heading: str, options: Sequence[str], preselect: int = -1,
               disabled: Sequence[int] = (), marked: Optional[Sequence[int]] = None) -> int:
        """Index of the chosen option, -1 for back. Disabled options show greyed out and
        are never returned. ``marked`` None: ``preselect`` focuses and marks a row. Given
        (may be empty): exactly those rows carry the marker and ``preselect`` only places
        the focus."""

    def multiselect(self, heading: str, options: Sequence[str],
                    preselect: Sequence[int] = ()) -> Optional[List[int]]:
        """The indexes ticked and confirmed, None for back. ``preselect``: ticked at the start."""

    def gone(self) -> None:
        """The title the menu was opened on is gone: close its info dialog, list the folder
        again."""

    def refresh(self) -> None:
        """List the open folder again."""

    def input(self, heading: str, default: str = "", hidden: bool = False) -> str:
        """The typed text; "" for back (Kodi cannot tell back from an empty entry)."""

    def wait_open(self, heading: str, text: str) -> None:
        """A modal progress dialog the user can cancel."""

    def wait_update(self, percent: int, text: str) -> bool:
        """Update it; True when the user cancelled."""

    def wait_close(self) -> None: ...
