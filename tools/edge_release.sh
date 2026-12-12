#!/bin/sh
# Create an immutable EDGE release and point $ROOT/current at it (LIVE_MONEY=DISABLED).
# Run as egx-agent:  sh tools/edge_release.sh [REVISION]   (works from the work checkout or from a release)
# Weekly cron (Sun 09:00) runs it from edge-releases/current to deploy the latest tested revision.
# Default revision: origin/agent/er1c-free-acquisition. Rollback: run again with the older revision.
# The release is a clean `git archive` (no local edits), tested before the switch, then made read-only.
set -eu
cd "${EGX_WORK_REPO:-/home/egx-agent/work/egx-trading-platform-us}"
ROOT=${EGX_EDGE_RELEASES:-/home/egx-agent/edge-releases}
PY=${EGX_PYTHON:-/home/egx-agent/work/egx-trading-platform-us/.venv/bin/python}
BRANCH=agent/er1c-free-acquisition
git fetch -q origin "$BRANCH"
REV=$(git rev-parse --verify "${1:-origin/$BRANCH}^{commit}")
DIR="$ROOT/$REV"
mkdir -p "$ROOT"
if [ ! -d "$DIR" ]; then
  TMP="$ROOT/.tmp-$REV-$$"
  mkdir -p "$TMP"
  git archive "$REV" | tar -x -C "$TMP"
  echo "$REV" > "$TMP/REVISION"
  if ! (cd "$TMP" && PYTHONDONTWRITEBYTECODE=1 "$PY" -m pytest -q -p no:cacheprovider \
        tests/test_edge_backtest.py tests/test_edge_shadow.py tests/test_edge_ops.py); then
    rm -rf "$TMP"
    echo "edge tests failed at $REV; current release unchanged" >&2
    exit 1
  fi
  chmod -R a-w "$TMP"
  mv "$TMP" "$DIR"
fi
if [ "$(readlink "$ROOT/current" 2>/dev/null)" = "$DIR" ]; then
  echo "current already $REV"
  exit 0
fi
ln -sfn "$DIR" "$ROOT/current.tmp"
mv -T "$ROOT/current.tmp" "$ROOT/current"
echo "current -> $REV"
