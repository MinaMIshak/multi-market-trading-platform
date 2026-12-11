"""Exercise exact publisher requests on a memory backup with disposable raw output.

Request dates/hashes select existing admissions; they establish no authority.
No admission, observation or independent source review is created by this probe.
Existing raw evidence is never read or modified. PIT checks use disposable output.
"""
import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, timezone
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
            result = dict(contract='egx-phase-a-publisher-probe-v2',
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
            # Bind publisher return values to persisted reference/ingestion rows.
            result['published_artifacts'] = []
            for attempt in attempts:
                if attempt['status'] != 'PUBLISHED_IN_DISPOSABLE_COPY':
                    continue
                publication = attempt['publication']
                rows = memory.execute(
                    "SELECT r.ingestion_id, r.contract, r.effective_date, d.sha256 "
                    "FROM reference_artifacts r JOIN data_ingestions d USING (ingestion_id) "
                    "WHERE r.ingestion_id=?", (publication['ingestion_id'],)).fetchall()
                bound = len(rows) == 1 and (
                    rows[0]['contract'] == 'egx-universe-v1'
                    and rows[0]['effective_date'] == snapshot_date.isoformat()
                    and rows[0]['sha256'] == publication['universe_sha256'])
                result['published_artifacts'].append(dict(
                    rows=[dict(row) for row in rows], exact_binding=bound))
            result['pit_after_publication'] = dict(status='NOT_EXERCISED', reason='no successful publication')
            # Match the real reader's dated-universe and review-subject scope.
            # Unrelated reviews need no raw bytes for this query. Relevant reviews
            # still cannot be checked with this disposable raw store.
            relevant_reviews = memory.execute(
                "SELECT review.ingestion_id FROM reference_artifacts review "
                "JOIN reference_artifacts universe "
                "ON review.subject_ingestion_id=universe.ingestion_id "
                "WHERE review.contract='egx-source-review-v1' "
                "AND universe.contract='egx-universe-v1' AND universe.effective_date=? "
                "ORDER BY review.ingestion_id", (snapshot_date.isoformat(),)).fetchall()
            result['pit_relevant_review_ids'] = [row[0] for row in relevant_reviews]
            if result['published_artifacts'] and relevant_reviews:
                result['pit_after_publication']['reason'] = 'dated universe has existing reviews; source raw unavailable'
            if result['published_artifacts'] and not relevant_reviews:
                as_of = datetime.now(timezone.utc)
                pit = dict(as_of=as_of.isoformat(), query_date=snapshot_date.isoformat())
                try:
                    row, document, review_ids = references.universe(
                        market_date=snapshot_date, as_of=as_of)
                except ValueError as exc:
                    pit.update(status='REFUSED', reason=str(exc))
                else:
                    pit.update(status='AVAILABLE', ingestion_id=row['ingestion_id'],
                               member_count=len(document.members), review_ids=list(review_ids))
                result['pit_after_publication'] = pit
            result['source_reviews_unchanged_after_pit'] = before_reviews == reviews()
            result.update(assess_probe(result))
            return result


def assess_probe(result):
    """Assess probe execution only; never certify authoritative membership."""
    published = (len(result['attempts']) == 2 and
                 all(a['status'] == 'PUBLISHED_IN_DISPOSABLE_COPY'
                     for a in result['attempts']))
    bound = (len(result['published_artifacts']) == 2 and
             all(a['exact_binding'] for a in result['published_artifacts']))
    pit = result['pit_after_publication']
    checks = {
        'publisher_exact_retry': published and bound and result['exact_retry'],
        'publisher_created_no_review': (
            published and result['source_reviews_unchanged']
            and result['source_reviews_unchanged_after_pit']),
        'pit_refused_without_review': (
            published and bound and pit['status'] == 'REFUSED'
            and pit.get('reason') == 'source validation evidence unavailable'),
        'foreign_keys_enforced': result['foreign_keys'] == 1,
    }
    return dict(probe_status='PASS' if all(checks.values()) else 'INCOMPLETE_OR_FAILED',
                probe_checks=checks, acceptance_scope='DISPOSABLE_PROBE_ONLY',
                authoritative_phase_a_closed=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rehearsal-copy', required=True)
    parser.add_argument('--snapshot-date', required=True, type=date.fromisoformat)
    parser.add_argument('--artifact-sha256', required=True)
    args = parser.parse_args(argv)
    result = probe(args.rehearsal_copy, args.snapshot_date, args.artifact_sha256)
    print(json.dumps(result, sort_keys=True, default=str))
    return 0 if result['probe_status'] == 'PASS' else 2



if __name__ == '__main__':
    raise SystemExit(main())
