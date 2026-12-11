import hashlib
import json

from datetime import (
    date,
    datetime,
    timedelta,
    timezone,
)
from uuid import uuid4

import pytest

from app.data.egx_universe_publisher import (
    PUBLISHER_PROVIDER,
    publish_egx_universe,
)
from app.data.raw_store import (
    ImmutableRawStore,
)
from app.data.security_master import (
    CanonicalInstrument,
    InstrumentType,
)
from app.storage.database import (
    Database,
)
from app.storage.reference_repository import (
    ReferenceRepository,
)
from app.storage.security_master_repository import (
    SecurityMasterRepository,
)


DAY = date(
    2026,
    11,
    23,
)

RECEIVED = (
    "2026-11-23T19:00:00+00:00"
)

RECORDED = (
    "2026-11-23T19:00:01+00:00"
)

OBSERVED = (
    "2026-11-23T19:00:02+00:00"
)

ARTIFACT_SHA = "a" * 64


def instrument(
    *,
    ticker,
    symbol_code,
    name,
    kind=InstrumentType.EQUITY,
):
    return CanonicalInstrument(
        instrument_id=uuid4(),
        instrument_type=kind,
        canonical_ticker=ticker,
        name_en=name,
        name_ar=None,
        short_name_en=None,
        short_name_ar=None,
        source_provider="egid",
        source_symbol_code=(
            symbol_code
        ),
        reuters_raw=(
            f"{ticker}.CA"
            if kind
            is InstrumentType.EQUITY
            else None
        ),
        reuters_normalized=(
            f"{ticker}.CA"
            if kind
            is InstrumentType.EQUITY
            else None
        ),
        source_sha256=(
            ARTIFACT_SHA
        ),
        source_market_date=(
            DAY.isoformat()
        ),
        normalization_notes=[],
    )


def canonical_json(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


@pytest.fixture
def runtime(tmp_path):
    database = Database(
        tmp_path / "platform.db"
    )
    database.initialize()

    security_master = (
        SecurityMasterRepository(
            database
        )
    )

    references = (
        ReferenceRepository(
            database,
            ImmutableRawStore(
                tmp_path / "raw"
            ),
        )
    )

    return (
        database,
        security_master,
        references,
    )


def seed_admission(
    database,
    *,
    retain_observation=True,
):
    instruments = [
        instrument(
            ticker="COMI",
            symbol_code="EGS60121C018",
            name=(
                "Commercial International "
                "Bank-Egypt (CIB)"
            ),
        ),
        instrument(
            ticker="CCAPP",
            symbol_code="EGS73541P048",
            name=(
                "QALA For Financial "
                "Investments - Preferred Shares"
            ),
        ),
        instrument(
            ticker="KORA_R1",
            symbol_code="EGS924O1C014",
            name=(
                "Subscription Rights "
                "Of KORRA -1"
            ),
        ),
        instrument(
            ticker="EGX30",
            symbol_code="EGX30",
            name="EGX 30",
            kind=InstrumentType.INDEX,
        ),
    ]

    encoded = sorted(
        (
            item.model_dump(
                mode="json"
            )
            for item in instruments
        ),
        key=lambda item: (
            item["instrument_id"]
        ),
    )

    receipt = {
        "schema_version":
            "security-master-admission-v1",
        "provider":
            "egid",
        "snapshot_date":
            DAY.isoformat(),
        "artifact_sha256":
            ARTIFACT_SHA,
        "byte_size":
            100,
        "record_count":
            4,
        "instrument_count":
            4,
        "instruments":
            encoded,
        "policy":
            "EGID_EQUITY_NONEMPTY_RETAIN_90_PERCENT_V1",
        "live_money":
            False,
        "recorded_at":
            RECORDED,
        "received_at":
            RECEIVED,
        "previous_instrument_count":
            0,
    }

    receipt_json = canonical_json(
        receipt
    )

    receipt_sha = hashlib.sha256(
        receipt_json.encode()
    ).hexdigest()

    with database.connect() as con:
        con.execute(
            """
            INSERT INTO
            security_master_admissions
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                "egid",
                DAY.isoformat(),
                ARTIFACT_SHA,
                receipt_json,
                receipt_sha,
            ),
        )

        if retain_observation:
            observation = {
                "schema_version":
                    "security-master-observation-v1",
                "observed_at":
                    OBSERVED,
                "receipt_json":
                    receipt_json,
                "receipt_sha256":
                    receipt_sha,
                "live_money":
                    False,
            }

            envelope_json = (
                canonical_json(
                    observation
                )
            )

            con.execute(
                """
                INSERT INTO
                security_master_observations
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    "egid",
                    DAY.isoformat(),
                    ARTIFACT_SHA,
                    envelope_json,
                    hashlib.sha256(
                        envelope_json.encode()
                    ).hexdigest(),
                ),
            )

    return receipt


