"""Reproducible offline inventory of retained captures, including every refusal."""
import argparse
import json
from datetime import datetime
from pathlib import Path

from tools.egx_market_watch_delta import compare
from tools.egx_market_watch_qualification import qualify


def audit(root):
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        raise ValueError('invalid evidence root')
    # Explicit boundaries prevent empty/dangling day links from disappearing.
    # Supported layout is root/day/capture/files; never follow directory links.
    captures, layout_refusals = [], []

    def refuse(path, reason):
        layout_refusals.append(dict(path=str(path.relative_to(root)), reason=reason))

    for day in sorted(root.iterdir()):
        if day.is_symlink() or not day.is_dir():
            refuse(day, 'expected real day directory')
            continue
        children = sorted(day.iterdir())
        if not children:
            refuse(day, 'empty day directory')
        for capture in children:
            if capture.is_symlink() or capture.is_dir():
                captures.append(capture)
            else:
                refuse(capture, 'expected capture directory at day/capture')
    if not captures and not layout_refusals:
        raise ValueError('no retained captures')
    qualified, refused = [], []
    for capture in captures:
        relative = str(capture.relative_to(root))
        try:
            if not capture.is_symlink():
                for child in sorted(capture.iterdir()):
                    if child.is_symlink() or child.is_dir():
                        raise ValueError('unexpected nested directory or symlink in capture')
            report = qualify(capture)
            qualified.append((capture, report))
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            refused.append(dict(capture=relative, reason=str(exc)))
    qualified.sort(key=lambda item: (datetime.fromisoformat(item[1]['captured_at']), str(item[0])))
    comparisons = []
    for previous, current in zip(qualified, qualified[1:]):
        entry = dict(previous_capture=str(previous[0].relative_to(root)),
                     current_capture=str(current[0].relative_to(root)))
        try:
            entry['report'] = compare(previous[0], current[0])
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            entry.update(status='REFUSED', reason=str(exc))
        comparisons.append(entry)
    return dict(contract='egx-market-watch-audit-v1',
                status='QUALIFIED' if not refused and not layout_refusals and all('report' in c for c in comparisons) else 'PARTIAL_REFUSAL',
                capture_count=len(captures), qualified_count=len(qualified),
                captures=[dict(capture=str(path.relative_to(root)), report=report)
                          for path, report in qualified],
                refused_captures=refused, layout_refusals=layout_refusals,
                inventory_layout='ROOT/DAY/CAPTURE/FILES', comparisons=comparisons,
                comparison_scope='ADJACENT_QUALIFIED_OBSERVATIONS_NOT_MEMBERSHIP_EVENTS',
                membership_effective_date=None, membership_authority='NOT_ESTABLISHED',
                entitlement='NOT_ESTABLISHED', admission='EVIDENCE_BLOCKED',
                live_money=False, trading_effect='NONE')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args(argv)
    try:
        report = audit(args.root)
    except (ValueError, OSError) as exc:
        report = dict(status='REFUSED', reason=str(exc), live_money=False)
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report['status'] == 'QUALIFIED' else 2


if __name__ == '__main__':
    raise SystemExit(main())
