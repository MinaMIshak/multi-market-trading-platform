"""Synthetic captures test audit accounting, never membership evidence."""
import json

import pytest

from tests.test_egx_market_watch_qualification import fixture
from tools.egx_market_watch_audit import audit, main


def capture(root, day, at):
    path = root / day / 'capture'
    path.mkdir(parents=True)
    fixture(path, lambda docs, manifest: manifest.update(captured_at=at))
    return path


def test_audit_reproducible_and_chronological(tmp_path):
    capture(tmp_path, 'a', '2026-12-10T12:00:00+00:00')
    capture(tmp_path, 'b', '2026-12-09T12:00:00+00:00')
    report = audit(tmp_path)
    assert report == audit(tmp_path)
    assert report['capture_count'] == report['qualified_count'] == 2
    assert report['comparisons'][0]['previous_capture'] == 'b/capture'
    assert report['status'] == 'QUALIFIED'
    assert report['admission'] == 'EVIDENCE_BLOCKED'
    assert report['membership_effective_date'] is None


def test_corruption_visible_without_dropping_good_capture(tmp_path):
    capture(tmp_path, 'a', '2026-12-09T12:00:00+00:00')
    bad = capture(tmp_path, 'b', '2026-12-10T12:00:00+00:00')
    (bad / 'market-status.json').write_text('{}')
    report = audit(tmp_path)
    assert report['status'] == 'PARTIAL_REFUSAL'
    assert report['capture_count'] == 2
    assert report['qualified_count'] == 1
    assert report['refused_captures'][0]['capture'] == 'b/capture'
    assert report['comparisons'] == []


def test_equal_clocks_do_not_invent_order(tmp_path):
    for day in ('a', 'b'):
        capture(tmp_path, day, '2026-12-09T12:00:00+00:00')
    report = audit(tmp_path)
    assert report['status'] == 'PARTIAL_REFUSAL'
    assert report['comparisons'][0]['status'] == 'REFUSED'


def test_empty_root_cli_refuses(tmp_path, capsys):
    assert main([str(tmp_path)]) == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'REFUSED'


def test_symlink_day_refused(tmp_path):
    source = tmp_path / 'source'
    capture(source, 'day', '2026-12-09T12:00:00+00:00')
    root = tmp_path / 'root'
    root.mkdir()
    (root / 'linked').symlink_to(source / 'day', target_is_directory=True)
    report = audit(root)
    assert report['qualified_count'] == 0
    assert report['status'] == 'PARTIAL_REFUSAL'


@pytest.mark.parametrize('kind', ['missing_manifest', 'empty', 'dangling_link'])
def test_incomplete_capture_remains_in_inventory(tmp_path, capsys, kind):
    capture(tmp_path, 'a', '2026-12-09T12:00:00+00:00')
    bad = tmp_path / 'b' / 'capture'
    if kind == 'missing_manifest':
        capture(tmp_path, 'b', '2026-12-10T12:00:00+00:00')
        (bad / 'MANIFEST.json').unlink()
    elif kind == 'empty':
        bad.mkdir(parents=True)
    else:
        bad.parent.mkdir()
        bad.symlink_to(tmp_path / 'absent', target_is_directory=True)
    report = audit(tmp_path)
    assert report['capture_count'] == 2
    assert report['qualified_count'] == 1
    assert report['status'] == 'PARTIAL_REFUSAL'
    assert report['refused_captures'][0]['capture'] == 'b/capture'
    assert report['comparisons'] == []
    assert main([str(tmp_path)]) == 2
    assert json.loads(capsys.readouterr().out) == report


@pytest.mark.parametrize('kind', ['root_capture', 'day_capture', 'nested_capture',
                                  'empty_day', 'empty_day_link', 'dangling_day_link'])
def test_unexpected_layout_is_visible_and_never_qualified(tmp_path, kind):
    root = tmp_path / 'evidence'
    capture(root, 'good', '2026-12-09T12:00:00+00:00')
    if kind == 'root_capture':
        fixture(root)
    elif kind == 'day_capture':
        misplaced = root / 'misplaced'
        misplaced.mkdir()
        fixture(misplaced)
    elif kind == 'nested_capture':
        misplaced = root / 'good' / 'capture' / 'nested'
        misplaced.mkdir()
        fixture(misplaced)
    elif kind == 'empty_day':
        (root / 'empty').mkdir()
    else:
        target = tmp_path / 'outside'
        if kind == 'empty_day_link':
            target.mkdir()
        (root / 'linked').symlink_to(target, target_is_directory=True)
    before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    report = audit(root)
    assert report == audit(root)
    assert report['status'] == 'PARTIAL_REFUSAL'
    assert report['layout_refusals'] or report['refused_captures']
    assert report['qualified_count'] == (0 if kind == 'nested_capture' else 1)
    assert report['admission'] == 'EVIDENCE_BLOCKED'
    assert report['membership_effective_date'] is None
    assert before == {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
