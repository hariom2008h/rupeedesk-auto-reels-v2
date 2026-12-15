#!/usr/bin/env bash
# One post per slot window.
# Slots (UTC) = 03:37 08:37 11:37 13:37 17:37  (= 9:07, 14:07, 17:07, 19:07, 23:07 IST).
# If any OTHER run of post_reels.yml already finished successfully since the start of the
# current slot window, this run is a duplicate/late trigger -> skip. A failed run does not
# count, so a later trigger in the same window can retry.
# Writes skip=true|false to $GITHUB_OUTPUT.
#   FORCE=true            bypass the guard (manual testing)
#   FAKE_NOW / FAKE_RUNS  test overrides (epoch seconds / newline-separated ISO created_at)
set -uo pipefail

OUT="${GITHUB_OUTPUT:-/dev/stdout}"
if [ "${FORCE:-false}" = "true" ]; then
  echo "Guard bypassed (force=true)."; echo "skip=false" >> "$OUT"; exit 0
fi

SLOTS="03:37 08:37 11:37 13:37 17:37"
TOL=180   # seconds; a trigger that fires a little early still counts for its own slot
now="${FAKE_NOW:-$(date -u +%s)}"
latest=0
for back in 0 1; do
  day=$(date -u -d "@$((now - back*86400))" +%F)
  for t in $SLOTS; do
    ts=$(date -u -d "$day $t" +%s)
    if [ "$ts" -le $((now + TOL)) ] && [ "$ts" -gt "$latest" ]; then latest=$ts; fi
  done
done
window_start=$(date -u -d "@$((latest - TOL))" +%Y-%m-%dT%H:%M:%SZ)
echo "Current slot starts $(date -u -d "@$latest" +%FT%TZ); window starts $window_start"

if [ -n "${FAKE_RUNS+x}" ]; then
  recent=$(printf '%s\n' "$FAKE_RUNS" | awk -v w="$window_start" 'NF && $0 >= w' | wc -l)
else
  recent=$(gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/post_reels.yml/runs?status=success&per_page=30" \
    --jq "[.workflow_runs[] | select(.id != ${GITHUB_RUN_ID:-0}) | select(.created_at >= \"${window_start}\")] | length" 2>/dev/null || echo 0)
fi

if [ "${recent:-0}" -gt 0 ]; then
  echo "Another run already completed in this slot window -> skipping (one post per slot)."
  echo "skip=true" >> "$OUT"
else
  echo "skip=false" >> "$OUT"
fi
