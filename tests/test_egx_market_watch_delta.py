"""Synthetic observations only; no fabricated market evidence."""
import pytest

from tests.test_egx_market_watch_qualification import fixture
from tools.egx_market_watch_delta import compare, main
from tools.egx_market_watch_qualification import QualificationError


def captures(tmp_path, change=lambda docs, manifest: None, at='2026-12-10T14:45:00+00:00'):
    previous, current = tmp_path / 'previous', tmp_path / 'current'
    previous.mkdir()
    current.mkdir()
    fixture(previous)

    def mutate(docs, manifest):
        manifest['captured_at'] = at
        change(docs, manifest)
    fixture(current, mutate)
    return previous, current


def test_unchanged_is_not_membership(tmp_path):
    paths = captures(tmp_path)
    report = compare(*paths)
    assert report == compare(*paths)
    assert report['unchanged_identity_count'] == 2
    assert report['observed_only_in_current'] == report['observed_only_in_previous'] == []
    assert report['changed_identity_or_codes'] == report['reuters_identity_changes'] == []
    assert report['membership_effective_date'] is None
    assert report['membership_authority'] == report['entitlement'] == 'NOT_ESTABLISHED'
    assert report['admission'] == 'EVIDENCE_BLOCKED'
    assert report['live_money'] is False
    assert report['trading_effect'] == 'NONE'


def test_identity_replacement_not_inferred_symbol_change(tmp_path):
    def change(docs, manifest):
        docs['market-watch-page-0002.json']['data']['data'][0]['isin'] = 'TEST3'
    report = compare(*captures(tmp_path, change))
    assert [r['isin'] for r in report['observed_only_in_previous']] == ['TEST2']
    assert [r['isin'] for r in report['observed_only_in_current']] == ['TEST3']
    assert report['reuters_identity_changes'] == [dict(reuters='TEST2.CA', before_isin='TEST2', after_isin='TEST3')]
    assert report['changed_identity_or_codes'] == []
    assert report['unchanged_identity_count'] == 1


def test_code_and_symbol_changes_on_same_isin(tmp_path):
    def change(docs, manifest):
        docs['market-watch-page-0001.json']['data']['data'][0].update(
            reuters='CHANGED.CA', symbolType='B', marketCode='CORP')
    report = compare(*captures(tmp_path, change))
    delta, = report['changed_identity_or_codes']
    assert delta['isin'] == 'TEST1'
    assert delta['before']['symbolType'] == 'C'
    assert delta['after']['symbolType'] == 'B'
    assert report['unchanged_identity_count'] == 1
    assert report['observed_only_in_current'] == report['observed_only_in_previous'] == []


@pytest.mark.parametrize('at', ['2026-12-09T14:45:00+00:00', '2026-12-08T14:45:00+00:00',
                                '2026-12-09T16:45:00+02:00'])
def test_equal_or_reversed_observations_refused(tmp_path, at):
    with pytest.raises(QualificationError, match='strictly increase'):
        compare(*captures(tmp_path, at=at))


@pytest.mark.parametrize('index', [0, 1])
def test_either_corrupt_capture_refused(tmp_path, index):
    paths = captures(tmp_path)
    with (paths[index] / 'market-watch-page-0001.json').open('ab') as stream:
        stream.write(b' ')
    with pytest.raises(QualificationError, match='integrity'):
        compare(*paths)


def test_cli_refusal_has_no_partial_comparison(tmp_path, monkeypatch, capsys):
    paths = captures(tmp_path)
    monkeypatch.setattr('sys.argv', ['delta', str(paths[1]), str(paths[0])])
    assert main() == 2
    assert 'REFUSED' in capsys.readouterr().out


def test_pagination_order_and_price_changes_are_not_identity_changes(tmp_path):
    def change(docs, manifest):
        first = docs['market-watch-page-0001.json']['data']
        second = docs['market-watch-page-0002.json']['data']
        first['data'], second['data'] = second['data'], first['data']
        first['data'][0]['lastPrice'] = 999
    report = compare(*captures(tmp_path, change))
    assert report['unchanged_identity_count'] == 2
    assert report['changed_identity_or_codes'] == []
    assert report['observed_only_in_current'] == report['observed_only_in_previous'] == []
