"""Fail-closed qualification of an externally supplied EGX source-authority packet.

The packet must bind three operator-supplied claims to retained document bytes and
to one structurally complete retained market-watch capture:

* permitted use (automated retrieval, retention, internal PAPER/SHADOW use);
* population semantics (definitions for every observed symbolType/marketCode);
* an explicit official membership-effective date.

Qualification is structural only. It never accepts terms, never derives an
effective date from capture/trade/write/receipt/filesystem time, creates no
admission, publication or source review, and does not close Phase A. A qualified
packet still requires independent review before any publisher/PIT lifecycle use.

Binding enforced here (and nothing more):

* every claim carries a verbatim quote present in its hashed retained document:
  one anchor quote per section, one quote per permitted-use scope, one quote
  per symbolType/marketCode definition, and a verbatim ``date_text`` inside the
  effective-date quote;
* the ISO ``date`` equals ``date_text`` unless explicitly flagged for review
  interpretation (e.g. Arabic or long-form dates);
* the declared ISIN population is asserted only for the bound capture's Cairo
  market date. A claimed effective date earlier than the capture is recorded as
  a claim and the interval ``[claimed date, capture date)`` is reported as not
  evidenced; the population is never backdated.

Not enforced here, deferred to independent review: whether a quote actually
supports the interpretation attached to it (definitions, inclusion booleans,
use scopes, interpreted dates), and the self-declared ``supplied_by``,
``supplied_by_role`` and ``builder_accepted_terms`` values, which any writer
could set.
"""
import argparse
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.egx_market_watch_qualification import QualificationError, decode, qualify

CAIRO = ZoneInfo('Africa/Cairo')
SCHEMA = 'egx-source-authority-packet-v1'
REQUIRED_USE = frozenset({'AUTOMATED_RETRIEVAL', 'RETENTION', 'INTERNAL_PAPER_SHADOW_USE'})
ALLOWED_DATE_KINDS = frozenset({'OFFICIAL_EFFECTIVE_DATE_FIELD', 'OFFICIAL_PUBLICATION_STATEMENT'})
# Explicitly named so a substituted observation clock is refused with a precise reason.
FORBIDDEN_DATE_KINDS = frozenset({
    'CAPTURE_TIME', 'RETRIEVAL_TIME', 'RECEIPT_TIME', 'WRITE_TIME', 'LAST_TRADE_DATE',
    'MARKET_STATUS_DATE', 'FILESYSTEM_TIME', 'CALLER_ASSIGNED_SNAPSHOT_DATE'})
SUSPENDED_POLICIES = frozenset({'INCLUDED', 'EXCLUDED'})
PACKET_KEYS = frozenset({'schema', 'supplied_by', 'supplied_by_role', 'builder_accepted_terms',
                         'documents', 'permitted_use', 'population_semantics',
                         'membership_effective_date'})
DOCUMENT_KEYS = frozenset({'file', 'sha256', 'bytes', 'source_uri', 'retrieved_at'})
USE_KEYS = frozenset({'document', 'locator', 'quoted_text', 'covers', 'granted_to'})
POPULATION_KEYS = frozenset({'document', 'locator', 'quoted_text', 'scope',
                             'bound_capture_manifest_sha256', 'symbol_types', 'market_codes',
                             'suspended_securities', 'exclusions'})
DEFINITION_KEYS = frozenset({'definition', 'included_in_equity_population', 'quoted_text'})
DATE_KEYS = frozenset({'date', 'date_text', 'date_interpretation', 'source_kind', 'document',
                       'locator', 'quoted_text'})
VERBATIM_ISO = 'VERBATIM_ISO'
REVIEW_INTERPRETATION = 'REQUIRES_REVIEW_INTERPRETATION'
DATE_INTERPRETATIONS = frozenset({VERBATIM_ISO, REVIEW_INTERPRETATION})
SELF_DECLARED_FIELDS = ('builder_accepted_terms', 'supplied_by', 'supplied_by_role')


def require(condition, reason):
    if not condition:
        raise QualificationError(reason)


def _text(value, field):
    require(isinstance(value, str) and value and value.strip() == value, f'{field} must be non-empty text')
    return value


def _keys(value, allowed, field):
    require(isinstance(value, dict), f'{field} must be an object')
    require(set(value) == allowed, f'{field} keys mismatch')
    return value


def _hex(value, field):
    require(isinstance(value, str) and len(value) == 64
            and all(c in '0123456789abcdef' for c in value), f'{field} must be lowercase sha256')
    return value


