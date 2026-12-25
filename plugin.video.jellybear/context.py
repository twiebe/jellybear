"""The "Jellybear …" entry of Kodi's context menu, on library titles and Browse lines."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "lib"))

from jellybear.adapters.kodi import context_menu  # noqa: E402

if __name__ == "__main__":
    context_menu.run(sys.listitem)
