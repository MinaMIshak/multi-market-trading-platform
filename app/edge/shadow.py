"""EDGE-SHADOW-v1: daily forward Paper/Shadow of the EDGE-BT-v1 arms that passed (TOPK_R, TOPK as control).

PAPER/SHADOW ONLY. LIVE_MONEY=DISABLED. Candidate != fill.

Timing: the EGX bars for session S are acquired the next morning (08:30 chain).
This job runs after that, records the decision for S in an append-only,
hash-chained ledger, and the paper entry happens at the close of the next
session (S+1), exactly as in the backtest. Performance is computed only from
ledger decisions (never from a recomputation), and only from decisions that were
recorded before their entry session's close; later ones are marked LATE and
excluded.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from app.edge import backtest as bt

VERSION = "EDGE-SHADOW-v1"
FORWARD_START = "2026-12-10"  # first session after the EDGE-BT-v1 data (last 2026-12-09)
ARMS = ("TOPK_R", "TOPK")
ENTRY_DEADLINE_UTC = "12:00"  # 14:00 Cairo, before the EGX close
GENESIS = "0" * 64
# Files whose content defines the decisions under test. Any change needs a new VERSION and a new ledger.
RULE_FILES = ("app/edge/backtest.py", "app/strategies/egx_ranking.py", "app/paper/system_candidates.py")
ROOT = Path(__file__).resolve().parents[2]


class RulesChanged(RuntimeError):
    pass


def rules_sha(root=ROOT):
    digest = hashlib.sha256()
    for name in RULE_FILES:
        digest.update(name.encode() + b"\0" + (root / name).read_bytes())
    return digest.hexdigest()


def _hash(payload, prev):
    return hashlib.sha256((prev + json.dumps(payload, sort_keys=True)).encode()).hexdigest()


def read_ledger(lines):
    """Parse and verify the chain. Raises ValueError on any break."""
    records, prev = [], GENESIS
    for n, line in enumerate(l for l in lines if l.strip()):
        rec = json.loads(line)
        payload = {k: v for k, v in rec.items() if k not in ("hash", "prev_hash")}
        if rec.get("prev_hash") != prev or rec.get("hash") != _hash(payload, prev):
            raise ValueError(f"ledger chain broken at record {n}")
        records.append(rec)
        prev = rec["hash"]
    return records


def new_records(ledger, prepared, sessions, regimes, *, now, revision, rules):
    """Ledger lines (str) for every forward session not yet recorded."""
    pinned = next((r["rules_sha"] for r in reversed(ledger) if r.get("rules_sha")), None)
    if pinned and pinned != rules:
        raise RulesChanged(f"decision rules changed under {VERSION} (ledger {pinned[:12]}, code {rules[:12]}); "
                           "register a new version with its own ledger instead")
    done = {r["session"] for r in ledger}
    prev = ledger[-1]["hash"] if ledger else GENESIS
    out = []
    for session in sessions:
        if session < FORWARD_START or session in done:
            continue
        topk = bt.signals_for_session(prepared, session)["TOPK"]
        regime = regimes[session]
        picks = [{"ticker": c["ticker"], "rank": c["rank"]} for c in topk]
        payload = {"version": VERSION, "session": session, "recorded_at": now, "build_revision": revision,
                   "rules_sha": rules,
                   "regime_on": regime["on"], "breadth": regime["breadth"],
                   "arms": {"TOPK": picks, "TOPK_R": picks if regime["on"] is True else []}}
        rec_hash = _hash(payload, prev)
        out.append(json.dumps({**payload, "prev_hash": prev, "hash": rec_hash}, sort_keys=True))
        prev = rec_hash
    return out


def _entry_index(p, session):
    i = p.index.get(session)
    return None if i is None or i + 1 >= len(p.bars) else i + 1


def evaluate(ledger, by_ticker, sessions):
    """Forward trades per arm from ledger decisions; open positions are marked to the last close."""
    next_session = {s: sessions[n + 1] for n, s in enumerate(sessions[:-1])}
    arms = {}
    for arm in ARMS:
        proposals, late, pending = [], 0, []
        for rec in ledger:
            entry_session = next_session.get(rec["session"])
            for pick in rec["arms"][arm]:
                p = by_ticker.get(pick["ticker"])
                if p is None or p.index.get(rec["session"]) is None:
                    continue
                if entry_session is None or _entry_index(p, rec["session"]) is None:
                    pending.append({"ticker": pick["ticker"], "signal_date": rec["session"], "rank": pick["rank"]})
                    continue
                if rec["recorded_at"] > f"{entry_session}T{ENTRY_DEADLINE_UTC}":
                    late += 1
                    continue
                i = p.index[rec["session"]]
                trade = bt.close_trade(p, i, kind="TOPK", slippage=float(bt.SLIPPAGE), commission=float(bt.COMMISSION))
                if trade is None:  # still open: occupy the slot, mark to market
                    e = i + 1
                    last = p.bars[-1].close
                    risk = bt.DISASTER_ATR * p.atr14[i]
                    net = bt._net(p.bars[e].close, last, float(bt.SLIPPAGE), float(bt.COMMISSION))
                    trade = {"entry_date": p.bars[e].date, "exit_date": "9999-12-31", "entry": p.bars[e].close,
                             "exit": last, "reason": "OPEN", "net_return": net,
                             "net_r": net * p.bars[e].close / risk, "mae_r": 0.0, "mfe_r": 0.0,
                             "sessions_held": len(p.bars) - 1 - e,
                             "planned_exit_after_sessions": bt.TOPK_HOLD,
                             "stop": round(p.bars[e].close - risk, 4)}
                proposals.append({**trade, "ticker": pick["ticker"], "signal_date": rec["session"],
                                  "rank": pick["rank"]})
        admitted = bt.admit(proposals)
        closed = [t for t in admitted if t["reason"] != "OPEN"]
        open_ = [t for t in admitted if t["reason"] == "OPEN"]
        free = bt.SLOTS - len(open_)
        held = {t["ticker"] for t in open_}
        to_enter = [c for c in pending if c["ticker"] not in held][:max(free, 0)]
        arms[arm] = {"closed": bt.metrics(closed, with_ci=True), "closed_trades": closed, "open": open_,
                     "enter_at_next_close": to_enter, "late_excluded": late}
    return arms


def report(ledger, arms, *, last_session, generated_at):
    return {"version": VERSION, "live_money": "DISABLED", "forward_start": FORWARD_START,
            "last_session": last_session, "generated_at": generated_at, "ledger_records": len(ledger),
            "last_regime_on": ledger[-1]["regime_on"] if ledger else None,
            "arms": {a: {k: v for k, v in d.items()} for a, d in arms.items()}}


def markdown(rep):
    lines = [f"# {rep['version']} — EGX forward Paper/Shadow", "",
             f"Last session: {rep['last_session']}. Forward since {rep['forward_start']}. "
             f"Regime ON: {rep['last_regime_on']}. Ledger records: {rep['ledger_records']}. LIVE_MONEY=DISABLED.", ""]
    for arm, a in rep["arms"].items():
        m = a["closed"]
        lines += [f"## {arm}", "",
                  f"Closed trades: {m.get('trades', 0)}; expectancy R: {m.get('expectancy_r')}; "
                  f"PF: {m.get('profit_factor')}; win rate: {m.get('win_rate')}; late excluded: {a['late_excluded']}.",
                  "", "Paper entries at the next session's close:"]
        lines += [f"- {c['ticker']} (score {c['rank']}, signal {c['signal_date']})" for c in a["enter_at_next_close"]] \
            or ["- none"]
        lines += ["", "Open positions:"]
        lines += [f"- {t['ticker']}: entry {t['entry']} on {t['entry_date']}, last {t['exit']}, "
                  f"net {t['net_return'] * 100:.2f}%, held {t['sessions_held']}/{bt.TOPK_HOLD}, "
                  f"close-stop {t['stop']}" for t in a["open"]] or ["- none"]
        lines.append("")
    return "\n".join(lines) + "\n"


def run_daily(series_list, ledger_lines, *, revision=None, now=None, rules=None):
    """Returns (new ledger lines, report dict). Pure: the caller does the I/O."""
    now = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ledger = read_ledger(ledger_lines)
    prepared = [p for p in (bt.prepare(s.ticker, s.bars) for s in series_list) if len(p.bars) >= 61]
    counts = {}
    for p in prepared:
        for b in p.bars:
            counts[b.date] = counts.get(b.date, 0) + 1
    floor = max(10, int(0.30 * len(prepared)))
    sessions = sorted(d for d, n in counts.items() if n >= floor)
    regimes = bt.regime(prepared, sessions)
    added = new_records(ledger, prepared, sessions, regimes, now=now, revision=revision,
                        rules=rules or rules_sha())
    ledger = ledger + [json.loads(line) for line in added]
    arms = evaluate(ledger, {p.ticker: p for p in prepared}, sessions)
    return added, report(ledger, arms, last_session=sessions[-1] if sessions else None, generated_at=now)
