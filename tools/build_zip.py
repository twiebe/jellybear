#!/usr/bin/env python3
"""Build the installable zip: dist/plugin.video.jellybear-<version>.zip.

    python tools/build_zip.py [--out DIR]

The zip holds the plugin.video.jellybear/ folder, without Python caches.
"""
import argparse
import os
import xml.etree.ElementTree as ET
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ADDON_ID = "plugin.video.jellybear"
SKIP_DIRS = {"__pycache__"}
SKIP_SUFFIXES = (".pyc", ".pyo")


def build(out_dir: str = os.path.join(ROOT, "dist")) -> str:
    source = os.path.join(ROOT, ADDON_ID)
    version = ET.parse(os.path.join(source, "addon.xml")).getroot().get("version")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "%s-%s.zip" % (ADDON_ID, version))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for folder, dirs, files in os.walk(source):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(files):
                if name.endswith(SKIP_SUFFIXES):
                    continue
                full = os.path.join(folder, name)
                z.write(full, os.path.join(ADDON_ID, os.path.relpath(full, source)))
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=os.path.join(ROOT, "dist"))
    print(build(parser.parse_args().out))


if __name__ == "__main__":
    main()
