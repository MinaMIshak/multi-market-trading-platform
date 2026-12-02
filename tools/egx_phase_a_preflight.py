"""Read-only Phase-A refusal harness; never admits, publishes, or reviews.

Use the preserved rehearsal COPY, not an operational database. Successful basic
provenance checks still require separately retained authority/date/scope evidence.
"""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3

from app.data.egx_universe_input import check_retained_egid_input
from app.data.models import RawArtifactManifest


def inspect_input(copy_path, raw_path, ingestion_id, as_of):
    # mode=ro prevents accidental database creation; query_only is defense in depth.
    with closing(sqlite3.connect(Path(copy_path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        db.row_factory = sqlite3.Row
        row = db.execute('SELECT * FROM data_ingestions WHERE ingestion_id = ?',
                         (ingestion_id,)).fetchone()
    result = dict(contract='egx-phase-a-refusal-harness-v1', status='REFUSED',
                  publisher_exercised=False, review_created=False,
                  source_authority='NOT_ESTABLISHED',
                  membership_interpretation='NOT_ESTABLISHED', live_money=False)
    if row is None:
        return dict(result, reason='retained ingestion absent')
    try:
        manifest = RawArtifactManifest(**{key: row[key] for key in RawArtifactManifest.model_fields})
        completed = datetime.fromisoformat(row['completed_at']) if row['completed_at'] else None
        check_retained_egid_input(manifest, Path(raw_path).read_bytes(),
                                 status=row['status'], completed_at=completed, as_of=as_of)
    except ValueError as exc:
        return dict(result, reason=str(exc))
    return dict(result, reason='basic provenance only; independent authority, effective-date and population evidence required')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rehearsal-copy', required=True)
    parser.add_argument('--raw-path', required=True)
    parser.add_argument('--ingestion-id', required=True)
    parser.add_argument('--as-of', required=True, type=datetime.fromisoformat)
    args = parser.parse_args(argv)
    result = inspect_input(args.rehearsal_copy, args.raw_path, args.ingestion_id, args.as_of)
    print(json.dumps(result, sort_keys=True))
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
