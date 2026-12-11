import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from app import us_run
from app.context.fetch import Fetcher
from app.us.new_listing_job import (
    CONTRACT_VERSION, SELECTION_RULE, NewListingJobError, main, run_us_new_listing_job)
from app.us.new_listing_retained import build_retained_new_listing_admissions
from app.us.new_listings import NewListingPolicy
from app.us.universe_store import load_retained_us_universes, retain_us_universe
from tests.test_us_new_listing_retained import AS_OF, BASELINE_AT, CURRENT_AT, pair, retain, summary
from tests.test_us_pipeline import NOW, Routes, fake_fetch, master_texts, scanner_payload

DAY = timedelta(days=1)


@pytest.fixture
def store(tmp_path):
    directory = tmp_path / "store"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    return directory


def keep(directory, universe):
    """Retain at a store clock one hour after the universe's latest retrieval."""
    latest = max(datetime.fromisoformat(record["retrieved_at"]) for record in universe["provenance"])
    return retain_us_universe(str(directory), universe, now=latest + timedelta(hours=1))


def tree(root):
    out = []
    for base, _, files in os.walk(root):
        for name in files:
            path = os.path.join(base, name)
            with open(path, "rb") as stream:
                out.append((path, stream.read()))
    return sorted(out)


def refused(reason, **kwargs):
    with pytest.raises(NewListingJobError) as caught:
        run_us_new_listing_job(**kwargs)
    assert caught.value.reason == reason, caught.value
    return caught.value


def job(store, data, as_of=AS_OF, **options):
    return run_us_new_listing_job(universe_directory=str(store), data_root=str(data), as_of=as_of, **options)


def test_job_selects_retained_pair_and_matches_direct_composition(tmp_path, store):
    data = tmp_path / "data"
    baseline, current = pair(data)
    held_baseline, held_current = keep(store, baseline), keep(store, current)
    before = tree(tmp_path)

    result = job(store, data)

    assert result["schema_version"] == CONTRACT_VERSION and result["status"] == "ADMISSIONS_BUILT"
    assert result["members"] == ["NEWCO"] and result["member_count"] == 1
    assert result["new_to_directory"] == 2 and result["excluded"]["BELOW_NEW_LISTING_LIQUIDITY_FLOOR"] == 1
    selection = result["selection"]
    assert selection["rule"] == SELECTION_RULE
    assert selection["current_identity"] == held_current["identity"]
    assert selection["baseline_identity"] == held_baseline["identity"]
    assert selection["retained_summaries"] == 2 and selection["visible_at_as_of"] == 2
    assert selection["observed_after_as_of"] == 0 and selection["baseline_candidates_in_window"] == 1
    assert selection["baseline_directory_observed_at"] == (BASELINE_AT + timedelta(seconds=1)).isoformat()
    direct = build_retained_new_listing_admissions(data, summary(baseline), summary(current), as_of=AS_OF)
    assert result["result"] == direct
    assert result["policy"] == NewListingPolicy().as_dict()
    assert result["trading_eligibility"] == "NOT_ESTABLISHED" and result["trading_effect"] == "NONE"
    assert result["ipo_interpretation"] == "NOT_ESTABLISHED" and result["writes"] == "NONE"
    assert result["mode"] == "SHADOW" and result["live_money"] is False and result["execution_allowed"] is False
    assert result["scheduled"] is False and result["promotion"] == "NOT_AUTHORIZED"
    json.dumps(result)
    # Read-only: neither the store nor the raw evidence changed.
    assert tree(tmp_path) == before


def test_summaries_observed_after_as_of_are_invisible(tmp_path, store):
    data = tmp_path / "data"
    baseline, current = pair(data)
    keep(store, baseline)
    keep(store, current)
    # Before the current observation, the baseline itself is the latest visible summary: nothing in window.
    error = refused("NO_BASELINE_IN_WINDOW", universe_directory=str(store), data_root=str(data),
                    as_of=CURRENT_AT - timedelta(hours=1))
    assert error.stage == "SELECTION"
    error = refused("NO_CURRENT_UNIVERSE", universe_directory=str(store), data_root=str(data),
                    as_of=BASELINE_AT)
    assert "2 retained summaries" in error.detail
    # A later summary does not displace the current one at an earlier as_of.
    later = retain(data, CURRENT_AT + 2 * DAY, extra=("NEWCO", "TINY"),
                   scanner_extra=(("NEWCO", 100000, 20), ("TINY", 10, 1)))
    keep(store, later)
    result = job(store, data)
    assert result["selection"]["observed_after_as_of"] == 1
    assert result["selection"]["current_observed_at"] == (CURRENT_AT + timedelta(seconds=2)).isoformat()