def test_publish_requires_retained_observation(
    runtime,
):
    database, security_master, references = (
        runtime
    )

    seed_admission(
        database,
        retain_observation=False,
    )

    with pytest.raises(
        KeyError,
        match="retained security master observation",
    ):
        publish_egx_universe(
            security_master=security_master,
            references=references,
            snapshot_date=DAY,
            artifact_sha256=ARTIFACT_SHA,
        )


def test_publish_exact_candidate_without_review(
    runtime,
):
    database, security_master, references = (
        runtime
    )

    seed_admission(
        database
    )

    result = publish_egx_universe(
        security_master=security_master,
        references=references,
        snapshot_date=DAY,
        artifact_sha256=ARTIFACT_SHA,
    )

    assert result.member_count == 3
    assert result.eligible_count == 1
    assert result.ineligible_count == 2
    assert result.live_money is False

    with database.connect() as con:
        assert con.execute(
            """
            SELECT COUNT(*)
            FROM reference_artifacts
            WHERE contract='egx-universe-v1'
              AND effective_date=?
            """,
            (DAY.isoformat(),),
        ).fetchone()[0] == 1

        assert con.execute(
            """
            SELECT COUNT(*)
            FROM reference_artifacts
            WHERE contract='egx-source-review-v1'
            """
        ).fetchone()[0] == 0

        provider = con.execute(
            """
            SELECT provider
            FROM data_ingestions
            WHERE ingestion_id=?
            """,
            (
                result.ingestion_id,
            ),
        ).fetchone()[0]

    assert (
        provider
        == PUBLISHER_PROVIDER
    )

    # Publication alone must not promote itself.
    with pytest.raises(
        ValueError,
        match=(
            "validation evidence unavailable"
        ),
    ):
        references.universe(
            market_date=DAY,
            as_of=datetime.now(
                timezone.utc
            ),
        )


def test_exact_retry_is_byte_idempotent(
    runtime,
    tmp_path,
):
    database, security_master, references = (
        runtime
    )

    seed_admission(
        database
    )

    first = publish_egx_universe(
        security_master=security_master,
        references=references,
        snapshot_date=DAY,
        artifact_sha256=ARTIFACT_SHA,
    )

    # Compare logical database state, not SQLite/WAL container bytes.
    with database.connect() as con:
        before_database = tuple(con.iterdump())
    before_raw = {
        path.relative_to(tmp_path / "raw"): path.read_bytes()
        for path in (tmp_path / "raw").rglob("*")
        if path.is_file()
    }
    assert before_raw
    assert any(
        hashlib.sha256(payload).hexdigest() == first.universe_sha256
        for payload in before_raw.values()
    )

    second = publish_egx_universe(
        security_master=security_master,
        references=references,
        snapshot_date=DAY,
        artifact_sha256=ARTIFACT_SHA,
    )

    with database.connect() as con:
        assert tuple(con.iterdump()) == before_database
        assert con.execute(
            "SELECT COUNT(*) FROM reference_artifacts "
            "WHERE contract='egx-source-review-v1'"
        ).fetchone()[0] == 0
    assert {
        path.relative_to(tmp_path / "raw"): path.read_bytes()
        for path in (tmp_path / "raw").rglob("*")
        if path.is_file()
    } == before_raw

    assert first == second

    with database.connect() as con:
        assert con.execute(
            """
            SELECT COUNT(*)
            FROM reference_artifacts
            WHERE contract='egx-universe-v1'
              AND effective_date=?
            """,
            (DAY.isoformat(),),
        ).fetchone()[0] == 1


def test_wrong_sha_never_falls_back_to_latest(
    runtime,
):
    database, security_master, references = (
        runtime
    )

    seed_admission(
        database
    )

    with pytest.raises(
        KeyError,
        match=(
            "historical security master "
            "admission unavailable"
        ),
    ):
        publish_egx_universe(
            security_master=security_master,
            references=references,
            snapshot_date=DAY,
            artifact_sha256=(
                "b" * 64
            ),
        )


