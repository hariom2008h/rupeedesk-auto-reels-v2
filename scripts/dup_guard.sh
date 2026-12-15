#!/usr/bin/env bash
# Short duplicate-trigger guard: skip if ANOTHER run of post_reels.yml finished successfully
# in the last WINDOW_MIN minutes (default 1: only collapses simultaneous triggers; back-to-back Reels from the poller must NOT be skipped). Reels are posted when they are created (Apps
# Script poller), with the GitHub cron only as a fallback, so no fixed slot logic is needed.
# Writes skip=true|false to $GITHUB_OUTPUT.
#   FORCE=true            bypass (manual testing)
#   FAKE_NOW / FAKE_RUNS  test overrides (epoch seconds / newline-separated ISO created_at)
set -uo pipefail

OUT="${GITHUB_OUTPUT:-/dev/stdout}"
if [ "${FORCE:-false}" = "true" ]; then
  echo "Guard bypassed (force=true)."; echo "skip=false" >> "$OUT"; exit 0
fi

WINDOW_MIN="${WINDOW_MIN:-1}"
now="${FAKE_NOW:-$(date -u +%s)}"
cutoff=$(date -u -d "@$((now - WINDOW_MIN*60))" +%Y-%m-%dT%H:%M:%SZ)

if [ -n "${FAKE_RUNS+x}" ]; then
  recent=$(printf '%s\n' "$FAKE_RUNS" | awk -v w="$cutoff" 'NF && $0 >= w' | wc -l)
else
  recent=$(gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/post_reels.yml/runs?status=success&per_page=20" \
    --jq "[.workflow_runs[] | select(.id != ${GITHUB_RUN_ID:-0}) | select(.updated_at >= \"${cutoff}\")] | length" 2>/dev/null || echo 0)
fi

if [ "${recent:-0}" -gt 0 ]; then
  echo "Another run finished successfully in the last ${WINDOW_MIN} min -> duplicate trigger, skipping."
  echo "skip=true" >> "$OUT"
else
  echo "skip=false" >> "$OUT"
fi
