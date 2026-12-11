"""Synthetic packet fixtures only; never EGX permission, population or membership evidence."""
import hashlib
import json
import os

import pytest

from tests.test_egx_market_watch_qualification import fixture as capture_fixture
from tools.egx_market_watch_qualification import QualificationError
from tools.egx_source_authority_packet import FORBIDDEN_DATE_KINDS, main, qualify_packet

TERMS = (b'SYNTHETIC TERMS: automated retrieval, retention and internal paper use permitted '
         b'to synthetic-platform.')
SEMANTICS = (b'SYNTHETIC SCOPE: complete population. C means common equity. B means bond. '
             b'NOPL means synthetic main market.')
NOTICE = (b'SYNTHETIC NOTICE: membership effective 2026-12-09. Revised list effective 2026-12-10. '
          b'Earlier list effective 2026-12-01. Effective from 1 December 2026.')


def build(tmp_path, mutate_packet=lambda packet: None, mutate_capture=lambda docs, manifest: None):
    capture = tmp_path / 'capture'
    capture.mkdir()
    capture_fixture(capture, mutate_capture)
    manifest_sha256 = hashlib.sha256((capture / 'MANIFEST.json').read_bytes()).hexdigest()
    packet_dir = tmp_path / 'packet'
    packet_dir.mkdir()
    documents = []
    for name, payload in (('terms.txt', TERMS), ('semantics.txt', SEMANTICS), ('notice.txt', NOTICE)):
        (packet_dir / name).write_bytes(payload)
        documents.append(dict(file=name, sha256=hashlib.sha256(payload).hexdigest(), bytes=len(payload),
                              source_uri=f'https://example.invalid/{name}',
                              retrieved_at='2026-12-10T08:00:00+00:00'))
    packet = dict(
        schema='egx-source-authority-packet-v1', supplied_by='synthetic-operator',
        supplied_by_role='OPERATOR', builder_accepted_terms=False, documents=documents,
        permitted_use=dict(document='terms.txt', locator='para 1', quoted_text='automated retrieval',
                           covers={'AUTOMATED_RETRIEVAL': 'automated retrieval',
                                   'RETENTION': 'retention',
                                   'INTERNAL_PAPER_SHADOW_USE': 'internal paper use'},
                           granted_to='synthetic-platform'),
        population_semantics=dict(
            document='semantics.txt', locator='para 1', quoted_text='complete population',
            scope='COMPLETE_OFFICIAL_POPULATION', bound_capture_manifest_sha256=manifest_sha256,
            symbol_types={'C': dict(definition='common equity', included_in_equity_population=True,
                                    quoted_text='C means common equity'),
                          'B': dict(definition='bond', included_in_equity_population=False,
                                    quoted_text='B means bond')},
            market_codes={'NOPL': dict(definition='synthetic market', included_in_equity_population=True,
                                       quoted_text='NOPL means synthetic main market')},
            suspended_securities='INCLUDED', exclusions=['bonds']),
        membership_effective_date=dict(date='2026-12-09', date_text='2026-12-09',
                                       date_interpretation='VERBATIM_ISO',
                                       source_kind='OFFICIAL_EFFECTIVE_DATE_FIELD',
                                       document='notice.txt', locator='line 1',
                                       quoted_text='effective 2026-12-09'))
    mutate_packet(packet)
    (packet_dir / 'PACKET.json').write_text(json.dumps(packet))
    return packet_dir, capture


def snapshot(*directories):
    return {str(p): p.read_bytes() for d in directories for p in sorted(d.iterdir())}


def effective(**fields):
    return lambda packet: packet['membership_effective_date'].update(fields)


