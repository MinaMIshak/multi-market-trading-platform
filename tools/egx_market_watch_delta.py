"""Compare qualified retained observations; never infer exchange membership events."""
import argparse
from datetime import datetime
import json
from pathlib import Path

from tools.egx_market_watch_qualification import qualify, require


def compare(previous, current):
    """Revalidate both captures before comparing exact source identities and codes."""
    before, after = qualify(previous), qualify(current)
    require(datetime.fromisoformat(before['captured_at']) <
            datetime.fromisoformat(after['captured_at']), 'observations must strictly increase')
    old = {row['isin']: row for row in before['identities']}
    new = {row['isin']: row for row in after['identities']}
    common = old.keys() & new.keys()
    changed = [dict(isin=isin, before=old[isin], after=new[isin])
               for isin in sorted(common) if old[isin] != new[isin]]
    old_symbols = {row['reuters']: row['isin'] for row in old.values()}
    new_symbols = {row['reuters']: row['isin'] for row in new.values()}
    reassigned = [dict(reuters=symbol, before_isin=old_symbols[symbol],
                       after_isin=new_symbols[symbol])
                  for symbol in sorted(old_symbols.keys() & new_symbols.keys())
                  if old_symbols[symbol] != new_symbols[symbol]]
    return dict(
        contract='egx-market-watch-delta-v1', status='OBSERVATIONS_COMPARED',
        previous={k: before[k] for k in ('manifest_sha256', 'captured_at', 'rows', 'source_code_groups')},
        current={k: after[k] for k in ('manifest_sha256', 'captured_at', 'rows', 'source_code_groups')},
        observed_only_in_current=[new[k] for k in sorted(new.keys() - old.keys())],
        observed_only_in_previous=[old[k] for k in sorted(old.keys() - new.keys())],
        changed_identity_or_codes=changed, reuters_identity_changes=reassigned,
        unchanged_identity_count=len(common) - len(changed),
        comparison_scope='RETAINED_OBSERVATIONS_NOT_LISTINGS_OR_DELISTINGS',
        observation_clock='MANIFEST_CAPTURE_TIME_NOT_MEMBERSHIP_EFFECTIVE_DATE',
        classification='SOURCE_CODES_ONLY_SEMANTICS_NOT_ESTABLISHED',
        membership_effective_date=None, membership_authority='NOT_ESTABLISHED',
        admission='EVIDENCE_BLOCKED', entitlement='NOT_ESTABLISHED',
        live_money=False, trading_effect='NONE')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('previous', type=Path)
    parser.add_argument('current', type=Path)
    args = parser.parse_args()
    try:
        report = compare(args.previous, args.current)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps(dict(status='REFUSED', error=str(exc), live_money=False)))
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
