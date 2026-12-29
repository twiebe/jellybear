#!/bin/sh
# The full kdev e2e, Kodi 21 and Kodi 22 side by side:
#   tools/kdev_full.sh [PYTEST ARGS]   e.g. --durations=10
# Builds both Kodi images first, one after the other (a build in a timed run cost 8 min), then
# three workers per Kodi (-0, -1, -2) take the files from one list, the longest first; every file
# seeds its worker itself. Onboarding needs jellyfin-kodi signed in, which only -2 has: its first.
# Output goes to $KDEV_OUT (default kdev-out/full-DATE), a summary to its summary.txt.
set -u
cd "$(dirname "$0")/.." || exit 1
KDEV=${KDEV:-/workspaces/kodi-dev/kdev}
export KDEV_OUT=${KDEV_OUT:-kdev-out/full-$(date +%Y%m%d-%H%M)}
mkdir -p "$KDEV_OUT"
FILES="test_e2e_v02.py test_e2e_music.py test_e2e_browse_state.py test_e2e_browse.py test_e2e_back.py
       test_e2e_info.py test_e2e_musicvideos.py test_e2e_v021.py test_e2e_picker.py test_e2e.py
       test_e2e_delete.py test_e2e_playlist.py test_e2e_filter.py test_e2e_browse_player.py test_e2e_auth.py"
WORKERS="jellybear-0 jellybear-1 jellybear-2 jellybear22-0 jellybear22-1 jellybear22-2"

t0=$(date +%s)
for W in $WORKERS; do
    "$KDEV" -i "$W" up >/dev/null 2>&1 || { echo "kdev up $W failed" >&2; exit 1; }
done
echo "images and workers up: $(( $(date +%s) - t0 )) s" > "$KDEV_OUT/summary.txt"

last() {    # the result line of one file, or why its seed stopped
    if [ -f "$KDEV_OUT/$1-$2.txt" ]; then tail -1 "$KDEV_OUT/$1-$2.txt" | tr -d '='
    else echo "no run: $(tail -1 "$KDEV_OUT/$1-$2.seed.txt" 2>/dev/null)"; fi
}

run() {     # run WORKER FILE [PYTEST ARGS]
    W=$1; F=$2; shift 2
    s=$(date +%s); tools/kdev_run.sh "$W" "$F" "$@" >/dev/null 2>&1; rc=$?
    echo "$W $F rc=$rc $(( $(date +%s) - s )) s: $(last "$W" "$F")"
}

lane() {    # lane WORKER [PYTEST ARGS]: files until none is left for this Kodi
    W=$1; shift
    case $W in *-2) run "$W" test_e2e_onboarding.py "$@";; esac
    for F in $FILES; do
        # mkdir takes a file once, whichever worker is first
        mkdir "$KDEV_OUT/taken/${W%-*}-$F" 2>/dev/null && run "$W" "$F" "$@"
    done
    docker rm -f "kodi-dev-$W-kodi-1" >/dev/null 2>&1
}

mkdir "$KDEV_OUT/taken" || exit 1      # a KDEV_OUT of its own per run
for W in $WORKERS; do lane "$W" "$@" > "$KDEV_OUT/lane-$W.txt" & done
wait
rm -r "$KDEV_OUT/taken"
{ for W in $WORKERS; do cat "$KDEV_OUT/lane-$W.txt"; done
  echo "total: $(( $(date +%s) - t0 )) s"; } >> "$KDEV_OUT/summary.txt"
cat "$KDEV_OUT/summary.txt"
! grep -q "rc=[1-9]" "$KDEV_OUT/summary.txt"
