#!/bin/sh
# Push the EDGE-SHADOW ledger and reports to the orphan branch `edge-shadow-ledger` (off-site copy).
# GitHub commit times are independent evidence that each decision existed before its entry close.
# Needs push rights for the host's GitHub key. Usage: sh tools/edge_ledger_backup.sh STATE_DIR
set -eu
OUT=$1
WORK=${EGX_WORK_REPO:-/home/egx-agent/work/egx-trading-platform-us}
BK="$OUT/backup-repo"
BRANCH=edge-shadow-ledger
exec 8>"$OUT/backup.lock"  # the shadow run and the health check both push
flock -w 300 8 || { echo "edge ledger backup lock busy" >&2; exit 75; }
if [ ! -d "$BK/.git" ]; then
  git init -q "$BK"
  git -C "$BK" checkout -q --orphan "$BRANCH"
  git -C "$BK" remote add origin "${EGX_EDGE_BACKUP_REMOTE:-$(git -C "$WORK" remote get-url origin)}"
  if git -C "$BK" fetch -q origin "$BRANCH" 2>/dev/null; then
    git -C "$BK" reset -q --soft FETCH_HEAD  # continue the existing remote history
  fi
fi
for f in ledger.jsonl shadow_report.md shadow_report.json status.json health.json release.log; do
  [ -f "$OUT/$f" ] && cp "$OUT/$f" "$BK/$f"
done
git -C "$BK" add -A
if ! git -C "$BK" diff --cached --quiet; then
  git -C "$BK" -c user.name=egx-edge-shadow -c user.email=egx-agent@localhost \
    commit -q -m "edge shadow ledger $(date -u +%FT%TZ)"
fi
git -C "$BK" push -q origin "HEAD:$BRANCH"
