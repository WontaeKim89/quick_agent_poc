#!/usr/bin/env bash
# Download + decrypt the screenshots of deploy-staging.yml action=capture.
#   infra/fetch-capture.sh [run-id]      (default: latest successful-or-failed capture run)
# Out: ~/e2e-reports/quick_agent_poc/<YYYYMMDD-HHMM>-staging-capture/*.png
# Key: ~/.config/wlagent/eval.key (same value as secret EVAL_KEY).
set -euo pipefail
REPO=$(gh repo view --json nameWithOwner -q .nameWithOwner)
latest() { # newest dispatch run that has a capture job
  gh run list -R "$REPO" -w deploy-staging.yml -e workflow_dispatch -L 20 --json databaseId --jq '.[].databaseId' |
    while read -r id; do
      if gh run view -R "$REPO" "$id" --json jobs --jq '.jobs[] | select(.conclusion != "skipped") | .name' | grep -qx capture; then echo "$id"; break; fi
    done
}
RUN=${1:-$(latest)}
[ -n "$RUN" ] || { echo "no capture run found" >&2; exit 1; }
KEY=${EVAL_KEY_FILE:-$HOME/.config/wlagent/eval.key}
OUT="$HOME/e2e-reports/quick_agent_poc/$(date +%Y%m%d-%H%M)-staging-capture"
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
gh run download -R "$REPO" "$RUN" -n capture -D "$TMP"
mkdir -p "$OUT"
openssl enc -d -aes-256-cbc -pbkdf2 -pass "file:$KEY" -in "$TMP/capture.tgz.enc" | tar -xzf - -C "$OUT"
echo "run $RUN -> $OUT"
ls -1 "$OUT"