def _documents(directory, entries):
    require(isinstance(entries, list) and entries, 'documents must be a non-empty list')
    documents = {}
    for entry in entries:
        entry = _keys(entry, DOCUMENT_KEYS, 'document entry')
        name = _text(entry['file'], 'document file')
        require(Path(name).name == name and name not in ('.', '..', 'PACKET.json'), 'unsafe document filename')
        require(name not in documents, 'duplicate document')
        path = directory / name
        require(path.is_file() and not path.is_symlink(), 'missing or unsafe document')
        payload = path.read_bytes()
        require(type(entry['bytes']) is int and len(payload) == entry['bytes']
                and hashlib.sha256(payload).hexdigest() == _hex(entry['sha256'], 'document sha256'),
                'document integrity mismatch')
        require(_text(entry['source_uri'], 'source_uri').startswith('https://'), 'document source must be https')
        try:
            retrieved = datetime.fromisoformat(_text(entry['retrieved_at'], 'retrieved_at'))
        except ValueError:
            retrieved = None
        require(retrieved is not None and retrieved.tzinfo is not None,
                'document retrieval time must be timezone-aware ISO')
        documents[name] = payload
    present = {p.name for p in directory.iterdir()}
    require(present == set(documents) | {'PACKET.json'}, 'unmanifested packet content')
    return documents


def _bound_quote(section, documents, field):
    name = _text(section['document'], f'{field}.document')
    require(name in documents, f'{field} references unmanifested document')
    _text(section['locator'], f'{field}.locator')
    quote = _text(section['quoted_text'], f'{field}.quoted_text')
    require(quote.encode('utf-8') in documents[name], f'{field} quoted_text absent from retained document')
    return name


def _quote_in(value, payload, field):
    quote = _text(value, field)
    require(quote.encode('utf-8') in payload, f'{field} absent from retained document')
    return quote


def _definitions(value, observed, payload, field):
    require(isinstance(value, dict) and value, f'{field} must be a non-empty object')
    missing = sorted(observed - set(value))
    require(not missing, f'{field} undefined for observed codes: {",".join(missing)}')
    included = set()
    for code, definition in value.items():
        _text(code, f'{field} code')
        definition = _keys(definition, DEFINITION_KEYS, f'{field}.{code}')
        _text(definition['definition'], f'{field}.{code}.definition')
        _quote_in(definition['quoted_text'], payload, f'{field}.{code}.quoted_text')
        require(type(definition['included_in_equity_population']) is bool,
                f'{field}.{code} inclusion must be boolean')
        if definition['included_in_equity_population']:
            included.add(code)
    return included


