#!/usr/bin/env bash
# Safe push for generated files (dashboard HTML, heartbeat).
# Rebases on the latest origin/main before every push attempt and retries when
# another workflow pushed in the meantime. "-X theirs" during a rebase means
# "prefer the commit being replayed" (our freshly generated file), which is what
# we want for regenerated artifacts such as docs/index.html.
set -uo pipefail

BRANCH="${1:-main}"
MAX_ATTEMPTS=6

for attempt in $(seq 1 "$MAX_ATTEMPTS"); do
  if git pull --rebase --autostash -X theirs origin "$BRANCH"; then
    if git push origin "HEAD:${BRANCH}"; then
      echo "Push succeeded on attempt ${attempt}."
      exit 0
    fi
    echo "Push rejected on attempt ${attempt}/${MAX_ATTEMPTS} (concurrent commit). Retrying..."
  else
    echo "Rebase failed on attempt ${attempt}/${MAX_ATTEMPTS}. Aborting rebase and retrying..."
    git rebase --abort 2>/dev/null || true
  fi
  sleep $(( (RANDOM % 5) + 3 * attempt ))
done

echo "ERROR: could not push to ${BRANCH} after ${MAX_ATTEMPTS} attempts." >&2
exit 1
