"""TODAY panel for the recorded EDGE-SHADOW-v1 report (presentation only).

Reads the ``shadow_report.json`` that ``app.edge.shadow`` writes after each
daily run (resolved through ``app.runtime_state``: ``EGX_EDGE_SHADOW_REPORT_PATH``
or ``edge-shadow/shadow_report.json`` in the runtime-state bundle). Nothing is
computed, ranked or decided here; the panel only says whether the recorded
report is the latest expected one (LATEST), older (STALE) or absent (MISSING).
Historical next-close entries are never shown as current. LIVE_MONEY=DISABLED.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from html import escape
from pathlib import Path

from app.edge.ops import CAIRO, CHECK_AFTER, RUN_DAYS, previous_run_day
from app.runtime_state import resolved_path

VERSION = "EDGE-SHADOW-v1"
MAX_BYTES = 4 * 1024 * 1024
MIN_CLOSED_FOR_JUDGEMENT = 40


def expected_session(now: datetime) -> date:
    """Newest EGX session a completed daily run can have recorded by ``now``.

    The run on Sun-Thu day D records session D-1 (previous Sun-Thu date); it is
    treated as complete once the health-check window (13:30 Cairo) has passed.
    EGX holidays are not known here, so a holiday reads as STALE, never as LATEST.
    """
    local = now.astimezone(CAIRO)
    day = local.date()
    run_day = day if day.weekday() in RUN_DAYS and (local.hour, local.minute) >= CHECK_AFTER \
        else previous_run_day(day)
    return previous_run_day(run_day)


def _valid(report) -> bool:
    if type(report) is not dict or report.get("version") != VERSION or report.get("live_money") != "DISABLED":
        return False
    try:
        date.fromisoformat(report["last_session"])
    except (KeyError, TypeError, ValueError):
        return False
    return type(report.get("arms")) is dict


def load_edge_shadow(now: datetime | None = None, path: str | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    configured = path if path is not None else resolved_path("edge_shadow")
    expected = expected_session(now).isoformat()
    base = {"status": "MISSING", "expected_session": expected, "report": None}
    if not configured or not Path(configured).is_absolute():
        return {**base, "reason": "no EDGE-SHADOW report is configured for this UI"}
    try:
        with Path(configured).open("rb") as stream:
            payload = stream.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            return {**base, "reason": "report too large"}
        report = json.loads(payload)
    except (OSError, ValueError):
        return {**base, "reason": "report not readable"}
    if not _valid(report):
        return {**base, "reason": "report is not a valid EDGE-SHADOW-v1 Paper/Shadow report"}
    status = "LATEST" if report["last_session"] >= expected else "STALE"
    return {"status": status, "expected_session": expected, "report": report, "reason": None}


def _fmt(value, pct=False):
    if value is None:
        return "n/a"
    return f"{value * 100:.1f}%" if pct else str(value)


def render_today(state) -> str:
    if state is None:
        return ""
    title = '<h2>EDGE-SHADOW-v1 forward Paper/Shadow (recorded report)</h2>'
    status = state["status"]
    if status == "MISSING":
        return (f'<section aria-label="EDGE-SHADOW-v1">{title}<p><span class="badge">MISSING</span> '
                f'{escape(state["reason"])}. No forward evidence is shown; expected session '
                f'{escape(state["expected_session"])}.</p></section>')
    rep = state["report"]
    if status == "LATEST":
        banner = (f'<span class="badge">LATEST REPORTED</span> Session {escape(rep["last_session"])}, '
                  f'generated {escape(str(rep.get("generated_at")))}. Recorded evidence, not a live feed.')
    else:
        banner = (f'<span class="badge">STALE</span> Last recorded session {escape(rep["last_session"])}; '
                  f'expected {escape(state["expected_session"])} (EGX holiday, or the shadow run/backup did not '
                  'complete). Historical only: not current truth; next-close entries are hidden.')
    rows, details = [], []
    for arm, a in rep["arms"].items():
        m = a.get("closed") or {}
        open_ = a.get("open") or []
        rows.append(f'<tr><td>{escape(arm)}</td><td>{m.get("trades", 0)}</td><td>{escape(_fmt(m.get("expectancy_r")))}</td>'
                    f'<td>{escape(_fmt(m.get("profit_factor")))}</td><td>{escape(_fmt(m.get("win_rate"), pct=True))}</td>'
                    f'<td>{len(open_)}</td><td>{a.get("late_excluded", 0)}</td></tr>')
        held = ", ".join(f'{escape(str(t.get("ticker")))} (since {escape(str(t.get("entry_date")))}, '
                         f'{escape(_fmt(t.get("net_return"), pct=True))})' for t in open_) or "none"
        line = f'<li>{escape(arm)} open as of {escape(rep["last_session"])}: {held}'
        if status == "LATEST":
            entries = ", ".join(escape(str(c.get("ticker"))) for c in a.get("enter_at_next_close") or []) or "none"
            line += f'; paper entries at the next session close: {entries}'
        details.append(line + "</li>")
    closed = max((((a.get("closed") or {}).get("trades") or 0) for a in rep["arms"].values()), default=0)
    note = ("" if closed >= MIN_CLOSED_FOR_JUDGEMENT else
            f'<p class="muted">Fewer than {MIN_CLOSED_FOR_JUDGEMENT} closed forward trades: statistics only, '
            'no judgement of the strategy.</p>')
    table = ('<table><thead><tr><th>Arm</th><th>Closed</th><th>Expectancy R</th><th>PF</th><th>Win rate</th>'
             '<th>Open</th><th>LATE excluded</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table>')
    return (f'<section aria-label="EDGE-SHADOW-v1">{title}<p>{banner}</p>{note}{table}<ul>{"".join(details)}</ul>'
            '<p class="muted">PAPER/SHADOW ONLY · LIVE MONEY DISABLED · a paper entry is not a fill.</p></section>')
