# Development

## Unit tests

    python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
    .venv/bin/pytest            # runs without Kodi
    .venv/bin/pytest -m kdev    # needs a running kodi-dev worker, see below

## End to end in kodi-dev

The `kdev` tests run against a worker of kodi-dev (`/workspaces/kodi-dev`) with this checkout
mounted as the add-on, one pool per Kodi version:

    cd /workspaces/kodi-dev
    KDEV_POOL=jellybear ./kdev pool up 1 --addon /workspaces/jellybear/plugin.video.jellybear
    KDEV_POOL=jellybear22 KDEV_KODI=22 ./kdev pool up 1 --addon /workspaces/jellybear/plugin.video.jellybear

Sign each worker in with two connections: `tester` with Movies and `nopass` with Shows
(each `--add USER[:LIB,LIB…]` is one connection with its own device id; without `--add` it
is `tester:Movies,Shows`). The seed sets the worker Jellyfin's `LibraryUpdateDuration` to 2 s,
so metadata edits reach Kodi without the 30 s wait. It also sets Kodi's video and music databases back to the pool's
template: Jellybear leaves alone the rows of a connection the new `jellybear.db` never
knew. It refuses the shared `pool-*` workers. Kodi must be stopped while the profile is
written; remove its container rather than only stopping it, since a restarted container
comes up without sound and every playback then waits 10 s. `kdev down` would stop Jellyfin
too, which the seed needs:

    docker stop kodi-dev-jellybear-0-kodi-1 && docker rm kodi-dev-jellybear-0-kodi-1
    .venv/bin/python tools/kdev_seed.py --instance jellybear-0 --add tester:Movies --add nopass:Shows
    /workspaces/kodi-dev/kdev -i jellybear-0 up

Each e2e file needs its own seed. Seed again before each file. The `--add` values below
replace the ones in the command above:

- `test_e2e.py`, `test_e2e_v02.py` and `test_e2e_v021.py`:
  `--add tester:Movies --add nopass:Shows`.
- `test_e2e_music.py`: `--add tester:Movies,Music --add nopass:Shows`. Run it right after
  the seed: it compares against the pool's music database, which the seed copies in.
- `test_e2e_musicvideos.py`: first `tools/kdev_musicvideos.py --instance NAME`, then the seed
  with `--add "tester:Movies,Music Videos" --add nopass:Shows`.
- `test_e2e_info.py`: as `test_e2e_musicvideos.py`.
- `test_e2e_browse.py`, `test_e2e_browse_state.py`, `test_e2e_picker.py`, `test_e2e_filter.py`
  and `test_e2e_playlist.py`:
  `--add "tester:Movies,Shows=browse,Music=browse"`.
- `test_e2e_delete.py`: first `tools/kdev_scratch.py --instance NAME` (two libraries under
  Jellyfin's config folder, the only place in kodi-dev where Jellyfin may delete files), then
  the seed with `--add "tester:Movies,Scratch Movies,Scratch Shows=browse"`.
- `test_e2e_migration.py`: only on `jellybear-1` and `jellybear22-1`, the workers with
  Jellyfin for Kodi signed in. It prepares the worker itself. Run its tests in file order. It is skipped while
  `jellyfin_kodi_move.MOVE_ENABLED` is off.
- `test_e2e_onboarding.py`: no seed; only on `jellybear-2` and `jellybear22-2`, with Jellyfin
  for Kodi signed in. It seeds Jellybear with no connection itself and puts the worker back
  at the end. Run its tests in file order. `KDEV_SCREENSHOTS=DIR` keeps the screenshots of
  the welcome and the check there.

Then, from this checkout, one file at a time:

    KDEV_INSTANCE=jellybear-0 .venv/bin/pytest -m kdev -v tests/kdev/test_e2e_music.py
    KDEV_INSTANCE=jellybear22-0 .venv/bin/pytest -m kdev -v tests/kdev/test_e2e_music.py

Run the Kodi 21 and the Kodi 22 worker one after the other, not at the same time.

`tools/kdev_run.sh WORKER FILE [-k EXPR]` does all of this for one file: it starts the worker
so the seed reaches Jellyfin, removes Kodi, seeds as listed above, stops when the seed fails,
marks Nightcity's tour done, starts Kodi and runs the file. Output and kodi.log go to
`kdev-out/`.

Before a release `tools/kdev_core.sh [FILE ...]` is enough: sync, playback, browsing and music on
both Kodis (about a minute and a half), then the files named, those of what changed.

`tools/kdev_full.sh [PYTEST ARGS]` runs every file on three workers per Kodi version (-0, -1,
-2, onboarding on -2), about 15 min; under that load a test may time out and pass on its own. A summary lands in
`kdev-out/full-DATE/summary.txt`.

The workers run Nightcity from its live checkout. When that skin shows its tour at start,
the tour covers every window the tests open and they time out. Mark it done in the worker's
`addon_data/skin.nightcity/settings.xml` (`nc.onboard` set to `done`) while Kodi is stopped.

The service loads its code at Kodi's start: after a change, remove the Kodi container and
`kdev up` again, as above (Kodi 22 kept the old code over a plain `kdev restart`). Tests
that remove the `nopass` connection add it back where a later test needs it.

## Build

    python tools/build_zip.py        # dist/plugin.video.jellybear-<version>.zip

Releases go out through the twiebe Kodi repository (`make release-jellybear` there), from
`main`.

## Icon

    pip install playwright && playwright install chromium
    python tools/make_icon.py

Writes `docs/logo/jellybear-a-jelly-*.svg` and renders the add-on's `icon.png` from them.
