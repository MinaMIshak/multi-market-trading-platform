"""Synthetic structural fixtures, never market or membership evidence."""
import hashlib
import json

import pytest

from tools.egx_market_watch_qualification import QualificationError, qualify


def fixture(tmp_path, mutate=lambda docs, manifest: None):
    base = 'https://beta.egx.com.eg/api/bff/egx/'
    docs = {'market-status.json': {'success': True, 'data': {'status': 'Closed', 'statusDate': '2026-12-09'}}}
    for n in (1, 2):
        docs[f'market-watch-page-{n:04d}.json'] = dict(success=True, data=dict(
            totalCount=2, totalPages=2, pageNumber=n, pageSize=1,
            data=[dict(isin=f'TEST{n}', reuters=f'TEST{n}.CA', symbolType='C', marketCode='NOPL')]))
    manifest = dict(schema='egx-market-watch-evidence-v1', provider='egx_official_market_watch',
                    admission='EVIDENCE_BLOCKED', entitlement='NOT_ESTABLISHED',
                    captured_at='2026-12-09T14:45:00+00:00', rows=2, total_count=2,
                    market_status='Closed', market_status_date='2026-12-09', files=[])
    mutate(docs, manifest)
    for name, doc in docs.items():
        payload = json.dumps(doc).encode()
        (tmp_path / name).write_bytes(payload)
        suffix = 'market-status' if name == 'market-status.json' else f'market-watch?Page={int(name[-9:-5])}&PageSize=1'
        manifest['files'].append(dict(file=name, source_uri=base + suffix, bytes=len(payload),
                                      sha256=hashlib.sha256(payload).hexdigest()))
    (tmp_path / 'MANIFEST.json').write_text(json.dumps(manifest))
    return tmp_path


def test_complete_is_not_membership(tmp_path):
    report = qualify(fixture(tmp_path))
    assert report['rows'] == 2
    assert report['page_lengths'] == [1, 1]
    assert report['membership_effective_date'] is None
    assert report['membership_authority'] == 'NOT_ESTABLISHED'
    assert report['admission'] == 'EVIDENCE_BLOCKED'
    assert report['live_money'] is False


@pytest.mark.parametrize('change', ['missing', 'number', 'total', 'size', 'duplicate', 'identity', 'source_type'])
def test_invalid_structure_refused_even_with_valid_hashes(tmp_path, change):
    def mutate(docs, manifest):
        second = docs['market-watch-page-0002.json']['data']
        if change == 'missing':
            del docs['market-watch-page-0002.json']
        elif change in ('number', 'total', 'size'):
            second[{'number': 'pageNumber', 'total': 'totalPages', 'size': 'pageSize'}[change]] = 3
        elif change == 'duplicate':
            second['data'][0]['isin'] = 'TEST1'
        elif change == 'identity':
            second['data'][0]['reuters'] = ''
        else:
            second['data'][0]['symbolType'] = None
    with pytest.raises(QualificationError):
        qualify(fixture(tmp_path, mutate))


def test_tampering_refused(tmp_path):
    fixture(tmp_path)
    with (tmp_path / 'market-watch-page-0001.json').open('ab') as stream:
        stream.write(b' ')
    with pytest.raises(QualificationError, match='integrity'):
        qualify(tmp_path)


def test_unmanifested_page_refused(tmp_path):
    fixture(tmp_path)
    (tmp_path / 'market-watch-page-0003.json').write_text('{}')
    with pytest.raises(QualificationError, match='unmanifested'):
        qualify(tmp_path)


def test_duplicate_json_key_refused(tmp_path):
    fixture(tmp_path)
    path = tmp_path / 'MANIFEST.json'
    path.write_text(path.read_text().replace('"rows": 2', '"rows": 2, "rows": 2'))
    with pytest.raises(QualificationError, match='duplicate JSON'):
        qualify(tmp_path)
