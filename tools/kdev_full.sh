#!/bin/sh
# The full kdev e2e, Kodi 21 and Kodi 22 side by side:
#   tools/kdev_full.sh [PYTEST ARGS]   e.g. --durations=10
# Builds both Kodi images first, one after the other (a build in a timed run cost 8 min),
# then runs one lane per Kodi: every seeded file on worker -0, onboarding on worker -2.
# Output goes to $KDEV_OUT (default kdev-out/full-DATE), a summary to its summary.txt.
set -u
cd "$(dirname "$0")/.." || exit 1
KDEV=${KDEV:-/workspaces/kodi-dev/kdev}
export KDEV_OUT=${KDEV_OUT:-kdev-out/full-$(date +%Y%m%d-%H%M)}
mkdir -p "$KDEV_OUT"
FILES="test_e2e_music.py test_e2e_v02.py test_e2e_browse.py test_e2e_browse_player.py test_e2e_browse_state.py test_e2e.py test_e2e_v021.py
       test_e2e_musicvideos.py test_e2e_info.py test_e2e_picker.py test_e2e_auth.py
       test_e2e_filter.py test_e2e_playlist.py test_e2e_delete.py test_e2e_back.py"

t0=$(date +%s)
for W in jellybear-0 jellybear22-0; do
    "$KDEV" -i "$W" up >/dev/null 2>&1 || { echo "kdev up $W failed" >&2; exit 1; }
done
echo "images and workers up: $(( $(date +%s) - t0 )) s" > "$KDEV_OUT/summary.txt"

last() {    # the result line of one file, or why its seed stopped
    if [ -f "$KDEV_OUT/$1-$2.txt" ]; then tail -1 "$KDEV_OUT/$1-$2.txt" | tr -d '='
    else echo "no run: $(tail -1 "$KDEV_OUT/$1-$2.seed.txt" 2>/dev/null)"; fi
}

lane() {    # lane MAIN_WORKER ONBOARDING_WORKER [PYTEST ARGS]
    M=$1; O=$2; shift 2
    for F in $FILES; do
        s=$(date +%s); tools/kdev_run.sh "$M" "$F" "$@" >/dev/null 2>&1; rc=$?
        echo "$M $F rc=$rc $(( $(date +%s) - s )) s: $(last "$M" "$F")"
    done
    docker rm -f "kodi-dev-$M-kodi-1" >/dev/null 2>&1
    s=$(date +%s); tools/kdev_run.sh "$O" test_e2e_onboarding.py "$@" >/dev/null 2>&1; rc=$?
    echo "$O test_e2e_onboarding.py rc=$rc $(( $(date +%s) - s )) s: $(last "$O" test_e2e_onboarding.py)"
    docker rm -f "kodi-dev-$O-kodi-1" >/dev/null 2>&1
}

lane jellybear-0 jellybear-2 "$@" > "$KDEV_OUT/lane-21.txt" &
lane jellybear22-0 jellybear22-2 "$@" > "$KDEV_OUT/lane-22.txt" &
wait
{ cat "$KDEV_OUT/lane-21.txt" "$KDEV_OUT/lane-22.txt"
  echo "total: $(( $(date +%s) - t0 )) s"; } >> "$KDEV_OUT/summary.txt"
cat "$KDEV_OUT/summary.txt"
! grep -q "rc=[1-9]" "$KDEV_OUT/summary.txt"
