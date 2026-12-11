"""Run EDGE-BT-v1 over the stored EGX series (read-only) and write the report.

    python -m app.edge.backtest_run --egx-db /abs/platform.db --egx-data /abs/data --out /abs/dir

Reads validated TradingView EGX artifacts through the existing learning loader
(no network, no writes to the database). Writes ``edge_backtest.json`` and
``edge_backtest.md`` into ``--out``. Nothing is promoted; LIVE_MONEY=DISABLED.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.edge.backtest import run, summary_markdown


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--egx-db", required=True)
    parser.add_argument("--egx-data", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--build-revision", default=os.getenv("EGX_BUILD_REVISION"))
    args = parser.parse_args(argv)
    from app.learning import sources  # imported lazily: needs the full dependency set

    started = datetime.now(timezone.utc)
    series = sources.load_egx(args.egx_db, args.egx_data, None)
    print(f"loaded {len(series)} EGX series", file=sys.stderr, flush=True)
    report = run(series, progress=lambda message: print(message, file=sys.stderr, flush=True))
    report["generated_at"] = started.isoformat()
    report["build_revision"] = args.build_revision
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, text in (("edge_backtest.json", json.dumps(report, indent=1, sort_keys=True)),
                       ("edge_backtest.md", summary_markdown(report))):
        tmp = out / (name + ".tmp")
        tmp.write_text(text)
        os.replace(tmp, out / name)
    print(summary_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
