#!/bin/sh
# EDGE-SHADOW-v1 daily forward Paper/Shadow (LIVE_MONEY=DISABLED). Run as egx-agent after the 08:30 chain, Sun-Thu.
# Output: $EGX_STATE/edge-shadow/{ledger.jsonl,shadow_report.md,shadow_report.json}; log in run.log
set -eu
cd "$(dirname "$0")/.."
STATE=${EGX_STATE:-/home/egx-agent/er1-autopilot/state}
DB=${EGX_OPERATIONAL_DB:-/home/egx-agent/research-data/paper-shadow-operational/platform.db}
DATA=${EGX_OPERATIONAL_DATA:-/home/egx-agent/research-data/paper-shadow-operational/data}
PY=${EGX_PYTHON:-/home/egx-agent/work/egx-trading-platform-us/.venv/bin/python}
OUT="$STATE/edge-shadow"
REVISION=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)
mkdir -p "$OUT"
exec 9>"$OUT/shadow.lock"
flock -n 9 || { echo "edge shadow already running" >&2; exit 75; }
echo "$(date -u +%FT%TZ) START $REVISION" >> "$OUT/run.log"
if EGX_BUILD_REVISION="$REVISION" "$PY" -m app.edge.shadow_run --egx-db "$DB" --egx-data "$DATA" --state "$OUT" \
    2>> "$OUT/run.log"; then
  echo "$(date -u +%FT%TZ) END ok" >> "$OUT/run.log"
else
  code=$?
  echo "$(date -u +%FT%TZ) END exit=$code" >> "$OUT/run.log"
  tail -n 30 "$OUT/run.log" >&2
  exit "$code"
fi
