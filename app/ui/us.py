"""US research output (US-RANK-v1) for TODAY / SWING / PRE-SURGE / PERFORMANCE.

Renders the recorded US ranking report only, with the shared dashboard
components. US evidence is never merged with EGX evidence. LIVE MONEY DISABLED.
"""
import json
import re
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path

from app.runtime_state import resolved_path
from app.ui.dashboard import (details, render_candidate_table, render_cards, render_insights, render_legend,
                              render_no_trade, render_session_context)
from app.us.universe_store import RESULT_SCHEMA as RETENTION_SCHEMA
from app.us.universe_store import STORE_REASONS

SCHEMA = "us-ranking-report-v1"
MAX_BYTES = 16 * 1024 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}")
# The retention outcome belongs to the run that wrote the report, never to "now".
RETENTION_SCOPE = "REPORTED_BY_LAST_US_RUN"
NEW_LISTING_JOB = "NOT_SCHEDULED"


def _aware_iso(value):
    if type(value) is not str:
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def retention_status(report):
    """Read-only projection of the run's ``universe_retention`` field (us-universe-retention-v1).

    NOT_REPORTED when the report predates retention reporting; INVALID for any
    shape the producer cannot emit (never repaired or guessed). The outcome is
    labelled with the report's own generation time; it is not current state.
    """
    base = {"scope": RETENTION_SCOPE, "reported_at": report.get("generated_at"),
            "new_listing_job": NEW_LISTING_JOB}
    if "universe_retention" not in report:
        return {"status": "NOT_REPORTED", **base}
    raw = report["universe_retention"]
    invalid = {"status": "INVALID", **base}
    if type(raw) is not dict or raw.get("schema_version") != RETENTION_SCHEMA:
        return invalid
    status = raw.get("status")
    if status == "NOT_CONFIGURED" and set(raw) == {"schema_version", "status"}:
        return {"status": status, **base}
    if status == "REFUSED" and set(raw) == {"schema_version", "status", "reason", "detail"}:
        if raw["reason"] not in STORE_REASONS or (raw["detail"] is not None and type(raw["detail"]) is not str):
            return invalid
        return {"status": status, "reason": raw["reason"], **base}
    if status in ("RETAINED", "ALREADY_RETAINED") and set(raw) == {
            "schema_version", "status", "identity", "observed_at", "retained_count"}:
        identity, count = raw["identity"], raw["retained_count"]
        if (type(identity) is not str or _SHA256.fullmatch(identity) is None or not _aware_iso(raw["observed_at"])
                or type(count) is not int or count < 1):
            return invalid
        return {"status": status, "identity": identity, "observed_at": raw["observed_at"],
                "retained_count": count, **base}
    return invalid


def load_us_ranking():
    configured = resolved_path("us_ranking")
    if not configured or not Path(configured).is_absolute():
        return None
    try:
        with Path(configured).open("rb") as stream:
            payload = stream.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            return None
        report = json.loads(payload)
    except (OSError, ValueError):
        return None
    if (type(report) is not dict or report.get("schema") != SCHEMA or report.get("live_money") is not False
            or report.get("market") != "US" or not isinstance(report.get("symbols"), list)):
        return None
    return report


def summary(report):
    if report is None:
        return {"status": "UNAVAILABLE"}
    return {"status": "AVAILABLE", "rank_version": report["rank_version"], "session": report["session"],
            "generated_at": report["generated_at"], "provider": report["provider"], "admission": report["admission"],
            "licensing": report["licensing"], "symbols_ranked": report["symbols_ranked"], "counts": report["counts"],
            "acquisition": report.get("acquisition"), "freshness": report.get("freshness"),
            "sessions": (report.get("sessions") or {}).get("status"),
            "cross_check": (report.get("cross_check") or {}).get("counts"), "performance": report.get("performance"),
            "universe_retention": retention_status(report)}


def _retention_text(retention):
    text = f'{retention["status"]} (reported {retention["reported_at"]})'
    if "reason" in retention:
        text += f' · reason {retention["reason"]}'
    if "identity" in retention:
        text += (f' · {retention["retained_count"]} retained · latest {retention["identity"][:12]} observed '
                 f'{retention["observed_at"]}')
    return text + f' · new-listing job {retention["new_listing_job"]}'


def coverage(report):
    """Card inputs derived from the US report itself (US has no shared coverage reader)."""
    if report is None:
        return None
    acquired = (report.get("acquisition") or {}).get("ACQUIRED", 0)
    current = Counter(r.get("freshness") for r in report["symbols"]).get("CURRENT", 0)
    return [{"level": "admitted_symbols", "count": acquired if report["admission"] == "ADMITTED" else 0},
            {"level": "admitted_current_symbols", "count": current if report["admission"] == "ADMITTED" else 0}]


