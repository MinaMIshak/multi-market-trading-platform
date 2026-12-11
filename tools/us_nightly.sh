#!/bin/sh
# US daily chain (Paper/Shadow only; LIVE_MONEY=DISABLED).
#
# Run from a pinned release directory as egx-agent after the NYSE close:
# cron 06:15 Africa/Cairo, Tuesday-Saturday (processing the Monday-Friday
# session that closed overnight). US data and state are separate from EGX.
#   1. US universe, NYSE session verification, daily acquisition, cross-check,
#      US-RANK-v1 ranking, US Paper/Shadow candidates and lifecycles (app.us_run);
#      the collected universe summary is also retained write-once in the US
#      universe history store (new-listing baseline history, us-universe-retention-v1).
#      Retention status is reported in us-ranking.json; a refusal never stops ranking.
#      The new-listing job (app.us.new_listing_job) is NOT scheduled here.
#   2. research context refresh (app.context.run)
#   3. verified runtime snapshot publication with every report (shared publish lock)
# Every exit code is logged; a failed step never fabricates downstream evidence.
set -u
STATE=${EGX_STATE:-/home/egx-agent/er1-autopilot/state}
DB=${EGX_OPERATIONAL_DB:-/home/egx-agent/research-data/paper-shadow-operational/platform.db}
DATA=${EGX_OPERATIONAL_DATA:-/home/egx-agent/research-data/paper-shadow-operational/data}
USDATA=${EGX_US_DATA:-/home/egx-agent/research-data/us-paper-shadow/data}
USUNIVERSE=${EGX_US_UNIVERSE_STORE:-$STATE/us-universe-history}
PY=${EGX_PYTHON:-/home/egx-agent/work/egx-trading-platform-us/.venv/bin/python}
TVPY=${EGX_TV_PYTHON:-/home/egx-agent/research-data/paper-shadow-operational/tooling/tradingview-venv/bin/python}
REVISION=${EGX_BUILD_REVISION:-unknown}
LOGDIR="$STATE/us-nightly"
mkdir -p "$LOGDIR"
LOG="$LOGDIR/$(TZ=Africa/Cairo date +%Y%m%d).log"
exec 9>"$LOGDIR/us-nightly.lock"
if ! flock -n 9; then
  echo "$(date -u +%FT%TZ) LOCKED" >> "$LOG"
  exit 75
fi
step() {
  name=$1; shift
  echo "$(date -u +%FT%TZ) START $name" >> "$LOG"
  "$@" >> "$LOG" 2>&1
  code=$?
  echo "$(date -u +%FT%TZ) END $name exit=$code" >> "$LOG"
  return 0
}
# US universe history store: created owner-writable only (umask 022). An existing
# directory is never chmod-ed or replaced; the store itself refuses a symlinked or
# group/world-writable directory (DIRECTORY_UNSAFE), reported in us-ranking.json.
# A non-absolute store path is not passed (us_run would reject it and skip ranking).
case $USUNIVERSE in
  /*)
    if ! (umask 022 && mkdir -p "$USUNIVERSE") >> "$LOG" 2>&1; then
      echo "$(date -u +%FT%TZ) UNIVERSE_STORE_UNAVAILABLE $USUNIVERSE" >> "$LOG"
    fi
    set -- --universe-store "$USUNIVERSE"
    ;;
  *)
    echo "$(date -u +%FT%TZ) UNIVERSE_STORE_NOT_ABSOLUTE retention not configured" >> "$LOG"
    set --
    ;;
esac
step us_run "$PY" -m app.us_run --data-root "$USDATA" --state "$STATE/us" --tv-python "$TVPY" --size 500 "$@"
step context "$PY" -m app.context.run --data-root "$DATA" --report "$STATE/context/context-report.json" \
  --macro-report "$STATE/macro/macro-context.json" --tv-python "$TVPY"
# Daily US learning only (US models/state; the EGX section of the report is kept as last written).
step learning_us flock "$STATE/learning.lock" "$PY" -m app.learning.daily --state "$STATE/learning" \
  --report "$STATE/learning/learning-report.json" \
  --us-data "$USDATA" --us-report "$STATE/us/us-ranking.json" \
  --context-report "$STATE/context/context-report.json" --build-revision "$REVISION"
step publish flock "$STATE/publish.lock" "$PY" tools/publish_runtime_snapshot.py publish --db "$DB" \
  --snapshots-root "$STATE/snapshots" --pointer "$STATE/public-bundle.json" --build-revision "$REVISION" \
  --scan-history "$STATE/egx-scan/egx-scan-history.json" \
  --calendar-maintenance-status "$STATE/egx-calendar-maintenance/last-run.json" \
  --ranking-report "$STATE/egx-ranking/egx-ranking.json" \
  --macro-report "$STATE/macro/macro-context.json" \
  --context-report "$STATE/context/context-report.json" \
  --us-ranking-report "$STATE/us/us-ranking.json" \
  --egx-experiment-report "$STATE/egx-experiment/egx-experiment.json" \
  --learning-report "$STATE/learning/learning-report.json"
echo "$(date -u +%FT%TZ) CHAIN_DONE live_money=DISABLED" >> "$LOG"
