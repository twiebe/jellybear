"""Jellybear default entry point: resolves play URLs through the router."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "lib"))

if __name__ == "__main__":
    # Kodi's clean calls once per show: answered before the router's imports
    from jellybear.adapters.kodi import check_exists
    if not check_exists.answer(sys.argv):
        from jellybear import composition, strings
        from jellybear.adapters.kodi import router
        composition.install_log_mask()
        router.run(sys.argv, int(sys.argv[1]), text=strings.browse_text)
