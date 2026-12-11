"""US new-listing admission job over retained universe history (us-new-listing-job-v1).

    python -m app.us.new_listing_job --universe-dir /abs/us-universe-history \
        --data-root /abs/us-data --as-of 2026-11-20T06:00:00+00:00

Composes, without changing any of them:

* ``app.us.universe_store.load_retained_us_universes`` (every retained
  US-UNIVERSE-v1 summary, fail closed on any damaged entry);
* a deterministic point-in-time selection of a *current* and a *baseline*
  summary (below);
* ``app.us.new_listing_retained.build_retained_new_listing_admissions``, which
  re-verifies every retained raw byte and re-runs the unchanged
  ``build_new_listing_admissions`` under the declared policy.

Selection rule ``LATEST_CURRENT_THEN_LATEST_BASELINE_IN_WINDOW_V1``:

1. only summaries whose observation time (latest recorded ``retrieved_at``) is
   at or before ``as_of`` are visible; later ones are counted, never used;
2. the current summary is the visible one with the latest observation time; a
   tie at that time is AMBIGUOUS_CURRENT (refused, never broken by digest);
3. a baseline candidate's observation time is the later of its two Nasdaq
   Trader directory retrievals, exactly as ``load_retained_directory_master``
   computes it; its gap to the current observation is truncated to whole
   seconds exactly as the builder does and must lie inside the policy window;
4. the baseline is the candidate with the latest directory observation (the
   shortest admissible look-back, so new-listing status ends as early as the
   declared window allows); a tie is AMBIGUOUS_BASELINE; none is
   NO_BASELINE_IN_WINDOW.

The job writes nothing. Its only output is one JSON result on stdout. Exit 0
for ADMISSIONS_BUILT, 2 for any refusal. Observation clocks are the runs' own
recorded provenance (RETAINED_PROVENANCE_RETRIEVED_AT_UNVERIFIED). Admission
is a separate NEW_LISTING population: no IPO interpretation, no trading
eligibility, no ranking, no scheduler. PAPER/SHADOW only; LIVE_MONEY=false.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from app.us.new_listing_baseline import DEFAULT_MAX_RETRIEVAL_SKEW_SECONDS, DIRECTORY_URLS
from app.us.new_listing_baseline import SOURCE_ID as DIRECTORY_SOURCE_ID
from app.us.new_listing_retained import build_retained_new_listing_admissions
from app.us.new_listings import NewListingPolicy
from app.us.universe import UniverseError
from app.us.universe_store import OBSERVATION_CLOCK, UsUniverseStoreError, load_retained_us_universes

CONTRACT_VERSION = "us-new-listing-job-v1"
SELECTION_RULE = "LATEST_CURRENT_THEN_LATEST_BASELINE_IN_WINDOW_V1"
EXIT_CODES = {"ADMISSIONS_BUILT": 0, "REFUSED": 2}
REASONS = ("CONFIG_INVALID", "STORE_REFUSED", "NO_CURRENT_UNIVERSE", "AMBIGUOUS_CURRENT",
           "NO_BASELINE_IN_WINDOW", "AMBIGUOUS_BASELINE", "EVIDENCE_REFUSED", "EVIDENCE_UNREADABLE")
SAFETY = {
    "observation_clock": OBSERVATION_CLOCK,
    "ipo_interpretation": "NOT_ESTABLISHED",
    "trading_eligibility": "NOT_ESTABLISHED",
    "trading_effect": "NONE",
    "writes": "NONE",
    "scheduled": False,
    "mode": "SHADOW",
    "live_money": False,
    "execution_allowed": False,
    "promotion": "NOT_AUTHORIZED",
}


class NewListingJobError(RuntimeError):
    """A refusal; ``stage`` and ``reason`` (one of REASONS) are reported."""

    def __init__(self, stage, reason, detail=None):
        super().__init__(reason if detail is None else f"{reason}: {detail}")
        self.stage, self.reason, self.detail = stage, reason, detail


def parse_as_of(text) -> datetime:
    if type(text) is not str:
        raise NewListingJobError("INPUT", "CONFIG_INVALID", "as_of must be an ISO string")
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise NewListingJobError("INPUT", "CONFIG_INVALID", "as_of is not ISO 8601") from None
    if value.tzinfo is None or value.utcoffset() is None:
        raise NewListingJobError("INPUT", "CONFIG_INVALID", "as_of must be timezone-aware")
    return value


def _directory_observed_at(summary) -> datetime:
    """Later Nasdaq Trader directory retrieval, as load_retained_directory_master computes it."""
    times = [datetime.fromisoformat(record["retrieved_at"]) for record in summary["provenance"]
             if record["source_id"] == DIRECTORY_SOURCE_ID and record["url"] in DIRECTORY_URLS]
    if len(times) != len(DIRECTORY_URLS):
        # The store reader guarantees one record per directory URL; anything else is damage.
        raise NewListingJobError("SELECTION", "STORE_REFUSED", "retained summary lacks directory provenance")
    return max(times)


def select_new_listing_inputs(records, *, as_of: datetime, policy: NewListingPolicy) -> dict:
    """Pick (current, baseline) from loaded retained summaries; refuse on absence or ambiguity."""
    visible = [held for held in records if held.observed_at <= as_of]
    after = len(records) - len(visible)
    if not visible:
        raise NewListingJobError("SELECTION", "NO_CURRENT_UNIVERSE",
                                 f"{after} retained summaries all observed after as_of")
    latest = max(held.observed_at for held in visible)
    tied = [held for held in visible if held.observed_at == latest]
    if len(tied) != 1:
        raise NewListingJobError("SELECTION", "AMBIGUOUS_CURRENT",
                                 f"{len(tied)} retained summaries share observation time {latest.isoformat()}")
    current = tied[0]

    low, high = policy.min_window_days * 86400, policy.max_window_days * 86400
    candidates = []
    for held in visible:
        if held is current:
            continue
        directory_at = _directory_observed_at(held.summary)
        gap = int((current.observed_at - directory_at).total_seconds())
        if low <= gap <= high:
            candidates.append((directory_at, held))
    if not candidates:
        raise NewListingJobError("SELECTION", "NO_BASELINE_IN_WINDOW",
                                 f"no retained summary observed {policy.min_window_days}-"
                                 f"{policy.max_window_days} days before {current.observed_at.isoformat()}")
    newest = max(directory_at for directory_at, _ in candidates)
    chosen = [held for directory_at, held in candidates if directory_at == newest]
    if len(chosen) != 1:
        raise NewListingJobError("SELECTION", "AMBIGUOUS_BASELINE",
                                 f"{len(chosen)} baseline candidates share directory observation "
                                 f"{newest.isoformat()}")
    return {"current": current, "baseline": chosen[0], "baseline_directory_observed_at": newest,
            "visible": len(visible), "observed_after_as_of": after, "baseline_candidates": len(candidates)}


def run_us_new_listing_job(*, universe_directory, data_root, as_of: datetime, policy=None,
                           max_retrieval_skew_seconds: int = DEFAULT_MAX_RETRIEVAL_SKEW_SECONDS) -> dict:
    """Return the us-new-listing-job-v1 result; refusals raise NewListingJobError."""
    if type(as_of) is not datetime or as_of.tzinfo is None or as_of.utcoffset() is None:
        raise NewListingJobError("INPUT", "CONFIG_INVALID", "as_of must be an aware datetime")
    if not isinstance(data_root, (str, Path)) or not Path(data_root).is_absolute():
        raise NewListingJobError("INPUT", "CONFIG_INVALID", "data_root must be an absolute path")
    policy = NewListingPolicy() if policy is None else policy
    if type(policy) is not NewListingPolicy:
        raise NewListingJobError("INPUT", "CONFIG_INVALID", "policy must be a NewListingPolicy")
    try:
        policy.check()
    except UniverseError as exc:
        raise NewListingJobError("INPUT", "CONFIG_INVALID", str(exc)) from None
    try:
        records = load_retained_us_universes(universe_directory)
    except UsUniverseStoreError as exc:
        raise NewListingJobError("STORE", "STORE_REFUSED", exc.reason if exc.detail is None
                                 else f"{exc.reason}: {exc.detail}") from None

    selection = select_new_listing_inputs(records, as_of=as_of, policy=policy)
    current, baseline = selection["current"], selection["baseline"]
    try:
        built = build_retained_new_listing_admissions(
            data_root, baseline.summary, current.summary, as_of=as_of, policy=policy,
            max_retrieval_skew_seconds=max_retrieval_skew_seconds)
    except UniverseError as exc:
        raise NewListingJobError("BUILD", "EVIDENCE_REFUSED", str(exc)) from None
    except OSError as exc:
        raise NewListingJobError("BUILD", "EVIDENCE_UNREADABLE", type(exc).__name__) from None
    except ValueError as exc:  # malformed retained scanner JSON whose digest still matched
        raise NewListingJobError("BUILD", "EVIDENCE_REFUSED", type(exc).__name__) from None

    admissions = built["admissions"]
    return {
        "schema_version": CONTRACT_VERSION,
        "status": "ADMISSIONS_BUILT",
        "as_of": as_of.isoformat(),
        "policy": policy.as_dict(),
        "selection": {
            "rule": SELECTION_RULE,
            "retained_summaries": len(records),
            "visible_at_as_of": selection["visible"],
            "observed_after_as_of": selection["observed_after_as_of"],
            "baseline_candidates_in_window": selection["baseline_candidates"],
            "current_identity": current.identity,
            "current_observed_at": current.observed_at.isoformat(),
            "baseline_identity": baseline.identity,
            "baseline_observed_at": baseline.observed_at.isoformat(),
            "baseline_directory_observed_at": selection["baseline_directory_observed_at"].isoformat(),
        },
        "population": admissions["population"],
        "members": [member["ticker"] for member in admissions["members"]],
        "member_count": len(admissions["members"]),
        "new_to_directory": admissions["new_to_directory"],
        "excluded": admissions["excluded"],
        "in_normal_universe": admissions["in_normal_universe"],
        "result": built,
        **SAFETY,
    }


def _refusal(exc: NewListingJobError) -> dict:
    detail = None if exc.detail is None else str(exc.detail)[:200]
    return {"schema_version": CONTRACT_VERSION, "status": "REFUSED", "stage": exc.stage,
            "reason": exc.reason, "detail": detail, **SAFETY}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("--universe-dir", "--data-root", "--as-of"):
        parser.add_argument(name, required=True)
    args = parser.parse_args(argv)
    try:
        result = run_us_new_listing_job(universe_directory=args.universe_dir, data_root=args.data_root,
                                        as_of=parse_as_of(args.as_of))
    except NewListingJobError as exc:
        result = _refusal(exc)
    print(json.dumps(result, sort_keys=True))
    return EXIT_CODES[result["status"]]


if __name__ == "__main__":
    sys.exit(main())
