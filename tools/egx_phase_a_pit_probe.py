"""Exercise the real PIT reader on an in-memory backup of a rehearsal copy.

The query date is a probe parameter, never evidence of effective membership.
Quality issues written by the reader exist only in the discarded memory DB.
Optional before/after clocks verify a retained review gate, never create a review
or certify source authority. Both queries use the same database backup.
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


def probe(copy_path, raw_root, query_date, as_of, *, before_review_as_of=None,
          expected_universe_id=None):
    if before_review_as_of is not None:
        if (before_review_as_of.tzinfo is None or as_of.tzinfo is None
                or before_review_as_of >= as_of or not expected_universe_id):
            raise ValueError('ordered aware review clocks and expected universe required')
    with closing(sqlite3.connect(Path(copy_path).resolve().as_uri() + '?mode=ro', uri=True)) as source:
        source.execute('PRAGMA query_only=ON')
        with closing(sqlite3.connect(':memory:')) as memory:
            source.backup(memory)
            memory.row_factory = sqlite3.Row
            references = ReferenceRepository(MemoryDatabase(memory), ImmutableRawStore(raw_root))
            review_rows_before = tuple(memory.execute(
                "SELECT * FROM reference_artifacts WHERE contract='egx-source-review-v1' ORDER BY ingestion_id"))
            before_result = None
            if before_review_as_of is not None:
                before_result = query(references, query_date, before_review_as_of)
                try:
                    before_ids = [row['ingestion_id'] for row, _ in references.records(
                        'egx-universe-v1', as_of=before_review_as_of, market_date=query_date)]
                except ValueError:
                    before_ids = []
                before_result['universe_ids'] = before_ids
            before = len(review_rows_before)
            result = dict(contract='egx-phase-a-pit-probe-v1', target='MEMORY_BACKUP_ONLY',
                          query_date=query_date.isoformat(), as_of=as_of.isoformat(),
                          membership_effective_date=None, publisher_exercised=False,
                          independent_review_exercised=False, live_money=False)
            result.update(query(references, query_date, as_of))
            after = memory.execute("SELECT count(*) FROM reference_artifacts WHERE contract='egx-source-review-v1'").fetchone()[0]
            result.update(source_review_count_before=before, source_review_count_after=after,
                          review_created=after != before)
            if before_result is not None:
                reviews_unchanged = review_rows_before == tuple(memory.execute(
                    "SELECT * FROM reference_artifacts WHERE contract='egx-source-review-v1' ORDER BY ingestion_id"))
                checks = dict(
                    before_review_refused=(before_result.get('reason') ==
                                           'source validation evidence unavailable'
                                           and before_result['status'] == 'REFUSED'),
                    after_review_available=(result['status'] == 'AVAILABLE'
                                            and bool(result.get('review_ids'))),
                    expected_universe_bound=(result.get('universe_ingestion_id') == expected_universe_id
                                             and before_ids == [expected_universe_id]),
                    reviews_unchanged=reviews_unchanged,
                )
                result.update(before_review=before_result, lifecycle_checks=checks,
                              lifecycle_status='PASS' if all(checks.values()) else 'INCOMPLETE_OR_FAILED',
                              acceptance_scope='RETAINED_REVIEW_TEMPORAL_GATE_ONLY',
                              authoritative_phase_a_closed=False)
            return result


def query(references, query_date, as_of):
    result = dict(query_date=query_date.isoformat(), as_of=as_of.isoformat())
    try:
        row, document, review_ids = references.universe(market_date=query_date, as_of=as_of)
    except ValueError as exc:
        result.update(status='REFUSED', reason=str(exc))
    else:
        result.update(status='AVAILABLE', universe_ingestion_id=row['ingestion_id'],
                      member_count=len(document.members), review_ids=list(review_ids))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rehearsal-copy', required=True)
    parser.add_argument('--raw-root', required=True)
    parser.add_argument('--query-date', required=True, type=date.fromisoformat)
    parser.add_argument('--as-of', required=True, type=datetime.fromisoformat)
    parser.add_argument('--before-review-as-of', type=datetime.fromisoformat)
    parser.add_argument('--expected-universe-id')
    args = parser.parse_args(argv)
    if bool(args.before_review_as_of) != bool(args.expected_universe_id):
        parser.error('--before-review-as-of and --expected-universe-id are required together')
    result = probe(args.rehearsal_copy, args.raw_root, args.query_date, args.as_of,
                   before_review_as_of=args.before_review_as_of,
                   expected_universe_id=args.expected_universe_id)
    print(json.dumps(result, sort_keys=True))
    if 'lifecycle_status' in result:
        return 0 if result['lifecycle_status'] == 'PASS' else 2
    return 2 if result['status'] == 'REFUSED' else 0


if __name__ == '__main__':
    raise SystemExit(main())
