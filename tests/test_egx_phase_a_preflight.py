"""Fixture-only harness tests; no authoritative market evidence."""
from datetime import datetime, timezone
from hashlib import sha256
import sqlite3

import pytest

from tools.egx_phase_a_preflight import inspect_input, main


@pytest.mark.parametrize('override,extra_reason', [
    ({}, None),
    ({'sha256': '0' * 64}, 'retained digest or size mismatch'),
    ({'byte_size': 999}, 'retained digest or size mismatch'),
    ({'provider': 'other'}, 'EGID security-master input required'),
    ({'asset_type': 'DAILY_BARS'}, 'EGID security-master input required'),
    ({'symbol': 'TEST'}, 'whole security-master snapshot required'),
])
@pytest.mark.parametrize('market_date,status,completed,reason', [
    ('2026-11-26', 'VALIDATED', '2026-11-27T12:00:00', 'aware completion required'),
    ('2026-11-28', 'VALIDATED', '2026-11-27T12:00:00+00:00', 'effective date after receipt'),
    (None, 'RECEIVED', None, 'effective date not established'),
    ('2026-11-26', 'RECEIVED', None, 'completed validated ingestion required'),
    ('2026-11-26', 'VALIDATED', '2026-11-27T12:00:00+00:00', 'basic provenance only'),
])
def test_refuses_without_mutation(tmp_path, market_date, status, completed, reason, override, extra_reason):
    raw = tmp_path / 'raw.json'
    raw.write_bytes(b'fixture only')
    database = tmp_path / 'copy.db'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE data_ingestions (ingestion_id, provider, asset_type, granularity, symbol, market_date, raw_path, sha256, byte_size, record_count, received_at, status, completed_at)')
        db.execute('INSERT INTO data_ingestions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (
            'e261abd7-085d-449a-a1f5-55943d2a927d', 'egid', 'SECURITY_MASTER', None,
            None, market_date, 'raw.json', sha256(raw.read_bytes()).hexdigest(),
            raw.stat().st_size, None, '2026-11-27T12:00:00+00:00', status, completed))
        for field, value in override.items():
            # Fixed test columns only; values remain parameterized.
            db.execute(f'UPDATE data_ingestions SET {field} = ?', (value,))
    before = database.read_bytes(), raw.read_bytes()
    result = inspect_input(database, raw, 'e261abd7-085d-449a-a1f5-55943d2a927d',
                           datetime(2026, 11, 27, 12, tzinfo=timezone.utc))
    assert result['status'] == 'REFUSED'
    assert result['reason'].startswith(extra_reason or reason)
    assert result['publisher_exercised'] is result['review_created'] is result['live_money'] is False
    assert before == (database.read_bytes(), raw.read_bytes())
    assert main(['--rehearsal-copy', str(database), '--raw-path', str(raw),
                 '--ingestion-id', 'missing', '--as-of', '2026-11-27T12:00:00+00:00']) == 2


def test_missing_database_is_not_created(tmp_path):
    path = tmp_path / 'missing.db'
    with pytest.raises(sqlite3.OperationalError):
        inspect_input(path, tmp_path / 'raw', 'missing', datetime.now(timezone.utc))
    assert not path.exists()
