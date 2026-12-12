#!/bin/sh
# EDGE-BT-v1: one-shot EGX trade-level backtest on the stored operational series (read-only; LIVE_MONEY=DISABLED).
# Run on the host as egx-agent from the repository checkout:   sh tools/edge_backtest.sh
# Output: $EGX_STATE/edge-backtest/<UTC timestamp>/edge_backtest.{json,md}
set -eu
STATE=${EGX_STATE:-/home/egx-agent/er1-autopilot/state}
DB=${EGX_OPERATIONAL_DB:-/home/egx-agent/research-data/paper-shadow-operational/platform.db}
DATA=${EGX_OPERATIONAL_DATA:-/home/egx-agent/research-data/paper-shadow-operational/data}
PY=${EGX_PYTHON:-/home/egx-agent/work/egx-trading-platform-us/.venv/bin/python}
OUT="$STATE/edge-backtest/$(date -u +%Y%m%dT%H%M%SZ)"
REVISION=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)
mkdir -p "$OUT"
exec 9>"$STATE/learning.lock"
flock 9
for path in "$PY" "$DB" "$DATA"; do
  [ -e "$path" ] || { echo "missing: $path (set EGX_PYTHON / EGX_OPERATIONAL_DB / EGX_OPERATIONAL_DATA)" >&2; exit 2; }
done
echo "running EDGE-BT-v1 at $REVISION; log: $OUT/run.log"
if ! EGX_BUILD_REVISION="$REVISION" "$PY" -m app.edge.backtest_run --egx-db "$DB" --egx-data "$DATA" \
    --out "$OUT" 2> "$OUT/run.log"; then
  echo "FAILED; last log lines:" >&2
  tail -n 40 "$OUT/run.log" >&2
  exit 1
fi
echo "report: $OUT/edge_backtest.md"