def test_latest_baseline_inside_the_window_is_chosen(tmp_path, store):
    data = tmp_path / "data"
    baseline, current = pair(data)
    keep(store, baseline)
    keep(store, current)
    closer = retain(data, BASELINE_AT + DAY)  # 29 days before current: in window and more recent
    too_recent = retain(data, CURRENT_AT - 10 * DAY)  # inside 28 days: never a baseline
    held_closer = keep(store, closer)
    keep(store, too_recent)
    result = job(store, data)
    assert result["selection"]["baseline_identity"] == held_closer["identity"]
    assert result["selection"]["baseline_candidates_in_window"] == 2
    assert result["members"] == ["NEWCO"]


def test_window_uses_the_directory_observation_exactly_as_the_builder(tmp_path, store):
    data = tmp_path / "data"
    current = retain(data, CURRENT_AT, extra=("NEWCO",), scanner_extra=(("NEWCO", 100000, 20),))
    keep(store, current)
    current_at = CURRENT_AT + timedelta(seconds=2)  # latest current retrieval (scanner)
    # Directory observed (at + 1 s) exactly 28 days before current; its scanner (at + 2 s) is one
    # second inside 28 days, so selecting by the store's observed_at would wrongly refuse it.
    edge = retain(data, current_at - 28 * DAY - timedelta(seconds=1))
    keep(store, edge)
    result = job(store, data)
    assert result["result"]["admissions"]["window_seconds"] == 28 * 86400
    assert result["selection"]["baseline_directory_observed_at"] == (current_at - 28 * DAY).isoformat()


def test_window_one_second_short_is_refused(tmp_path, store):
    data = tmp_path / "data"
    current = retain(data, CURRENT_AT, extra=("NEWCO",), scanner_extra=(("NEWCO", 100000, 20),))
    keep(store, current)
    keep(store, retain(data, CURRENT_AT + timedelta(seconds=2) - 28 * DAY))
    refused("NO_BASELINE_IN_WINDOW", universe_directory=str(store), data_root=str(data), as_of=AS_OF)
    # A narrower declared policy admits the same baseline.
    narrow = NewListingPolicy(min_window_days=27)
    assert job(store, data, policy=narrow)["status"] == "ADMISSIONS_BUILT"


def test_ties_are_refused_never_broken_by_digest(tmp_path, store):
    data = tmp_path / "data"
    baseline, current = pair(data)
    keep(store, baseline)
    keep(store, current)
    keep(store, retain(data, BASELINE_AT, size=6))  # same provenance, different size: a second baseline
    refused("AMBIGUOUS_BASELINE", universe_directory=str(store), data_root=str(data), as_of=AS_OF)

    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    other.chmod(0o700)
    keep(other, baseline)
    keep(other, current)
    keep(other, retain(data, CURRENT_AT, extra=("NEWCO", "TINY"),
                       scanner_extra=(("NEWCO", 100000, 20), ("TINY", 10, 1)), size=6))
    refused("AMBIGUOUS_CURRENT", universe_directory=str(other), data_root=str(data), as_of=AS_OF)


def test_store_and_evidence_refusals(tmp_path, store):
    data = tmp_path / "data"
    baseline, current = pair(data)
    keep(store, baseline)
    keep(store, current)
    error = refused("STORE_REFUSED", universe_directory=str(tmp_path / "missing"), data_root=str(data),
                    as_of=AS_OF)
    assert error.stage == "STORE" and "DIRECTORY_UNAVAILABLE" in error.detail
    error = refused("CONFIG_INVALID", universe_directory=str(store), data_root="relative/data", as_of=AS_OF)
    assert error.stage == "INPUT"
    refused("CONFIG_INVALID", universe_directory=str(store), data_root=str(data),
            as_of=AS_OF.replace(tzinfo=None))
    refused("CONFIG_INVALID", universe_directory=str(store), data_root=str(data), as_of=AS_OF,
            policy=NewListingPolicy(min_window_days=61))

    scanner = current["provenance"][2]["raw_sha256"]
    os.remove(data / "context" / "raw" / "tradingview_scanner" / f"{scanner}.json")
    error = refused("EVIDENCE_REFUSED", universe_directory=str(store), data_root=str(data), as_of=AS_OF)
    assert error.stage == "BUILD" and "scanner" in error.detail

    (store / "unexpected.txt").write_text("x")
    refused("STORE_REFUSED", universe_directory=str(store), data_root=str(data), as_of=AS_OF)


