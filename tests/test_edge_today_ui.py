"""TODAY panel for the recorded EDGE-SHADOW-v1 report: LATEST / STALE / MISSING, presentation only."""
import json
from datetime import datetime, timezone

import pytest

from app.ui.edge_shadow import expected_session, load_edge_shadow, render_today

SAT = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


def report(last_session="2026-12-23"):
    open_pos = {"ticker": "TWSA", "entry_date": "2026-12-21", "net_return": 0.012, "reason": "OPEN"}
    return {"version": "EDGE-SHADOW-v1", "live_money": "DISABLED", "forward_start": "2026-12-10",
            "last_session": last_session, "generated_at": "2026-12-24T11:00:05Z", "ledger_records": 10,
            "last_regime_on": False,
            "arms": {"TOPK": {"closed": {"trades": 5, "expectancy_r": -0.386, "profit_factor": 0.061, "win_rate": 0.2},
                              "closed_trades": [], "open": [open_pos], "late_excluded": 0,
                              "enter_at_next_close": [{"ticker": "ARAB", "rank": 90, "signal_date": last_session}]},
                     "TOPK_R": {"closed": {"trades": 0}, "closed_trades": [], "open": [], "late_excluded": 0,
                                "enter_at_next_close": []}}}


def write(tmp_path, doc):
    path = tmp_path / "shadow_report.json"
    path.write_text(json.dumps(doc))
    return str(path)


@pytest.mark.parametrize("now,expected", [
    (SAT, "2026-12-23"),                                                  # weekend: Thursday's run recorded Wednesday
    (datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc), "2026-12-23"),   # Thu 14:00 Cairo, after the check window
    (datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc), "2026-12-22"),    # Thu 10:00 Cairo, before today's run
    (datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc), "2026-12-24"),   # Sun after the run: Thursday's session
])
def test_expected_session_follows_the_daily_run_schedule(now, expected):
    assert expected_session(now).isoformat() == expected


def test_latest_report_is_labelled_latest_and_shows_next_close_entries(tmp_path):
    state = load_edge_shadow(SAT, write(tmp_path, report("2026-12-23")))
    assert state["status"] == "LATEST"
    html = render_today(state)
    assert "LATEST REPORTED" in html and "not a live feed" in html
    assert "ARAB" in html and "TWSA" in html and "-0.386" in html
    assert "Fewer than 40 closed forward trades" in html


def test_stale_report_is_labelled_historical_and_hides_next_close_entries(tmp_path):
    state = load_edge_shadow(SAT, write(tmp_path, report("2026-12-17")))
    assert state["status"] == "STALE" and state["expected_session"] == "2026-12-23"
    html = render_today(state)
    assert "STALE" in html and "not current truth" in html
    assert "ARAB" not in html and "next session close" not in html
    assert "TWSA" in html  # open positions stay visible, dated by the recorded session


@pytest.mark.parametrize("doc", [None, {**report(), "version": "EDGE-SHADOW-v2"},
                                 {**report(), "live_money": "ENABLED"}, {**report(), "last_session": "soon"}])
def test_missing_or_invalid_report_is_missing_and_shows_no_evidence(tmp_path, doc):
    path = str(tmp_path / "absent.json") if doc is None else write(tmp_path, doc)
    state = load_edge_shadow(SAT, path)
    assert state["status"] == "MISSING" and state["report"] is None
    html = render_today(state)
    assert "MISSING" in html and "ARAB" not in html and "TOPK" not in html


def test_unconfigured_report_is_missing(monkeypatch):
    monkeypatch.delenv("EGX_EDGE_SHADOW_REPORT_PATH", raising=False)
    monkeypatch.delenv("EGX_RUNTIME_STATE_DIR", raising=False)
    monkeypatch.delenv("EGX_RUNTIME_STATE_POINTER", raising=False)
    assert load_edge_shadow(SAT)["status"] == "MISSING"


def test_today_page_shows_the_panel_only_on_egx_today(tmp_path, monkeypatch):
    from app.ui.product import product_state, render_product
    monkeypatch.setenv("EGX_EDGE_SHADOW_REPORT_PATH", write(tmp_path, report("2026-12-23")))
    operational = {"configured": False, "available": False, "status": "UNKNOWN", "symbols": []}
    panel = load_edge_shadow(SAT)
    today = product_state(operational, "EGX", "TODAY", edge_shadow=panel)
    assert today["edge_shadow"]["status"] == "LATEST"
    assert "EDGE-SHADOW-v1 forward Paper/Shadow" in render_product(today)
    swing = product_state(operational, "EGX", "SWING", edge_shadow=panel)
    assert swing["edge_shadow"] is None
    assert "EDGE-SHADOW-v1 forward Paper/Shadow" not in render_product(swing)
    us = product_state(operational, "US", "TODAY", edge_shadow=panel)
    assert us["edge_shadow"] is None