def test_bad_sha_format_fails_before_lookup(
    runtime,
):
    _, security_master, references = (
        runtime
    )

    with pytest.raises(
        ValueError,
        match="lowercase sha256",
    ):
        publish_egx_universe(
            security_master=security_master,
            references=references,
            snapshot_date=DAY,
            artifact_sha256="ABC",
        )


@pytest.mark.parametrize("mismatch", ["subject_sha256", "subject_provider", "subject_ingestion_id"])
def test_published_universe_requires_separate_exact_review(runtime, mismatch, tmp_path):
    """Fixture lifecycle evidence only; this does not approve a real source."""
    database, security_master, references = runtime
    seed_admission(database)
    publication = publish_egx_universe(
        security_master=security_master,
        references=references,
        snapshot_date=DAY,
        artifact_sha256=ARTIFACT_SHA,
    )
    before_review = datetime.now(timezone.utc)
    with pytest.raises(ValueError, match="validation evidence unavailable"):
        references.universe(market_date=DAY, as_of=before_review)

    review = dict(
        contract="egx-source-review-v1",
        subject_ingestion_id=publication.ingestion_id,
        subject_sha256=publication.universe_sha256,
        subject_provider=PUBLISHER_PROVIDER,
        subject_contract="egx-universe-v1",
        reviewed_at=before_review.isoformat(),
        reviewer="independent-fixture-reviewer",
        evidence_uri="fixture://not-authoritative-source-evidence",
        methodology="Synthetic binding check only; exchange membership not established",
        approved=True,
    )
    wrong = dict(review)
    wrong[mismatch] = {
        "subject_sha256": "b" * 64,
        "subject_provider": "different-provider",
        "subject_ingestion_id": str(uuid4()),
    }[mismatch]
    references.ingest(
        provider="fixture-reviewer", payload=canonical_json(wrong).encode(),
        source_uri="fixture://mismatched-review", contract=review["contract"],
    )
    with pytest.raises(ValueError, match="validation evidence unavailable"):
        references.universe(market_date=DAY, as_of=datetime.now(timezone.utc))

    # Review is a separate ingestion, never a publisher side effect.
    valid = references.ingest(
        provider="fixture-reviewer", payload=canonical_json(review).encode(),
        source_uri="fixture://separate-review", contract=review["contract"],
    )
    # Later receipt must not retroactively authorize the earlier PIT query.
    with pytest.raises(ValueError, match="validation evidence unavailable"):
        references.universe(market_date=DAY, as_of=before_review)
    row, document, review_ids = references.universe(
        market_date=DAY, as_of=datetime.now(timezone.utc),
    )
    assert row["ingestion_id"] == publication.ingestion_id
    assert review_ids == (str(valid.ingestion_id),)
    assert str(valid.ingestion_id) != publication.ingestion_id
    assert len(document.members) == publication.member_count
    assert publication.live_money is False

    # A scheduler retry after independent review must preserve both the review
    # and its receipt-time boundary, as well as all retained publisher bytes.
    with database.connect() as con:
        reviewed_database = tuple(con.iterdump())
    reviewed_raw = {
        path.relative_to(tmp_path / "raw"): path.read_bytes()
        for path in (tmp_path / "raw").rglob("*") if path.is_file()
    }
    assert reviewed_raw
    retried = publish_egx_universe(
        security_master=security_master,
        references=references,
        snapshot_date=DAY,
        artifact_sha256=ARTIFACT_SHA,
    )
    assert retried == publication
    with database.connect() as con:
        assert tuple(con.iterdump()) == reviewed_database
    assert {
        path.relative_to(tmp_path / "raw"): path.read_bytes()
        for path in (tmp_path / "raw").rglob("*") if path.is_file()
    } == reviewed_raw
    with pytest.raises(ValueError, match="validation evidence unavailable"):
        references.universe(market_date=DAY, as_of=before_review)
    retried_row, retried_document, retried_reviews = references.universe(
        market_date=DAY, as_of=datetime.now(timezone.utc),
    )
    assert retried_row["ingestion_id"] == row["ingestion_id"]
    assert retried_document == document
    assert retried_reviews == review_ids

    from tools.egx_phase_a_pit_probe import probe
    before_probe = database.path.read_bytes()
    result = probe(database.path, tmp_path / "raw", DAY, datetime.now(timezone.utc))
    assert result["status"] == "AVAILABLE"
    assert result["review_ids"] == list(review_ids)
    assert result["review_created"] is False
    assert probe(database.path, tmp_path / "raw", DAY, before_review)["status"] == "REFUSED"
    lifecycle = probe(database.path, tmp_path / "raw", DAY, datetime.now(timezone.utc),
                      before_review_as_of=before_review,
                      expected_universe_id=publication.ingestion_id)
    assert lifecycle['lifecycle_status'] == 'PASS'
    assert all(lifecycle['lifecycle_checks'].values())
    assert lifecycle['authoritative_phase_a_closed'] is False
    assert lifecycle['independent_review_exercised'] is False
    from tools.egx_phase_a_pit_probe import main as pit_main
    for identity, exit_code in [(publication.ingestion_id, 0), (str(uuid4()), 2)]:
        assert pit_main([
            '--rehearsal-copy', str(database.path), '--raw-root', str(tmp_path / 'raw'),
            '--query-date', DAY.isoformat(), '--as-of', datetime.now(timezone.utc).isoformat(),
            '--before-review-as-of', before_review.isoformat(),
            '--expected-universe-id', identity,
        ]) == exit_code
    # One fixed after-review clock; the post-review "before" clock is a fixed
    # offset so both clocks can never coincide (which would raise instead).
    failure_as_of = datetime.now(timezone.utc)
    for clock, identity in [(failure_as_of - timedelta(microseconds=1), publication.ingestion_id),
                            (before_review, str(uuid4())),
                            (datetime(2020, 1, 1, tzinfo=timezone.utc), publication.ingestion_id)]:
        failed = probe(database.path, tmp_path / "raw", DAY, failure_as_of,
                       before_review_as_of=clock, expected_universe_id=identity)
        assert failed['lifecycle_status'] == 'INCOMPLETE_OR_FAILED'
    assert reviewed_raw == {
        path.relative_to(tmp_path / "raw"): path.read_bytes()
        for path in (tmp_path / "raw").rglob("*") if path.is_file()
    }
    assert database.path.read_bytes() == before_probe