def test_qualified_packet_is_not_admission_or_closure(tmp_path):
    packet, capture = build(tmp_path)
    before = snapshot(packet, capture)
    report = qualify_packet(packet, capture)
    assert report['status'] == 'PACKET_QUALIFIED_PENDING_INDEPENDENT_REVIEW'
    assert report['declared_population_count'] == 2
    assert report['declared_population_isins'] == ['TEST1', 'TEST2']
    assert report['population_as_of'] == '2026-12-09'
    assert report['population_validity'] == 'BOUND_CAPTURE_CAIRO_MARKET_DATE_ONLY'
    assert report['claimed_membership_effective_date'] == '2026-12-09'
    assert report['population_not_evidenced_interval'] is None
    assert report['backdated_population_asserted'] is False
    assert report['effective_date_interpretation_review_required'] is False
    assert 'membership_effective_date' not in report
    assert report['self_declared_unverified_fields'] == [
        'builder_accepted_terms', 'supplied_by', 'supplied_by_role']
    assert report['permitted_use'] == ['AUTOMATED_RETRIEVAL', 'INTERNAL_PAPER_SHADOW_USE', 'RETENTION']
    assert report['independent_review_required'] is True
    assert report['independent_review_exercised'] is False
    assert report['admission'] == 'NOT_CREATED'
    assert report['publication'] == 'NOT_EXERCISED'
    assert report['authoritative_phase_a_closed'] is False
    assert report['live_money'] is False
    assert report['packet_sha256'] == hashlib.sha256((packet / 'PACKET.json').read_bytes()).hexdigest()
    assert snapshot(packet, capture) == before


def test_declared_semantics_exclude_non_equity_codes(tmp_path):
    def bond(docs, manifest):
        docs['market-watch-page-0002.json']['data']['data'][0]['symbolType'] = 'B'
    packet, capture = build(tmp_path, mutate_capture=bond)
    report = qualify_packet(packet, capture)
    assert report['capture_rows'] == 2
    assert report['declared_population_isins'] == ['TEST1']
    assert report['included_symbol_types'] == ['C']


def test_undefined_observed_symbol_type_refused(tmp_path):
    def rights(docs, manifest):
        docs['market-watch-page-0002.json']['data']['data'][0]['symbolType'] = 'R'
    packet, capture = build(tmp_path, mutate_capture=rights)
    with pytest.raises(QualificationError, match='symbol_types undefined for observed codes: R'):
        qualify_packet(packet, capture)


def test_undefined_observed_market_code_refused(tmp_path):
    def market(docs, manifest):
        docs['market-watch-page-0002.json']['data']['data'][0]['marketCode'] = 'XMKT'
    packet, capture = build(tmp_path, mutate_capture=market)
    with pytest.raises(QualificationError, match='market_codes undefined for observed codes: XMKT'):
        qualify_packet(packet, capture)


@pytest.mark.parametrize('kind', sorted(FORBIDDEN_DATE_KINDS))
def test_observation_clock_never_substitutes_for_effective_date(tmp_path, kind):
    packet, capture = build(tmp_path, effective(source_kind=kind))
    with pytest.raises(QualificationError, match='may not derive'):
        qualify_packet(packet, capture)


def test_unknown_date_kind_refused(tmp_path):
    packet, capture = build(tmp_path, effective(source_kind='INFERRED'))
    with pytest.raises(QualificationError, match='source kind not recognised'):
        qualify_packet(packet, capture)


def test_future_effective_date_refused(tmp_path):
    # The quote genuinely carries 2026-12-10, so only the post-capture rule refuses.
    packet, capture = build(tmp_path, effective(date='2026-12-10', date_text='2026-12-10',
                                                quoted_text='effective 2026-12-10'))
    with pytest.raises(QualificationError, match='after bound capture'):
        qualify_packet(packet, capture)


def test_backdated_effective_date_never_backdates_population(tmp_path):
    packet, capture = build(tmp_path, effective(date='2026-12-01', date_text='2026-12-01',
                                                quoted_text='effective 2026-12-01'))
    report = qualify_packet(packet, capture)
    assert report['claimed_membership_effective_date'] == '2026-12-01'
    assert report['population_as_of'] == '2026-12-09'
    assert report['population_validity'] == 'BOUND_CAPTURE_CAIRO_MARKET_DATE_ONLY'
    assert report['population_not_evidenced_interval'] == dict(
        start='2026-12-01', end_exclusive='2026-12-09', status='POPULATION_NOT_EVIDENCED')
    assert report['backdated_population_asserted'] is False
    assert 'membership_effective_date' not in report


