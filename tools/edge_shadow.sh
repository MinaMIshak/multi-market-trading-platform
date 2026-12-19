#!/bin/sh
# EDGE-SHADOW-v1 daily forward Paper/Shadow (LIVE_MONEY=DISABLED).
# Cron (egx-agent, Sun-Thu, Cairo time): 10:30 run, 13:00 idempotent retry, from the pinned release:
#   sh /home/egx-agent/edge-releases/current/tools/edge_shadow.sh
# Output: $EGX_STATE/edge-shadow/{ledger.jsonl,shadow_report.*,status.json}; log in run.log.
# After the run: off-site ledger backup, status.json, optional Telegram message (app/edge/ops.py).
set -u
cd "$(dirname "$0")/.."
STATE=${EGX_STATE:-/home/egx-agent/er1-autopilot/state}
DB=${EGX_OPERATIONAL_DB:-/home/egx-agent/research-data/paper-shadow-operational/platform.db}
DATA=${EGX_OPERATIONAL_DATA:-/home/egx-agent/research-data/paper-shadow-operational/data}
PY=${EGX_PYTHON:-/home/egx-agent/work/egx-trading-platform-us/.venv/bin/python}
OUT="$STATE/edge-shadow"
REVISION=$(cat REVISION 2>/dev/null || git rev-parse HEAD 2>/dev/null || echo unknown)
mkdir -p "$OUT"
exec 9>"$OUT/shadow.lock"
flock -n 9 || { echo "edge shadow already running" >&2; exit 75; }
export PYTHONDONTWRITEBYTECODE=1
echo "$(date -u +%FT%TZ) START $REVISION" >> "$OUT/run.log"
EGX_BUILD_REVISION="$REVISION" "$PY" -m app.edge.shadow_run --egx-db "$DB" --egx-data "$DATA" --state "$OUT" \
  2>> "$OUT/run.log"
code=$?
# Write this run's status before the off-site copy, so edge-shadow-ledger carries this run's own result
# (a failed run included) instead of the previous run's. The backup result is then recorded locally.
"$PY" -m app.edge.ops status --state "$OUT" --code "$code" --revision "$REVISION" >> "$OUT/run.log" 2>&1
sh tools/edge_ledger_backup.sh "$OUT" >> "$OUT/run.log" 2>&1
backup=$?
"$PY" -m app.edge.ops status --state "$OUT" --code "$code" --backup-code "$backup" --revision "$REVISION" \
  >> "$OUT/run.log" 2>&1
"$PY" -m app.edge.ops notify-run --state "$OUT" >> "$OUT/run.log" 2>&1
echo "$(date -u +%FT%TZ) END exit=$code backup=$backup" >> "$OUT/run.log"
if [ "$code" -ne 0 ]; then
  tail -n 30 "$OUT/run.log" >&2
fi
exit "$code"
