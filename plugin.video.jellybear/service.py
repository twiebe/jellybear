"""Jellybear service entry point: build everything, then run the loop on this thread."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "lib"))

from jellybear import composition, log  # noqa: E402

if __name__ == "__main__":
    try:
        composition.run_service()
    except Exception:  # Kodi shows nothing useful for a dead service: log it
        log.get("service").exception("service failed")