def test_effective_date_compared_on_cairo_market_date(tmp_path):
    def late_utc(docs, manifest):
        manifest['captured_at'] = '2026-12-09T22:30:00+00:00'  # 2026-12-10 00:30 Cairo
    packet, capture = build(tmp_path, effective(date='2026-12-10', date_text='2026-12-10',
                                                quoted_text='effective 2026-12-10'), late_utc)
    report = qualify_packet(packet, capture)
    assert report['claimed_membership_effective_date'] == '2026-12-10'
    assert report['population_as_of'] == '2026-12-10'
    assert report['population_not_evidenced_interval'] is None


def test_effective_date_contradicting_quote_refused(tmp_path):
    packet, capture = build(tmp_path, effective(date='2026-12-01'))
    with pytest.raises(QualificationError, match='contradicts date_text'):
        qualify_packet(packet, capture)


def test_effective_date_text_must_be_inside_quote(tmp_path):
    packet, capture = build(tmp_path, effective(date='2026-12-01', date_text='2026-12-01'))
    with pytest.raises(QualificationError, match='date_text absent from quoted_text'):
        qualify_packet(packet, capture)


def test_long_form_date_requires_review_interpretation(tmp_path):
    long_form = dict(date='2026-12-01', date_text='1 December 2026',
                     quoted_text='Effective from 1 December 2026')
    packet, capture = build(tmp_path, effective(**long_form))
    with pytest.raises(QualificationError, match='contradicts date_text'):
        qualify_packet(packet, capture)


def test_flagged_review_interpretation_is_reported_not_trusted(tmp_path):
    packet, capture = build(tmp_path, effective(
        date='2026-12-01', date_text='1 December 2026', quoted_text='Effective from 1 December 2026',
        date_interpretation='REQUIRES_REVIEW_INTERPRETATION'))
    report = qualify_packet(packet, capture)
    assert report['effective_date_text'] == '1 December 2026'
    assert report['effective_date_interpretation_review_required'] is True
    assert report['independent_review_exercised'] is False
    assert report['population_as_of'] == '2026-12-09'


@pytest.mark.parametrize('change, reason', [
    (effective(date_interpretation='REQUIRES_REVIEW_INTERPRETATION'), 'review interpretation flag used'),
    (effective(date_interpretation='GUESSED'), 'interpretation not recognised'),
    (effective(date_interpretation=['VERBATIM_ISO']), 'interpretation not recognised'),
])
def test_date_interpretation_flag_is_exact(tmp_path, change, reason):
    packet, capture = build(tmp_path, change)
    with pytest.raises(QualificationError, match=reason):
        qualify_packet(packet, capture)


@pytest.mark.parametrize('value', ['2026-12-9', '20261209', '2026-12-09T00:00', '2026-13-01'])
def test_inexact_effective_date_refused(tmp_path, value):
    packet, capture = build(tmp_path, effective(date=value))
    with pytest.raises(QualificationError, match='exact ISO date'):
        qualify_packet(packet, capture)