def test_retained_copy_pit_probe_preserves_source(runtime, tmp_path):
    """Real reader refusal; all diagnostic writes stay in memory."""
    from tools.egx_phase_a_pit_probe import probe

    database, security_master, references = runtime
    seed_admission(database)
    publish_egx_universe(security_master=security_master, references=references,
                         snapshot_date=DAY, artifact_sha256=ARTIFACT_SHA)
    before = database.path.read_bytes()
    raw_before = {str(p): p.read_bytes() for p in (tmp_path / 'raw').rglob('*') if p.is_file()}
    result = probe(database.path, tmp_path / 'raw', DAY, datetime.now(timezone.utc))
    assert result['status'] == 'REFUSED'
    assert result['reason'] == 'source validation evidence unavailable'
    assert result['source_review_count_before'] == result['source_review_count_after'] == 0
    assert result['review_created'] is False
    assert result['membership_effective_date'] is None
    assert result['live_money'] is False
    assert database.path.read_bytes() == before
    assert raw_before == {str(p): p.read_bytes() for p in (tmp_path / 'raw').rglob('*') if p.is_file()}


def test_pit_probe_missing_copy_does_not_create_database(tmp_path):
    from tools.egx_phase_a_pit_probe import probe
    import sqlite3

    path = tmp_path / 'missing.db'
    with pytest.raises(sqlite3.OperationalError):
        probe(path, tmp_path / 'raw', DAY, datetime.now(timezone.utc))
    assert not path.exists()


