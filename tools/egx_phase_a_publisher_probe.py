"""Exercise exact publisher requests on a memory backup with disposable raw output.

Request dates/hashes select existing admissions; they establish no authority.
No admission, observation or independent source review is created by this probe.
Existing raw evidence is never read or modified; this is publisher-only evidence.
"""
import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from app.data.egx_universe_publisher import publish_egx_universe
from app.data.raw_store import ImmutableRawStore
from app.storage.reference_repository import ReferenceRepository
from app.storage.security_master_repository import SecurityMasterRepository
from tools.egx_phase_a_pit_probe import MemoryDatabase


def probe(copy_path, snapshot_date, artifact_sha256):
    with closing(sqlite3.connect(Path(copy_path).resolve().as_uri() + '?mode=ro', uri=True)) as source:
        source.execute('PRAGMA query_only=ON')
        with closing(sqlite3.connect(':memory:')) as memory, TemporaryDirectory() as raw:
            source.backup(memory)
            memory.row_factory = sqlite3.Row
            database = MemoryDatabase(memory)
            references = ReferenceRepository(database, ImmutableRawStore(raw))
            master = SecurityMasterRepository(database)

            def reviews():
                return [tuple(row) for row in memory.execute(
                    "SELECT * FROM reference_artifacts WHERE contract='egx-source-review-v1' ORDER BY ingestion_id")]

            def raw_hashes():
                return {str(p.relative_to(raw)): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in sorted(Path(raw).rglob('*')) if p.is_file()}

            before_reviews = reviews()
            before_database = tuple(memory.iterdump())
            result = dict(contract='egx-phase-a-publisher-probe-v1',
                          target='MEMORY_BACKUP_AND_DISPOSABLE_RAW_ONLY',
                          requested_snapshot_date=snapshot_date.isoformat(),
                          requested_artifact_sha256=artifact_sha256,
                          membership_effective_date=None, source_authority='NOT_ESTABLISHED',
                          independent_review_exercised=False, live_money=False)
            result['foreign_keys'] = memory.execute('PRAGMA foreign_keys').fetchone()[0]
            attempts = []
            states = []
            for _ in range(2):
                try:
                    publication = publish_egx_universe(
                        security_master=master, references=references,
                        snapshot_date=snapshot_date, artifact_sha256=artifact_sha256)
                except (KeyError, ValueError) as exc:
                    attempts.append(dict(status='REFUSED', error_type=type(exc).__name__, reason=str(exc)))
                else:
                    attempts.append(dict(status='PUBLISHED_IN_DISPOSABLE_COPY', publication=asdict(publication)))
                states.append((tuple(memory.iterdump()), raw_hashes()))
            result.update(attempts=attempts, exact_retry=attempts[0] == attempts[1] and states[0] == states[1],
                          database_unchanged=before_database == states[-1][0],
                          source_review_count_before=len(before_reviews), source_review_count_after=len(reviews()),
                          source_reviews_unchanged=before_reviews == reviews(),
                          disposable_raw_hashes=states[-1][1])
            return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rehearsal-copy', required=True)
    parser.add_argument('--snapshot-date', required=True, type=date.fromisoformat)
    parser.add_argument('--artifact-sha256', required=True)
    args = parser.parse_args(argv)
    result = probe(args.rehearsal_copy, args.snapshot_date, args.artifact_sha256)
    print(json.dumps(result, sort_keys=True, default=str))
    return 0 if all(a['status'] == 'PUBLISHED_IN_DISPOSABLE_COPY' for a in result['attempts']) and result['exact_retry'] and result['source_reviews_unchanged'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