@pytest.mark.parametrize('change, reason', [
    (lambda p: p.update(builder_accepted_terms=True), 'must not accept'),
    (lambda p: p.update(supplied_by_role='BUILDER'), 'operator supplied'),
    (lambda p: p['permitted_use']['covers'].pop('INTERNAL_PAPER_SHADOW_USE'), 'does not cover'),
    (lambda p: p['permitted_use'].update(quoted_text='unlimited redistribution'), 'quoted_text absent'),
    (lambda p: p['permitted_use'].update(covers=['AUTOMATED_RETRIEVAL', 'RETENTION',
                                                 'INTERNAL_PAPER_SHADOW_USE']), 'must map each scope'),
    (lambda p: p['permitted_use'].update(covers={}), 'must map each scope'),
    (lambda p: p['permitted_use']['covers'].update(RETENTION='perpetual redistribution'),
     'covers.RETENTION absent'),
    (lambda p: p['membership_effective_date'].update(document='missing.txt'), 'unmanifested document'),
    (lambda p: p['population_semantics'].update(scope='PARTIAL'), 'scope must be complete'),
    (lambda p: p['population_semantics'].update(bound_capture_manifest_sha256='0' * 64), 'not bound'),
    (lambda p: p['population_semantics'].update(suspended_securities='UNKNOWN'), 'suspended'),
    (lambda p: p['population_semantics']['symbol_types']['C'].update(included_in_equity_population=1),
     'must be boolean'),
    (lambda p: p['population_semantics']['symbol_types']['C'].update(quoted_text='C means preferred'),
     'symbol_types.C.quoted_text absent'),
    (lambda p: p['population_semantics']['market_codes']['NOPL'].pop('quoted_text'),
     'market_codes.NOPL keys mismatch'),
    (lambda p: p['population_semantics'].update(exclusions='bonds'), 'exclusions must be'),
    (lambda p: p['population_semantics'].update(exclusions=['']), 'exclusions must be'),
    (lambda p: p['population_semantics'].update(exclusions=['bonds', 'bonds']), 'exclusions must be'),
    (lambda p: p['membership_effective_date'].pop('date_text'), 'membership_effective_date keys mismatch'),
    (lambda p: p.update(derived_from='capture'), 'packet keys mismatch'),
    (lambda p: p['documents'][0].update(source_uri='http://example.invalid/terms.txt'), 'https'),
    (lambda p: p['documents'][0].update(retrieved_at='2026-12-10T08:00:00'), 'timezone-aware'),
    (lambda p: p['documents'].append(dict(p['documents'][0])), 'duplicate document'),
])
def test_incomplete_or_unsafe_packet_refused(tmp_path, change, reason):
    packet, capture = build(tmp_path, change)
    with pytest.raises(QualificationError, match=reason):
        qualify_packet(packet, capture)


@pytest.mark.parametrize('name', ['PACKET.json', '../terms.txt', 'sub/terms.txt', '..', '.'])
def test_unsafe_document_filename_refused(tmp_path, name):
    packet, capture = build(tmp_path, lambda p: p['documents'][0].update(file=name))
    with pytest.raises(QualificationError, match='unsafe document filename'):
        qualify_packet(packet, capture)


def test_symlinked_document_refused(tmp_path):
    packet, capture = build(tmp_path)
    outside = tmp_path / 'outside-notice.txt'
    outside.write_bytes(NOTICE)
    (packet / 'notice.txt').unlink()
    os.symlink(outside, packet / 'notice.txt')
    with pytest.raises(QualificationError, match='missing or unsafe document'):
        qualify_packet(packet, capture)


def test_tampered_document_refused(tmp_path):
    packet, capture = build(tmp_path)
    with (packet / 'notice.txt').open('ab') as stream:
        stream.write(b' ')
    with pytest.raises(QualificationError, match='integrity'):
        qualify_packet(packet, capture)


def test_unmanifested_packet_content_refused(tmp_path):
    packet, capture = build(tmp_path)
    (packet / 'extra.txt').write_bytes(b'x')
    with pytest.raises(QualificationError, match='unmanifested packet content'):
        qualify_packet(packet, capture)


def test_capture_structure_still_enforced(tmp_path):
    packet, capture = build(tmp_path)
    with (capture / 'market-watch-page-0001.json').open('ab') as stream:
        stream.write(b' ')
    with pytest.raises(QualificationError, match='integrity'):
        qualify_packet(packet, capture)


def test_cli_exit_codes(tmp_path, capsys):
    packet, capture = build(tmp_path)
    assert main([str(packet), str(capture)]) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'PACKET_QUALIFIED_PENDING_INDEPENDENT_REVIEW'
    (packet / 'extra.txt').write_bytes(b'x')
    assert main([str(packet), str(capture)]) == 2
    refused = json.loads(capsys.readouterr().out)
    assert refused['status'] == 'REFUSED' and refused['live_money'] is False