def test_cli_prints_one_result_and_exits_by_status(tmp_path, store, capsys):
    data = tmp_path / "data"
    baseline, current = pair(data)
    keep(store, baseline)
    keep(store, current)
    argv = ["--universe-dir", str(store), "--data-root", str(data)]
    assert main(argv + ["--as-of", AS_OF.isoformat()]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["status"] == "ADMISSIONS_BUILT" and printed["members"] == ["NEWCO"]
    assert main(argv + ["--as-of", BASELINE_AT.isoformat()]) == 2
    printed = json.loads(capsys.readouterr().out)
    assert printed["status"] == "REFUSED" and printed["reason"] == "NO_CURRENT_UNIVERSE"
    assert printed["live_money"] is False and printed["schema_version"] == CONTRACT_VERSION
    assert main(argv + ["--as-of", "2026-11-20T05:00:00"]) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "CONFIG_INVALID"


def test_us_run_retention_helper_is_opt_in_and_never_raises(tmp_path, store):
    recent = datetime.now(timezone.utc) - timedelta(minutes=1)
    universe = retain(tmp_path / "data", recent)
    assert us_run.retain_collected_universe(None, universe)["status"] == "NOT_CONFIGURED"
    first = us_run.retain_collected_universe(store, universe)
    assert first["status"] == "RETAINED" and first["retained_count"] == 1
    assert us_run.retain_collected_universe(store, universe)["status"] == "ALREADY_RETAINED"
    missing = us_run.retain_collected_universe(tmp_path / "missing", universe)
    assert missing["status"] == "REFUSED" and missing["reason"] == "DIRECTORY_UNAVAILABLE"
    # Provenance retrieved hours ago is refused by the store's lag gate, reported not raised.
    stale = retain(tmp_path / "data", recent - timedelta(hours=7))
    assert us_run.retain_collected_universe(store, stale)["reason"] == "OBSERVATION_BACKDATED"
    assert [held.identity for held in load_retained_us_universes(str(store))] == [first["identity"]]


def test_us_run_retains_the_published_universe_summary(tmp_path, store):
    nasdaq, other = master_texts()
    nasdaq += "UP|Up Inc|Q|N|N|100|N|N\n"
    scan = scanner_payload([("UP", "NASDAQ", 1e8, 100, "ISINUP")]
                           + [(f"N{i}", "NASDAQ", 10, 1, None) for i in range(1100)])
    yahoo = json.dumps({"chart": {"result": [{"meta": {"gmtoffset": -14400}, "timestamp": [1790947800],
                                              "indicators": {"quote": [{"close": [359.0]}]}}]}}).encode()
    opener = Routes({us_run.NASDAQ_LISTED_URL: nasdaq.encode(), us_run.OTHER_LISTED_URL: other.encode(),
                     us_run.SCANNER_URL: scan, "https://query1.finance.yahoo.com": yahoo})

    def run(**options):
        return us_run.run(data_root=str(tmp_path / "data"), state_dir=str(tmp_path / "state"), tv_python="/p",
                          tv_script="/s", size=2, now=NOW, fetcher=Fetcher(opener=opener, sleep=lambda s: None),
                          fetch=fake_fetch, **options)

    default = run()
    assert default["universe_retention"]["status"] == "NOT_CONFIGURED"
    assert os.listdir(store) == []
    report = run(universe_store=str(store))
    retention = report["universe_retention"]
    assert retention["status"] == "RETAINED" and retention["retained_count"] == 1
    (held,) = load_retained_us_universes(str(store))
    assert held.identity == retention["identity"] and held.summary == report["universe"]
    assert report["live_money"] is False