def _evidence(report):
    universe, sessions, checks = report.get("universe") or {}, report.get("sessions") or {}, report.get("cross_check") or {}
    rows = [("Universe rule", universe.get("rule")), ("Universe size / eligible",
                                                      f'{universe.get("size")} / {universe.get("eligible")}'),
            ("Liquidity floor (30-day avg $ volume)", universe.get("floor_avg_dollar_volume_30d")),
            ("Universe history retention (new-listing baseline)", _retention_text(retention_status(report))),
            ("Acquisition", ", ".join(f"{k} {v}" for k, v in (report.get("acquisition") or {}).items())),
            ("Session verification", f'{sessions.get("status")} · expected {sessions.get("expected_session")} · '
                                     f'conflicts {len(sessions.get("conflicts") or {})}'),
            ("Cross-check (Yahoo sample)", ", ".join(f"{k} {v}" for k, v in (checks.get("counts") or {}).items())
             + f' · tolerance {checks.get("tolerance_pct")}%'),
            ("Costs (lifecycle simulation)", f'slippage {report["costs"]["slippage"]}, commission '
                                             f'{report["costs"]["commission"]} per side')]
    return ("<table><tbody>" + "".join(f"<tr><th>{escape(k)}</th><td>{escape(str(v))}</td></tr>" for k, v in rows)
            + "</tbody></table>")


def _lifecycles(report):
    rows = "".join(f'<tr><td><span class="tk">{escape(item["ticker"])}</span></td><td>{escape(item["session"])}</td>'
                   f'<td><span class="badge {escape(item["classification"])}">{escape(item["classification"])}</span></td>'
                   f'<td>{escape(item["status"])}</td><td class="num">{escape(str(item.get("entry") or "—"))}</td>'
                   f'<td class="num">{escape(str(item.get("net_return_pct") or "—"))}</td></tr>'
                   for item in report.get("lifecycles") or [])
    return ('<section aria-label="US Paper/Shadow lifecycles"><h2>US system-generated Paper/Shadow candidates</h2>'
            '<p class="muted">Simulated from bars after the candidate session only; PENDING_ENTRY until the next '
            'NYSE session. A candidate is not a fill.</p><div class="table-wrap"><table><thead><tr><th>Ticker</th>'
            '<th>Session</th><th>Class</th><th>Status</th><th class="num">Entry</th><th class="num">Net %</th></tr>'
            f'</thead><tbody>{rows or "<tr><td colspan=6>none yet</td></tr>"}</tbody></table></div></section>')


def _performance(report):
    perf = report.get("performance") or {}
    items = "".join(f"<li>{escape(str(k))}: {escape(str(v))}</li>" for k, v in perf.items())
    return f'<section aria-label="US performance"><h2>US Paper/Shadow performance</h2><ul>{items}</ul></section>'


def _volume_screen(report):
    rows = [r for r in report["symbols"] if (r.get("volume_ratio_20") or 0) >= 1.5 and (r.get("momentum_20_pct") or 0) > 0]
    body = "".join(f'<tr><td><span class="tk">{escape(r["ticker"])}</span><span class="co">{escape(r.get("company") or "")}'
                   f'</span></td><td class="num">{r["volume_ratio_20"]}×</td><td class="num">{r["momentum_20_pct"]}</td>'
                   f'<td><span class="badge {escape(r["classification"])}">{escape(r["classification"])}</span></td></tr>'
                   for r in rows)
    return ('<section aria-label="US volume expansion screen"><h2>US volume and momentum expansion screen</h2>'
            '<p class="muted">Volume ≥ 1.5× its 20-session average with positive 20-session momentum. Explainable '
            'screen, not a prediction.</p><div class="table-wrap"><table><thead><tr><th>Symbol</th>'
            '<th class="num">Volume ×20s</th><th class="num">Mom. 20s %</th><th>Class</th></tr></thead>'
            f'<tbody>{body or "<tr><td colspan=4>none</td></tr>"}</tbody></table></div></section>')


def render_us(report, section):
    if report is None:
        return ('<section aria-label="US research"><h2>US</h2><p>US ranking: UNAVAILABLE (no verified US ranking '
                'report in the runtime state). US readiness is not claimed.</p></section>')
    content = '<section aria-label="US research"><h2>US market (NYSE / Nasdaq)</h2>'
    content += render_session_context(report)
    if section in ("TODAY", "SWING"):
        content += render_cards(report, coverage(report))
        content += render_insights(report)
        content += render_candidate_table(report, table_id=f"us-{section.lower()}-candidates",
                                          title="US candidates and watchlist")
        content += render_legend().replace("EGX-RANK-v1", "US-RANK-v1 (EGX-RANK-v1 rules, US liquidity profile)")
        content += render_no_trade(report)
    if section == "SWING":
        content += _lifecycles(report)
    if section == "PRE-SURGE":
        content += _volume_screen(report)
    if section == "PERFORMANCE":
        content += _performance(report)
    content += details("US data evidence (universe, sessions, cross-check, costs)", _evidence(report))
    return content + "</section>"
