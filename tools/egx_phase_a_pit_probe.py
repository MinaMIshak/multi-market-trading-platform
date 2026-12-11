"""Exercise the real PIT reader on an in-memory backup of a rehearsal copy.

The query date is a probe parameter, never evidence of effective membership.
Quality issues written by the reader exist only in the discarded memory DB.
"""
import argparse
from contextlib import closing
from datetime import date, datetime
import json
from pathlib import Path
import sqlite3

from app.data.raw_store import ImmutableRawStore
from app.storage.reference_repository import ReferenceRepository


class MemoryDatabase:
    def __init__(self, connection):
        connection.execute('PRAGMA foreign_keys=ON')
        if connection.execute('PRAGMA foreign_keys').fetchone()[0] != 1:
            raise ValueError('probe requires foreign-key enforcement')
        self.connection = connection

    def connect(self):
        return self.connection


def probe(copy_path, raw_root, query_date, as_of):
    with closing(sqlite3.connect(Path(copy_path).resolve().as_uri() + '?mode=ro', uri=True)) as source:
        source.execute('PRAGMA query_only=ON')
        with closing(sqlite3.connect(':memory:')) as memory:
            source.backup(memory)
            memory.row_factory = sqlite3.Row
            references = ReferenceRepository(MemoryDatabase(memory), ImmutableRawStore(raw_root))
            before = memory.execute("SELECT count(*) FROM reference_artifacts WHERE contract='egx-source-review-v1'").fetchone()[0]
            result = dict(contract='egx-phase-a-pit-probe-v1', target='MEMORY_BACKUP_ONLY',
                          query_date=query_date.isoformat(), as_of=as_of.isoformat(),
                          membership_effective_date=None, publisher_exercised=False,
                          independent_review_exercised=False, live_money=False)
            try:
                row, document, review_ids = references.universe(market_date=query_date, as_of=as_of)
            except ValueError as exc:
                result.update(status='REFUSED', reason=str(exc))
            else:
                result.update(status='AVAILABLE', universe_ingestion_id=row['ingestion_id'],
                              member_count=len(document.members), review_ids=list(review_ids))
            after = memory.execute("SELECT count(*) FROM reference_artifacts WHERE contract='egx-source-review-v1'").fetchone()[0]
            result.update(source_review_count_before=before, source_review_count_after=after,
                          review_created=after != before)
            return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rehearsal-copy', required=True)
    parser.add_argument('--raw-root', required=True)
    parser.add_argument('--query-date', required=True, type=date.fromisoformat)
    parser.add_argument('--as-of', required=True, type=datetime.fromisoformat)
    args = parser.parse_args(argv)
    result = probe(args.rehearsal_copy, args.raw_root, args.query_date, args.as_of)
    print(json.dumps(result, sort_keys=True))
    return 2 if result['status'] == 'REFUSED' else 0


if __name__ == '__main__':
    raise SystemExit(main())