@pytest.mark.parametrize('admission', ['absent', 'unobserved', 'observed'])
def test_publisher_probe_isolated_retry(runtime, tmp_path, admission):
    from tools.egx_phase_a_publisher_probe import probe

    database, _, _ = runtime
    if admission != 'absent':
        seed_admission(database, retain_observation=admission == 'observed')
    # Stabilize the fixture's main file before byte comparison: an unrelated
    # connection finalizer can otherwise checkpoint its initialization WAL.
    from contextlib import closing
    with closing(database.connect()) as connection:
        connection.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    before = database.path.read_bytes()
    result = probe(database.path, DAY, ARTIFACT_SHA)
    assert database.path.read_bytes() == before
    assert not (tmp_path / 'raw').exists()
    assert result['exact_retry'] is True
    assert result['foreign_keys'] == 1
    assert result['source_reviews_unchanged_after_pit'] is True
    assert result['source_reviews_unchanged'] is True
    assert result['source_review_count_before'] == result['source_review_count_after'] == 0
    assert result['membership_effective_date'] is None
    assert result['independent_review_exercised'] is False
    assert result['live_money'] is False
    assert result['authoritative_phase_a_closed'] is False
    assert result['acceptance_scope'] == 'DISPOSABLE_PROBE_ONLY'
    assert result['probe_status'] == ('PASS' if admission == 'observed' else 'INCOMPLETE_OR_FAILED')
    if admission == 'observed':
        assert result['attempts'][0]['status'] == 'PUBLISHED_IN_DISPOSABLE_COPY'
        assert result['attempts'][0]['publication']['ingestion_id'] == result['attempts'][1]['publication']['ingestion_id']
        assert len(result['disposable_raw_hashes']) == 1
        assert len(result['published_artifacts']) == 2
        assert all(item['exact_binding'] for item in result['published_artifacts'])
        assert all(len(item['rows']) == 1 for item in result['published_artifacts'])
        assert result['pit_after_publication']['status'] == 'REFUSED'
        assert result['pit_after_publication']['reason'] == 'source validation evidence unavailable'
    else:
        assert result['attempts'][0]['status'] == 'REFUSED'
        assert result['database_unchanged'] is True
        assert result['disposable_raw_hashes'] == {}
        assert result['published_artifacts'] == []
        assert result['pit_after_publication']['status'] == 'NOT_EXERCISED'


def test_publisher_probe_missing_copy_does_not_create_database(tmp_path):
    from tools.egx_phase_a_publisher_probe import probe
    import sqlite3

    path = tmp_path / 'missing.db'
    with pytest.raises(sqlite3.OperationalError):
        probe(path, DAY, ARTIFACT_SHA)
    assert not path.exists()


def test_memory_probe_enforces_foreign_keys():
    import sqlite3
    from contextlib import closing
    from tools.egx_phase_a_pit_probe import MemoryDatabase

    with closing(sqlite3.connect(':memory:')) as connection:
        connection.executescript('CREATE TABLE parent (id INTEGER PRIMARY KEY);'
                                 'CREATE TABLE child (parent_id INTEGER REFERENCES parent(id));')
        database = MemoryDatabase(connection)
        with pytest.raises(sqlite3.IntegrityError, match='FOREIGN KEY'):
            database.connect().execute('INSERT INTO child VALUES (1)')


def test_memory_probe_refuses_disabled_foreign_keys_in_transaction():
    import sqlite3
    from contextlib import closing
    from tools.egx_phase_a_pit_probe import MemoryDatabase

    with closing(sqlite3.connect(':memory:')) as connection:
        connection.execute('BEGIN')
        with pytest.raises(ValueError, match='foreign-key enforcement'):
            MemoryDatabase(connection)


@pytest.mark.parametrize('field,value', [
    ('ingestion_id', 'nonexistent'), ('universe_sha256', '0' * 64),
])
def test_publisher_probe_detects_unbound_success(runtime, monkeypatch, field, value):
    from dataclasses import replace
    from tools import egx_phase_a_publisher_probe as module

    database, _, _ = runtime
    seed_admission(database, retain_observation=True)
    real_publish = module.publish_egx_universe

    def misreport(**kwargs):
        return replace(real_publish(**kwargs), **{field: value})

    monkeypatch.setattr(module, 'publish_egx_universe', misreport)
    result = module.probe(database.path, DAY, ARTIFACT_SHA)
    assert result['exact_retry'] is True
    assert all(not item['exact_binding'] for item in result['published_artifacts'])
    assert module.main(['--rehearsal-copy', str(database.path),
                        '--snapshot-date', DAY.isoformat(),
                        '--artifact-sha256', ARTIFACT_SHA]) == 2


