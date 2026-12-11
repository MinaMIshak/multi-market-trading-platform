"""US universe history retention activation (Phase B/C/D slice).

* tools/us_nightly.sh provisions the US universe history store owner-writable
  only and passes it to app.us_run (never chmod-ing an existing directory, never
  passing a relative path that would make us_run skip ranking), and does not
  schedule the new-listing job;
* the US UI/SYSTEM summary projects the run's reported retention outcome
  read-only, labelled with the report's own time and never repaired.

PAPER/SHADOW only; LIVE_MONEY=false.
"""
import json
import os
import stat
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import us_run
from app.ui.us import RETENTION_SCOPE, render_us, retention_status, summary
from app.us.universe_store import RESULT_SCHEMA, load_retained_us_universes
from tests.test_us_new_listing_retained import retain
from tests.test_us_pipeline import run_with_fakes

ROOT = Path(__file__).parents[1]
NIGHTLY = ROOT / "tools" / "us_nightly.sh"
SEP = "\x1f"
FAKE_PYTHON = ("#!/bin/sh\n"
               "for arg in \"$@\"; do printf '%s\\037' \"$arg\"; done >> \"$US_NIGHTLY_RECORD\"\n"
               "printf '\\n' >> \"$US_NIGHTLY_RECORD\"\n"
               "exit 0\n")


