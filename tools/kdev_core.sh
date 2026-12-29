#!/bin/sh
# The kdev e2e before a release: what people use every day, on Kodi 21 and Kodi 22.
#   tools/kdev_core.sh [FILE ...]   FILE: a test file of what the release changed, run whole
# Three workers per Kodi (-0, -1, -2), each takes its core tests and then files from the list.
# Everything there is: tools/kdev_full.sh. Output and summary as there, in kdev-out/core-DATE.
set -u
cd "$(dirname "$0")/.." || exit 1
KDEV=${KDEV:-/workspaces/kodi-dev/kdev}
export KDEV_OUT=${KDEV_OUT:-kdev-out/core-$(date +%Y%m%d-%H%M%S)}
mkdir -p "$KDEV_OUT/taken" || exit 1
MORE="$*"
WORKERS="jellybear-0 jellybear-1 jellybear-2 jellybear22-0 jellybear22-1 jellybear22-2"

t0=$(date +%s)
for W in $WORKERS; do
    "$KDEV" -i "$W" up >/dev/null 2>&1 || { echo "kdev up $W failed" >&2; exit 1; }
done
echo "images and workers up: $(( $(date +%s) - t0 )) s" > "$KDEV_OUT/summary.txt"

run() {     # run WORKER FILE [PYTEST ARGS]
    W=$1; F=$2; shift 2
    s=$(date +%s); tools/kdev_run.sh "$W" "$F" "$@" >/dev/null 2>&1; rc=$?
    if [ -f "$KDEV_OUT/$W-$F.txt" ]; then last=$(tail -1 "$KDEV_OUT/$W-$F.txt" | tr -d '=')
    else last="no run: $(tail -1 "$KDEV_OUT/$W-$F.seed.txt" 2>/dev/null)"; fi
    echo "$W $F rc=$rc $(( $(date +%s) - s )) s: $last"
}

lane() {
    W=$1
    case $W in
        *-0) run "$W" test_e2e.py -k "synced or foreign or play_starts or stop_writes or server_change";;
        *-1) run "$W" test_e2e_browse.py -k "root_shows or show_tree or episode_plays";;
        *-2) run "$W" test_e2e_music.py -k "library_synced or song_plays";;
    esac
    for F in $MORE; do
        F=$(basename "$F")
        # mkdir takes a file once, whichever worker is first
        mkdir "$KDEV_OUT/taken/${W%-*}-$F" 2>/dev/null && run "$W" "$F"
    done
    docker rm -f "kodi-dev-$W-kodi-1" >/dev/null 2>&1
}

for W in $WORKERS; do lane "$W" > "$KDEV_OUT/lane-$W.txt" & done
wait
rm -r "$KDEV_OUT/taken"
{ for W in $WORKERS; do cat "$KDEV_OUT/lane-$W.txt"; done
  echo "total: $(( $(date +%s) - t0 )) s"; } >> "$KDEV_OUT/summary.txt"
cat "$KDEV_OUT/summary.txt"
! grep -q "rc=[1-9]" "$KDEV_OUT/summary.txt"