@pytest.mark.parametrize("related", [False, True])
def test_publisher_probe_scopes_existing_reviews(runtime, related):
    """Unrelated reviews do not suppress the real pre-review PIT check."""
    from contextlib import closing
    from tools.egx_phase_a_publisher_probe import probe

    database, master, references = runtime
    seed_admission(database)
    publication = publish_egx_universe(
        security_master=master, references=references,
        snapshot_date=DAY, artifact_sha256=ARTIFACT_SHA,
    )
    review = dict(
        contract="egx-source-review-v1",
        subject_ingestion_id=publication.ingestion_id if related else str(uuid4()),
        subject_sha256=publication.universe_sha256,
        subject_provider=PUBLISHER_PROVIDER,
        subject_contract="egx-universe-v1",
        reviewed_at=datetime.now(timezone.utc).isoformat(),
        reviewer="independent-fixture-reviewer",
        evidence_uri="fixture://not-authoritative-source-evidence",
        methodology="Synthetic scope check only; exchange membership not established",
        approved=True,
    )
    retained = references.ingest(
        provider="fixture-reviewer", payload=canonical_json(review).encode(),
        source_uri="fixture://separate-review", contract=review["contract"],
    )
    with closing(database.connect()) as connection:
        connection.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    before = database.path.read_bytes()
    result = probe(database.path, DAY, ARTIFACT_SHA)
    assert database.path.read_bytes() == before
    assert result['exact_retry']
    assert result['source_review_count_before'] == result['source_review_count_after'] == 1
    assert result['source_reviews_unchanged_after_pit']
    assert result['probe_status'] == ('INCOMPLETE_OR_FAILED' if related else 'PASS')
    assert result['probe_checks']['pit_refused_without_review'] is (not related)
    if related:
        assert result['pit_relevant_review_ids'] == [str(retained.ingestion_id)]
        assert result['pit_after_publication'] == dict(
            status='NOT_EXERCISED',
            reason='dated universe has existing reviews; source raw unavailable')
    else:
        assert result['pit_relevant_review_ids'] == []
        assert result['pit_after_publication']['status'] == 'REFUSED'
        assert result['pit_after_publication']['reason'] == 'source validation evidence unavailable'


@pytest.mark.parametrize('pit_status,reason,expected', [
    ('REFUSED', 'source validation evidence unavailable', 0),
    ('NOT_EXERCISED', 'existing reviews; source raw unavailable', 2),
    ('REFUSED', 'reference integrity failure', 2),
    ('AVAILABLE', None, 2),
])
def test_publisher_probe_cli_requires_exercised_pit_refusal(
        runtime, monkeypatch, capsys, pit_status, reason, expected):
    from tools import egx_phase_a_publisher_probe as module
    import json

    database, _, _ = runtime
    seed_admission(database, retain_observation=True)
    result = module.probe(database.path, DAY, ARTIFACT_SHA)
    result['pit_after_publication'] = dict(status=pit_status, reason=reason)
    result.update(module.assess_probe(result))
    monkeypatch.setattr(module, 'probe', lambda *args: result)
    assert module.main(['--rehearsal-copy', str(database.path),
                        '--snapshot-date', DAY.isoformat(),
                        '--artifact-sha256', ARTIFACT_SHA]) == expected
    emitted = json.loads(capsys.readouterr().out)
    assert emitted['probe_checks']['publisher_exact_retry'] is True
    assert emitted['probe_checks']['publisher_created_no_review'] is True
    assert emitted['probe_checks']['pit_refused_without_review'] is (expected == 0)
    assert emitted['authoritative_phase_a_closed'] is False


@pytest.mark.parametrize('before,after,identity', [
    (datetime(2026, 1, 1), datetime(2026, 1, 2, tzinfo=timezone.utc), 'id'),
    (datetime(2026, 1, 2, tzinfo=timezone.utc), datetime(2026, 1, 1, tzinfo=timezone.utc), 'id'),
    (datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 2, tzinfo=timezone.utc), None),
])
def test_temporal_probe_rejects_invalid_request_before_open(tmp_path, before, after, identity):
    from tools.egx_phase_a_pit_probe import probe
    with pytest.raises(ValueError, match='ordered aware'):
        probe(tmp_path / 'missing.db', tmp_path / 'raw', DAY, after,
              before_review_as_of=before, expected_universe_id=identity)
    assert not (tmp_path / 'missing.db').exists()


@pytest.mark.parametrize('extra', [
    ['--before-review-as-of', '2026-01-01T00:00:00+00:00'],
    ['--expected-universe-id', 'id'],
])
def test_temporal_probe_cli_requires_paired_flags(tmp_path, capsys, extra):
    from tools.egx_phase_a_pit_probe import main as pit_main
    with pytest.raises(SystemExit) as exited:
        pit_main(['--rehearsal-copy', str(tmp_path / 'missing.db'),
                  '--raw-root', str(tmp_path / 'raw'), '--query-date', DAY.isoformat(),
                  '--as-of', '2026-01-02T00:00:00+00:00', *extra])
    assert exited.value.code == 2
    assert 'required together' in capsys.readouterr().err
    assert not (tmp_path / 'missing.db').exists()
