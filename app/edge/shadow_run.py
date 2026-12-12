"""Daily EDGE-SHADOW-v1 job: append forward decisions to the ledger and write the report.

    python -m app.edge.shadow_run --egx-db /abs/platform.db --egx-data /abs/data --state /abs/edge-shadow
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from app.edge.shadow import markdown, run_daily


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--egx-db", required=True)
    parser.add_argument("--egx-data", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--build-revision", default=os.getenv("EGX_BUILD_REVISION"))
    args = parser.parse_args(argv)
    from app.learning import sources

    state = Path(args.state)
    state.mkdir(parents=True, exist_ok=True)
    ledger_path = state / "ledger.jsonl"
    lines = ledger_path.read_text().splitlines() if ledger_path.exists() else []
    added, rep = run_daily(sources.load_egx(args.egx_db, args.egx_data, None), lines,
                           revision=args.build_revision)
    if added:
        with ledger_path.open("a") as handle:  # append-only; the hash chain detects edits
            handle.write("\n".join(added) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    for name, text in (("shadow_report.json", json.dumps(rep, indent=1, sort_keys=True)),
                       ("shadow_report.md", markdown(rep))):
        tmp = state / (name + ".tmp")
        tmp.write_text(text)
        os.replace(tmp, state / name)
    print(markdown(rep))
    print(f"ledger: +{len(added)} records", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