def qualify_packet(packet_directory, capture_directory):
    directory = Path(packet_directory)
    require(directory.is_dir() and not directory.is_symlink(), 'invalid packet directory')
    packet_path = directory / 'PACKET.json'
    require(packet_path.is_file() and not packet_path.is_symlink(), 'missing or unsafe packet manifest')
    packet_bytes = packet_path.read_bytes()
    packet = _keys(decode(packet_bytes), PACKET_KEYS, 'packet')
    require(packet['schema'] == SCHEMA, 'packet schema')
    _text(packet['supplied_by'], 'supplied_by')
    require(packet['supplied_by_role'] == 'OPERATOR', 'packet must be operator supplied')
    require(packet['builder_accepted_terms'] is False, 'builder must not accept source terms')
    documents = _documents(directory, packet['documents'])

    capture = qualify(capture_directory)

    use = _keys(packet['permitted_use'], USE_KEYS, 'permitted_use')
    use_document = _bound_quote(use, documents, 'permitted_use')
    covers = use['covers']
    # Object form: duplicate scopes are already refused by the duplicate-key decoder.
    require(isinstance(covers, dict) and covers,
            'permitted_use.covers must map each scope to its verbatim quote')
    for scope, quote in covers.items():
        _text(scope, 'permitted_use.covers scope')
        _quote_in(quote, documents[use_document], f'permitted_use.covers.{scope}')
    missing_use = sorted(REQUIRED_USE - set(covers))
    require(not missing_use, f'permitted use does not cover: {",".join(missing_use)}')
    _text(use['granted_to'], 'permitted_use.granted_to')

    population = _keys(packet['population_semantics'], POPULATION_KEYS, 'population_semantics')
    population_document = _bound_quote(population, documents, 'population_semantics')
    require(population['scope'] == 'COMPLETE_OFFICIAL_POPULATION', 'population scope must be complete')
    require(_hex(population['bound_capture_manifest_sha256'], 'bound capture')
            == capture['manifest_sha256'], 'population semantics not bound to qualified capture')
    identities = capture['identities']
    population_payload = documents[population_document]
    types = _definitions(population['symbol_types'], {r['symbolType'] for r in identities},
                         population_payload, 'symbol_types')
    markets = _definitions(population['market_codes'], {r['marketCode'] for r in identities},
                           population_payload, 'market_codes')
    require(isinstance(population['suspended_securities'], str)
            and population['suspended_securities'] in SUSPENDED_POLICIES,
            'suspended securities policy must be explicit')
    exclusions = population['exclusions']
    require(isinstance(exclusions, list) and all(isinstance(x, str) and x for x in exclusions)
            and len(set(exclusions)) == len(exclusions), 'exclusions must be a list of unique text')

    effective = _keys(packet['membership_effective_date'], DATE_KEYS, 'membership_effective_date')
    kind = _text(effective['source_kind'], 'membership_effective_date.source_kind')
    require(kind not in FORBIDDEN_DATE_KINDS, f'effective date may not derive from {kind}')
    require(kind in ALLOWED_DATE_KINDS, 'effective date source kind not recognised')
    date_document = _bound_quote(effective, documents, 'membership_effective_date')
    raw_date = _text(effective['date'], 'membership_effective_date.date')
    try:
        effective_date = date.fromisoformat(raw_date)
    except ValueError:
        effective_date = None
    require(len(raw_date) == 10 and effective_date is not None
            and effective_date.isoformat() == raw_date, 'effective date must be an exact ISO date')
    date_text = _text(effective['date_text'], 'membership_effective_date.date_text')
    require(date_text in effective['quoted_text'], 'effective date_text absent from quoted_text')
    interpretation = effective['date_interpretation']
    require(isinstance(interpretation, str) and interpretation in DATE_INTERPRETATIONS,
            'effective date interpretation not recognised')
    # VERBATIM_ISO iff the quoted text literally carries the ISO date; anything
    # else must be explicitly handed to independent review for interpretation.
    require((interpretation == VERBATIM_ISO) == (date_text == raw_date),
            'effective date contradicts date_text without review interpretation flag'
            if interpretation == VERBATIM_ISO else
            'review interpretation flag used for a verbatim ISO date_text')
    capture_market_date = datetime.fromisoformat(capture['captured_at']).astimezone(CAIRO).date()
    # The capture can only evidence a population already effective when observed.
    require(effective_date <= capture_market_date, 'effective date after bound capture observation')
    # The capture evidences presence only on its own Cairo market date. Never
    # backdate the observed ISIN list to an earlier claimed effective date.
    not_evidenced = None
    if effective_date < capture_market_date:
        not_evidenced = dict(start=effective_date.isoformat(),
                             end_exclusive=capture_market_date.isoformat(),
                             status='POPULATION_NOT_EVIDENCED')

    population_rows = [r for r in identities
                       if r['symbolType'] in types and r['marketCode'] in markets]
    return dict(
        contract='egx-source-authority-packet-qualification-v1',
        status='PACKET_QUALIFIED_PENDING_INDEPENDENT_REVIEW',
        packet_sha256=hashlib.sha256(packet_bytes).hexdigest(),
        supplied_by=packet['supplied_by'],
        documents={name: hashlib.sha256(payload).hexdigest()
                   for name, payload in sorted(documents.items())},
        evidence_documents=dict(permitted_use=use_document, population_semantics=population_document,
                                membership_effective_date=date_document),
        capture_manifest_sha256=capture['manifest_sha256'],
        capture_observed_at=capture['captured_at'],
        capture_rows=capture['rows'],
        permitted_use=sorted(covers),
        suspended_securities=population['suspended_securities'],
        exclusions=list(exclusions),
        included_symbol_types=sorted(types), included_market_codes=sorted(markets),
        population_as_of=capture_market_date.isoformat(),
        population_validity='BOUND_CAPTURE_CAIRO_MARKET_DATE_ONLY',
        declared_population_count=len(population_rows),
        declared_population_isins=[r['isin'] for r in population_rows],
        claimed_membership_effective_date=effective_date.isoformat(),
        claimed_membership_effective_date_source_kind=kind,
        effective_date_text=date_text,
        effective_date_interpretation=interpretation,
        effective_date_interpretation_review_required=interpretation == REVIEW_INTERPRETATION,
        population_not_evidenced_interval=not_evidenced,
        backdated_population_asserted=False,
        self_declared_unverified_fields=list(SELF_DECLARED_FIELDS),
        claim_binding='VERBATIM_QUOTE_PER_CLAIM_INTERPRETATION_DEFERRED_TO_INDEPENDENT_REVIEW',
        independent_review_required=True, independent_review_exercised=False,
        admission='NOT_CREATED', publication='NOT_EXERCISED',
        authoritative_phase_a_closed=False,
        live_money=False, trading_effect='NONE')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packet', type=Path)
    parser.add_argument('capture', type=Path)
    args = parser.parse_args(argv)
    try:
        result = qualify_packet(args.packet, args.capture)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({'status': 'REFUSED', 'error': str(exc), 'live_money': False}))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
