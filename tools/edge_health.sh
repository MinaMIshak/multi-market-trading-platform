#!/bin/sh
# EDGE-SHADOW-v1 health check; alerts via Telegram when not OK. Cron: 14:00 Sun-Thu, from the pinned release.
# Exit 0 OK, 1 WARN, 2 FAIL. Also catches "the cron never ran", which the run itself cannot report.
set -u
cd "$(dirname "$0")/.."
STATE=${EGX_STATE:-/home/egx-agent/er1-autopilot/state}
PY=${EGX_PYTHON:-/home/egx-agent/work/egx-trading-platform-us/.venv/bin/python}
PYTHONDONTWRITEBYTECODE=1 "$PY" -m app.edge.ops check --state "$STATE/edge-shadow" --notify
code=$?
# Push health.json off-site too; otherwise edge-shadow-ledger only ever shows the previous day's check.
if [ -d "$STATE/edge-shadow" ]; then
  sh tools/edge_ledger_backup.sh "$STATE/edge-shadow" >> "$STATE/edge-shadow/run.log" 2>&1 \
    || echo "edge ledger backup after health check failed" >&2
fi
exit "$code"
