"""Offline structural qualification only; grants no admission or membership authority."""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path


class QualificationError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise QualificationError(reason)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'duplicate JSON key')
        result[key] = value
    return result


def decode(payload):
    return json.loads(payload, object_pairs_hook=_pairs,
                      parse_constant=lambda value: require(False, 'nonfinite JSON'))


def qualify(directory):
    directory = Path(directory)
    require(directory.is_dir() and not directory.is_symlink(), 'invalid capture directory')

    def read(name):
        require(Path(name).name == name, 'unsafe filename')
        path = directory / name
        require(path.is_file() and not path.is_symlink(), 'missing or unsafe file')
        return path.read_bytes()

    manifest_bytes = read('MANIFEST.json')
    manifest = decode(manifest_bytes)
    require(manifest['schema'] == 'egx-market-watch-evidence-v1'
            and manifest['provider'] == 'egx_official_market_watch', 'manifest identity')
    require(manifest['admission'] == 'EVIDENCE_BLOCKED'
            and manifest['entitlement'] == 'NOT_ESTABLISHED', 'unexpected admission state')
    observed = datetime.fromisoformat(manifest['captured_at'])
    require(observed.tzinfo is not None, 'naive observation time')
    documents = {}
    for entry in manifest['files']:
        name = entry['file']
        require(name not in documents, 'duplicate file')
        payload = read(name)
        require(len(payload) == entry['bytes'] and hashlib.sha256(payload).hexdigest()
                == entry['sha256'], 'file integrity mismatch')
        document = decode(payload)
        require(document.get('success') is True, 'unsuccessful response')
        documents[name] = (document, entry['source_uri'])
    require('market-status.json' in documents, 'missing market status')
    status, uri = documents['market-status.json']
    base = 'https://beta.egx.com.eg/api/bff/egx/'
    require(uri == base + 'market-status', 'unexpected status source')
    require(status['data']['status'] == manifest['market_status'] and
            status['data']['statusDate'] == manifest['market_status_date'], 'status mismatch')
    require('market-watch-page-0001.json' in documents, 'missing first page')
    first = documents['market-watch-page-0001.json'][0]['data']
    total, size, pages = (first[key] for key in ('totalCount', 'pageSize', 'totalPages'))
    require(all(type(x) is int and x > 0 for x in (total, size, pages)), 'pagination shape')
    require(pages == (total + size - 1) // size, 'pagination arithmetic')
    expected = {'market-status.json'} | {f'market-watch-page-{n:04d}.json' for n in range(1, pages + 1)}
    require(set(documents) == expected, 'page inventory mismatch')
    require({p.name for p in directory.glob('market-watch-page-*.json')} == expected - {'market-status.json'},
            'unmanifested page')
    rows = []
    lengths = []
    for n in range(1, pages + 1):
        document, uri = documents[f'market-watch-page-{n:04d}.json']
        data = document['data']
        require(uri == base + f'market-watch?Page={n}&PageSize={size}', 'unexpected page source')
        for key, value in [('totalCount', total), ('pageSize', size), ('totalPages', pages), ('pageNumber', n)]:
            require(type(data.get(key)) is int and data[key] == value, 'inconsistent pagination')
        require(isinstance(data['data'], list), 'row shape')
        require(len(data['data']) == min(size, total - (n - 1) * size), 'page length mismatch')
        rows.extend(data['data'])
        lengths.append(len(data['data']))
    require(manifest['rows'] == manifest['total_count'] == len(rows) == total, 'manifest count mismatch')
    identities = []
    for row in rows:
        require(isinstance(row, dict), 'row shape')
        require(all(isinstance(row.get(k), str) and row[k].strip() == row[k] and row[k]
                    for k in ('isin', 'reuters', 'symbolType', 'marketCode')), 'missing identity/type')
        identities.append({k: row[k] for k in ('isin', 'reuters', 'symbolType', 'marketCode')})
    for key in ('isin', 'reuters'):
        require(len({r[key] for r in identities}) == total, 'duplicate identity')
    groups = Counter((r['symbolType'], r['marketCode']) for r in identities)
    return dict(contract='egx-market-watch-qualification-v1', status='STRUCTURALLY_COMPLETE',
                manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
                captured_at=manifest['captured_at'], rows=total, page_lengths=lengths,
                source_code_groups=[dict(symbolType=k[0], marketCode=k[1], count=v)
                                    for k, v in sorted(groups.items())],
                identities=sorted(identities, key=lambda row: row['isin']),
                admission='EVIDENCE_BLOCKED', entitlement='NOT_ESTABLISHED',
                membership_effective_date=None, membership_authority='NOT_ESTABLISHED',
                classification='SOURCE_CODES_ONLY_SEMANTICS_NOT_ESTABLISHED',
                completeness_scope='RETAINED_PAGINATION_NOT_EXCHANGE_MEMBERSHIP',
                live_money=False, trading_effect='NONE')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    args = parser.parse_args()
    try:
        result = qualify(args.capture)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({'status': 'REFUSED', 'error': str(exc), 'live_money': False}))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
