import importlib.util
import os
import zipfile

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")


def _tool():
    spec = importlib.util.spec_from_file_location(
        "build_zip", os.path.join(ROOT, "tools", "build_zip.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_zip_holds_the_addon_folder_without_caches(tmp_path):
    cache = os.path.join(ROOT, "plugin.video.jellybear", "resources", "lib", "jellybear",
                         "__pycache__")
    os.makedirs(cache, exist_ok=True)
    stray = os.path.join(cache, "stray.cpython-313.pyc")
    open(stray, "wb").close()
    try:
        path = _tool().build(str(tmp_path))
    finally:
        os.unlink(stray)
    assert os.path.basename(path) == "plugin.video.jellybear-0.4.1~beta2.zip"
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
    assert "plugin.video.jellybear/addon.xml" in names
    assert "plugin.video.jellybear/icon.png" in names
    assert "plugin.video.jellybear/resources/lib/jellybear/composition.py" in names
    assert all(n.startswith("plugin.video.jellybear/") for n in names)
    assert not [n for n in names if "__pycache__" in n or n.endswith((".pyc", ".pyo"))]
