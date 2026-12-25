#!/bin/sh
# One kdev e2e file on one worker, the README routine in one go:
#   tools/kdev_run.sh WORKER FILE [-k EXPR]
# Seeds per file (Jellyfin up first: the seed signs in), stops when the seed fails, marks
# Nightcity's tour done, starts Kodi on the fresh profile and runs the file. Output and
# kodi.log go to $KDEV_OUT (default ./kdev-out).
set -u
W=$1; F=$2; shift 2
KDEV=${KDEV:-/workspaces/kodi-dev/kdev}
ROOT=$(dirname "$KDEV")/instances/$W
OUT=${KDEV_OUT:-kdev-out}
cd "$(dirname "$0")/.." || exit 1
mkdir -p "$OUT"
KODI=kodi-dev-$W-kodi-1
SEED=".venv/bin/python tools/kdev_seed.py --instance $W"

"$KDEV" -i "$W" up >/dev/null 2>&1 || { echo "kdev up failed" >&2; exit 1; }
docker rm -f "$KODI" >/dev/null 2>&1      # removed, not stopped: a restart loses sound
case $F in
    test_e2e.py|test_e2e_v02.py|test_e2e_v021.py|test_e2e_migration.py)
        $SEED --add tester:Movies --add nopass:Shows;;
    test_e2e_auth.py|test_e2e_second_user.py) $SEED --add tester:Movies;;  # Shows for the test's own user
    test_e2e_music.py) $SEED --add tester:Movies,Music --add nopass:Shows;;
    test_e2e_musicvideos.py|test_e2e_info.py)
        .venv/bin/python tools/kdev_musicvideos.py --instance "$W" &&
        $SEED --add "tester:Movies,Music Videos" --add nopass:Shows;;
    test_e2e_delete.py)
        .venv/bin/python tools/kdev_scratch.py --instance "$W" &&
        $SEED --add "tester:Movies,Scratch Movies,Scratch Shows=browse";;
    test_e2e_browse.py|test_e2e_browse_player.py|test_e2e_browse_state.py|test_e2e_picker.py|test_e2e_filter.py) $SEED --add "tester:Movies,Shows=browse,Music=browse";;
    test_e2e_playlist.py) $SEED --add "tester:Movies,Shows=browse,Music=browse" --add nopass;;
    test_e2e_back.py) $SEED --add "tester:Movies=browse,Music=browse" --add "nopass:Shows=browse";;
    # the module saves and restores a signed-in Jellybear: a fresh worker has none
    test_e2e_onboarding.py) $SEED --add tester:Movies;;
    *) true;;                               # the file prepares the worker itself
esac > "$OUT/$W-$F.seed.txt" 2>&1
# a failed seed leaves the last run's databases in place: tests would read stale rows
[ $? -eq 0 ] || { echo "seed failed, see $OUT/$W-$F.seed.txt" >&2; tail -3 "$OUT/$W-$F.seed.txt" >&2; exit 1; }

S=$ROOT/data/kodi/userdata/addon_data/skin.nightcity/settings.xml
if [ -f "$S" ] && ! grep -q '<setting id="nc.onboard"[^>]*>done<' "$S"; then
    if grep -q 'id="nc.onboard"' "$S"; then
        sed -i 's#<setting id="nc.onboard"[^<]*</setting>#<setting id="nc.onboard" type="string">done</setting>#' "$S"
    else
        sed -i 's#</settings>#    <setting id="nc.onboard" type="string">done</setting>\n</settings>#' "$S"
    fi
fi

"$KDEV" -i "$W" up >/dev/null 2>&1 || { echo "kdev up failed" >&2; exit 1; }
KDEV_INSTANCE=$W .venv/bin/pytest -m kdev -v "tests/kdev/$F" "$@" > "$OUT/$W-$F.txt" 2>&1
RC=$?
tail -3 "$OUT/$W-$F.txt"
LOG=$(find "$ROOT" -name kodi.log 2>/dev/null | head -1)
[ -n "$LOG" ] && cp "$LOG" "$OUT/$W-$F.kodi.log"
exit $RC