def run_nightly(tmp_path, **overrides):
    """Run the real nightly script with a recording stand-in interpreter (no network, no Python)."""
    fake = tmp_path / "fake-python"
    fake.write_text(FAKE_PYTHON)
    fake.chmod(0o755)
    record = tmp_path / "record.txt"
    state = tmp_path / "state"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "EGX_STATE": str(state), "EGX_PYTHON": str(fake),
           "EGX_TV_PYTHON": "/nonexistent/tv-python", "EGX_US_DATA": str(tmp_path / "us-data"),
           "EGX_OPERATIONAL_DB": str(tmp_path / "platform.db"), "EGX_OPERATIONAL_DATA": str(tmp_path / "data"),
           "EGX_BUILD_REVISION": "test", "US_NIGHTLY_RECORD": str(record), **overrides}
    result = subprocess.run(["/bin/sh", str(NIGHTLY)], cwd=ROOT, env=env, capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, result.stderr
    calls = [line.split(SEP)[:-1] for line in record.read_text().splitlines()]
    (log,) = (state / "us-nightly").glob("*.log")
    return state, calls, log.read_text()


def us_run_call(calls):
    (call,) = [args for args in calls if args[:2] == ["-m", "app.us_run"]]
    return call


def test_nightly_provisions_store_owner_writable_and_passes_it_to_us_run(tmp_path):
    old = os.umask(0o002)  # a group-writable inherited umask must not leak into the store
    try:
        state, calls, log = run_nightly(tmp_path)
    finally:
        os.umask(old)
    store = state / "us-universe-history"
    info = os.lstat(store)
    assert stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
    assert stat.S_IMODE(info.st_mode) & 0o022 == 0
    call = us_run_call(calls)
    assert call[-2:] == ["--universe-store", str(store)] and Path(call[-1]).is_absolute()
    assert call.count("--universe-store") == 1
    assert "--state" in call and call[call.index("--state") + 1] == str(state / "us")
    assert "END us_run exit=0" in log and "CHAIN_DONE live_money=DISABLED" in log
    assert "UNIVERSE_STORE" not in log
    # The new-listing job is not scheduled by the nightly chain (its result labels scheduled=false).
    assert not any("app.us.new_listing_job" in args for args in calls)
    code = "\n".join(line for line in NIGHTLY.read_text().splitlines() if not line.lstrip().startswith("#"))
    assert "new_listing_job" not in code


def test_nightly_honours_absolute_override_and_never_chmods_an_existing_directory(tmp_path):
    store = tmp_path / "shared-store"
    store.mkdir()
    store.chmod(0o775)  # group-writable: the store must refuse it, the script must not repair it
    _, calls, _ = run_nightly(tmp_path, EGX_US_UNIVERSE_STORE=str(store))
    assert us_run_call(calls)[-2:] == ["--universe-store", str(store)]
    assert stat.S_IMODE(os.lstat(store).st_mode) == 0o775
    universe = retain(tmp_path / "data", datetime.now(timezone.utc) - timedelta(minutes=1))
    refused = us_run.retain_collected_universe(store, universe)
    assert refused == {"schema_version": RESULT_SCHEMA, "status": "REFUSED", "reason": "DIRECTORY_UNSAFE",
                       "detail": None}
    assert os.listdir(store) == []


def test_nightly_refuses_to_pass_a_relative_store_but_still_ranks(tmp_path):
    _, calls, log = run_nightly(tmp_path, EGX_US_UNIVERSE_STORE="relative/store")
    call = us_run_call(calls)
    assert "--universe-store" not in call and call[-2:] == ["--size", "500"]
    assert "UNIVERSE_STORE_NOT_ABSOLUTE" in log and "END us_run exit=0" in log
    assert not (ROOT / "relative").exists() and not (tmp_path / "relative").exists()


def test_nightly_store_creation_failure_is_logged_and_reported_not_fatal(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    _, calls, log = run_nightly(tmp_path, EGX_US_UNIVERSE_STORE=str(blocker / "store"))
    assert us_run_call(calls)[-2:] == ["--universe-store", str(blocker / "store")]
    assert "UNIVERSE_STORE_UNAVAILABLE" in log and "END us_run exit=0" in log
    universe = retain(tmp_path / "data", datetime.now(timezone.utc) - timedelta(minutes=1))
    assert us_run.retain_collected_universe(blocker / "store", universe)["reason"] == "DIRECTORY_UNAVAILABLE"


@pytest.fixture
def report(tmp_path):
    loaded, _ = run_with_fakes(tmp_path)
    return loaded


def retained_field(identity="a" * 64, count=3, status="RETAINED"):
    return {"schema_version": RESULT_SCHEMA, "status": status, "identity": identity,
            "observed_at": "2026-10-03T06:59:00+00:00", "retained_count": count}


def test_summary_projects_reported_retention_with_report_time(report):
    assert report["universe_retention"] == {"schema_version": RESULT_SCHEMA, "status": "NOT_CONFIGURED"}
    projected = summary(report)["universe_retention"]
    assert projected == {"status": "NOT_CONFIGURED", "scope": RETENTION_SCOPE,
                         "reported_at": report["generated_at"], "new_listing_job": "NOT_SCHEDULED"}
    for status in ("RETAINED", "ALREADY_RETAINED"):
        held = retention_status({**report, "universe_retention": retained_field(status=status)})
        assert held == {"status": status, "identity": "a" * 64, "observed_at": "2026-10-03T06:59:00+00:00",
                        "retained_count": 3, "scope": RETENTION_SCOPE, "reported_at": report["generated_at"],
                        "new_listing_job": "NOT_SCHEDULED"}
    refused = retention_status({**report, "universe_retention": {
        "schema_version": RESULT_SCHEMA, "status": "REFUSED", "reason": "DIRECTORY_UNSAFE", "detail": None}})
    assert refused["status"] == "REFUSED" and refused["reason"] == "DIRECTORY_UNSAFE"
    legacy = {key: value for key, value in report.items() if key != "universe_retention"}
    assert retention_status(legacy)["status"] == "NOT_REPORTED"


@pytest.mark.parametrize("field", [
    None, "RETAINED", [], {"status": "RETAINED"},
    {**retained_field(), "schema_version": "us-universe-retention-v0"},
    {"schema_version": RESULT_SCHEMA, "status": "UNKNOWN"},
    {"schema_version": RESULT_SCHEMA, "status": "NOT_CONFIGURED", "identity": "a" * 64},
    retained_field(identity="A" * 64), retained_field(identity="a" * 63), retained_field(identity=None),
    retained_field(count=0), retained_field(count=True), retained_field(count="3"),
    {**retained_field(), "observed_at": "2026-10-03T06:59:00"},
    {**retained_field(), "observed_at": "yesterday"},
    {**retained_field(), "extra": 1},
    {key: value for key, value in retained_field().items() if key != "retained_count"},
    {"schema_version": RESULT_SCHEMA, "status": "REFUSED", "reason": "NOT_A_REASON", "detail": None},
    {"schema_version": RESULT_SCHEMA, "status": "REFUSED", "reason": "STORE_BUSY", "detail": 7},
    {"schema_version": RESULT_SCHEMA, "status": "REFUSED", "reason": "STORE_BUSY"},
])
def test_malformed_retention_fields_are_invalid_never_repaired(report, field):
    projected = retention_status({**report, "universe_retention": field})
    assert projected == {"status": "INVALID", "scope": RETENTION_SCOPE, "reported_at": report["generated_at"],
                         "new_listing_job": "NOT_SCHEDULED"}


def test_us_evidence_renders_escaped_retention_row(report):
    html = render_us({**report, "universe_retention": retained_field()}, "TODAY")
    assert "Universe history retention (new-listing baseline)" in html
    assert "RETAINED (reported " in html and "3 retained" in html and "aaaaaaaaaaaa observed" in html
    assert "new-listing job NOT_SCHEDULED" in html
    hostile = render_us({**report, "generated_at": "<script>x</script>",
                         "universe_retention": {"schema_version": RESULT_SCHEMA, "status": "<b>"}}, "PERFORMANCE")
    assert "<script>x</script>" not in hostile and "INVALID (reported &lt;script&gt;" in hostile


def test_retained_by_real_us_run_round_trips_through_the_projection(tmp_path):
    store = tmp_path / "store"
    store.mkdir(mode=0o700)
    store.chmod(0o700)
    universe = retain(tmp_path / "data", datetime.now(timezone.utc) - timedelta(minutes=1))
    field = us_run.retain_collected_universe(store, universe)
    projected = retention_status({"generated_at": "2026-10-03T07:00:00+00:00", "universe_retention": field})
    (held,) = load_retained_us_universes(str(store))
    assert projected["status"] == "RETAINED" and projected["identity"] == held.identity
    assert projected["retained_count"] == 1 and projected["observed_at"] == held.observed_at.isoformat()
    again = retention_status({"generated_at": "2026-10-03T07:00:00+00:00",
                              "universe_retention": us_run.retain_collected_universe(store, universe)})
    assert again["status"] == "ALREADY_RETAINED" and again["identity"] == held.identity
    assert json.dumps(projected, sort_keys=True)  # SYSTEM-renderable plain JSON values
