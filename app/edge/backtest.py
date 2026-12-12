"""EDGE-BT-v1: trade-level EGX backtest of pre-registered strategy arms (research only).

PAPER/SHADOW ONLY. LIVE_MONEY=DISABLED. Pure standard library; no I/O.

Every decision for session S uses bars dated on or before S only. Entries happen
on a later session, exits on or after the entry session. Parameters below are
fixed before the first run (pre-registered in docs/EDGE_FIRST_PLAN.md); they are
not tuned on the results.

Arms
----
V1      EGX-RANK-v1 champion unchanged: STRONG_CANDIDATE / CANDIDATE, the
        production plan and the production simulator (next-session entry zone,
        stop, T1/T2, breakeven, 10-session time exit).
V1_R    V1, only when the market regime is ON at S.
MR      EGX-MR-v1 mean reversion: liquid, close > EMA100, RSI(2) < 10.
        Entry at the next session's close. Exit at the first close above
        SMA(5), after MR_MAX_HOLD sessions, or on a close below the disaster
        stop (entry - 2.5 x ATR14 at S).
MR_R    MR, only when the regime is ON at S.
TOPK    EGX-TOPK-v1: the TOPK_DAILY highest EGX-RANK-v1 scores among liquid
        uptrend names. Entry at the next session's close, exit at the close
        TOPK_HOLD sessions later, or earlier on the disaster stop (close based).
TOPK_R  TOPK, only when the regime is ON at S.

Regime (EGX-REGIME-v1, at S): an equal-weight index of liquid names, built from
close-to-close returns, is above its EMA50 AND at least half of the liquid names
close above their own EMA50.

Portfolio layer (same for every arm): at most SLOTS open positions, one per
ticker, equal slot weight (1/SLOTS of realized equity at entry). Candidates for
one entry session are admitted best-first (V1/TOPK: score; MR: lowest RSI2).
A slot frees only when its exit session is strictly before the new entry session.

Close-based entries/exits avoid the EGX daily-open semantics problem (the open
equals the previous close in most vendor bars). V1 keeps its production fill
model and is therefore labelled OPEN_FILL_MODEL_UNRELIABLE.

Known limits recorded in every report: survivorship is not controlled (only
symbols that still have a stored series), corporate actions follow the stored
series, the equity curve is on a realized basis.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from decimal import Decimal
from statistics import mean

from app.paper.system_candidates import COMMISSION, SLIPPAGE, simulate
from app.strategies import egx_ranking

VERSION = "EDGE-BT-v1"
ARMS = ("V1", "V1_R", "MR", "MR_R", "TOPK", "TOPK_R")
SLOTS = 5
LIQUIDITY_FLOOR = 5_000_000  # EGP, 20-session average traded value (V1 keeps its own 1M gate)
V1_WINDOW = 260
MR_RSI_MAX = 10.0
MR_MAX_HOLD = 7
TOPK_DAILY = 5
TOPK_HOLD = 5
DISASTER_ATR = 2.5
HOLDOUT_SESSIONS = 120
STRESS_COST_MULTIPLE = 2
BOOTSTRAP_SAMPLES = 2000
SEED = 20261211

PASS_RULES = {
    "min_trades": 100,
    "min_expectancy_r": 0.10,
    "min_profit_factor": 1.3,
    "positive_in_every_period": True,
    "positive_with_stressed_costs": True,
    "bootstrap_ci90_low_above_zero": True,
}


@dataclass(frozen=True)
class Bar:
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float


# --- indicators (index i uses bars[0..i] only) ----------------------------------------------------------------

def ema(values, window):
    out, k, current = [None] * len(values), 2.0 / (window + 1), None
    for i, value in enumerate(values):
        if i + 1 < window:
            continue
        current = sum(values[:window]) / window if current is None else value * k + current * (1 - k)
        out[i] = current
    return out


def sma(values, window):
    out, total = [None] * len(values), 0.0
    for i, value in enumerate(values):
        total += value
        if i >= window:
            total -= values[i - window]
        if i + 1 >= window:
            out[i] = total / window
    return out


def atr(bars, window=14):
    out = [None] * len(bars)
    ranges = []
    for i, b in enumerate(bars):
        if i == 0:
            continue
        prev = bars[i - 1].close
        ranges.append(max(b.high - b.low, abs(b.high - prev), abs(b.low - prev)))
        if len(ranges) >= window:
            out[i] = mean(ranges[-window:])
    return out


def rsi(values, window=2):
    """Wilder RSI."""
    out = [None] * len(values)
    gain = loss = None
    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        up, down = max(change, 0.0), max(-change, 0.0)
        if i < window:
            gain = (gain or 0.0) + up
            loss = (loss or 0.0) + down
            continue
        if i == window:
            gain, loss = ((gain or 0.0) + up) / window, ((loss or 0.0) + down) / window
        else:
            gain = (gain * (window - 1) + up) / window
            loss = (loss * (window - 1) + down) / window
        out[i] = 100.0 if loss == 0 else 100.0 - 100.0 / (1 + gain / loss)
    return out


def traded_value(bars, window=20):
    return sma([b.close * b.volume for b in bars], window)


@dataclass
class Prepared:
    ticker: str
    bars: list
    index: dict  # date -> position
    ema50: list
    ema100: list
    sma5: list
    atr14: list
    rsi2: list
    tv20: list


def prepare(ticker, raw_bars):
    """raw_bars: (date, open, high, low, close, volume) ascending, unique dates, positive prices."""
    bars = [Bar(d, float(o), float(h), float(l), float(c), float(v)) for d, o, h, l, c, v in raw_bars
            if min(float(o), float(h), float(l), float(c)) > 0 and float(v) >= 0]
    closes = [b.close for b in bars]
    return Prepared(ticker, bars, {b.date: i for i, b in enumerate(bars)}, ema(closes, 50), ema(closes, 100),
                    sma(closes, 5), atr(bars), rsi(closes, 2), traded_value(bars))


# --- regime ---------------------------------------------------------------------------------------------------

def regime(prepared, sessions):
    """session -> {'on': bool|None, 'index': float, 'breadth': float|None}; uses data <= session only."""
    level, levels, out = 100.0, [], {}
    for n, session in enumerate(sessions):
        rets, above, counted = [], 0, 0
        for p in prepared:
            i = p.index.get(session)
            if i is None or not p.tv20[i] or p.tv20[i] < LIQUIDITY_FLOOR:
                continue
            if i > 0 and n > 0 and p.bars[i - 1].date == sessions[n - 1]:
                rets.append(p.bars[i].close / p.bars[i - 1].close - 1)
            if p.ema50[i] is not None:
                counted += 1
                above += p.bars[i].close > p.ema50[i]
        if rets:
            level *= 1 + mean(rets)
        levels.append(level)
        index_ema = ema(levels, 50)[-1] if len(levels) >= 50 else None
        breadth = above / counted if counted >= 10 else None
        on = None if index_ema is None or breadth is None else (level > index_ema and breadth >= 0.5)
        out[session] = {"on": on, "index": level, "breadth": breadth}
    return out


# --- signals --------------------------------------------------------------------------------------------------

def _decimal_bars(bars):
    return [egx_ranking.Bar(b.date, Decimal(repr(b.open)), Decimal(repr(b.high)), Decimal(repr(b.low)),
                            Decimal(repr(b.close)), Decimal(repr(b.volume))) for b in bars]


def v1_record(p, i):
    # classify() reads float features and converts prices to Decimal itself, so float bars are exact here.
    window = [egx_ranking.Bar(b.date, b.open, b.high, b.low, b.close, b.volume)
              for b in p.bars[max(0, i + 1 - V1_WINDOW): i + 1]]
    return egx_ranking.classify(ticker=p.ticker, company=None, isin=None, source="backtest", licensing="n/a",
                                admitted=True, freshness="CURRENT", session=p.bars[i].date, bars=window)


def signals_for_session(prepared, session):
    """Raw per-arm candidate lists for decisions at the close of ``session`` (no regime gate)."""
    v1, mr, topk = [], [], []
    for p in prepared:
        i = p.index.get(session)
        if i is None or i < 60:
            continue
        bar = p.bars[i]
        liquid = p.tv20[i] is not None and p.tv20[i] >= LIQUIDITY_FLOOR and bar.volume > 0
        if p.tv20[i] is None or p.tv20[i] < float(egx_ranking.MIN_TRADED_VALUE):
            continue  # below V1's own ILLIQUID gate and the TOPK/MR floor: no arm can select it
        record = v1_record(p, i)
        if record["classification"] in ("STRONG_CANDIDATE", "CANDIDATE"):
            v1.append({"ticker": p.ticker, "rank": record["score"], "record": record, "i": i})
        if liquid and record.get("trend") == "UP" and record.get("score") is not None:
            topk.append({"ticker": p.ticker, "rank": record["score"], "i": i})
        if (liquid and p.ema100[i] is not None and p.rsi2[i] is not None and p.atr14[i]
                and bar.close > p.ema100[i] and p.rsi2[i] < MR_RSI_MAX):
            mr.append({"ticker": p.ticker, "rank": -p.rsi2[i], "i": i})
    topk.sort(key=lambda c: (-c["rank"], c["ticker"]))
    return {"V1": v1, "MR": mr, "TOPK": topk[:TOPK_DAILY]}


# --- trade outcomes -------------------------------------------------------------------------------------------

def _net(entry, exit_, slippage, commission):
    buy = entry * (1 + slippage) * (1 + commission)
    sell = exit_ * (1 - slippage) * (1 - commission)
    return sell / buy - 1


def close_trade(p, i, *, kind, slippage, commission):
    """Close-based trade decided at bar i: entry at close i+1. None if not enough later bars."""
    if i + 1 >= len(p.bars) or not p.atr14[i]:
        return None
    e = i + 1
    entry = p.bars[e].close
    stop = entry - DISASTER_ATR * p.atr14[i]
    risk = entry - stop
    hold = MR_MAX_HOLD if kind == "MR" else TOPK_HOLD
    exit_index, reason = None, None
    for j in range(e + 1, len(p.bars)):
        close = p.bars[j].close
        if close <= stop:
            exit_index, reason = j, "STOP_CLOSE"
        elif kind == "MR" and p.sma5[j] is not None and close > p.sma5[j]:
            exit_index, reason = j, "TARGET_SMA5"
        elif j - e >= hold:
            exit_index, reason = j, "TIME"
        if exit_index is not None:
            break
    if exit_index is None:
        return None
    exit_price = p.bars[exit_index].close
    net = _net(entry, exit_price, slippage, commission)
    lows = [b.low for b in p.bars[e + 1: exit_index + 1]] or [entry]
    highs = [b.high for b in p.bars[e + 1: exit_index + 1]] or [entry]
    return {"entry_date": p.bars[e].date, "exit_date": p.bars[exit_index].date, "entry": entry,
            "exit": exit_price, "reason": reason, "net_return": net, "net_r": net * entry / risk,
            "mae_r": (min(lows) - entry) / risk, "mfe_r": (max(highs) - entry) / risk,
            "sessions_held": exit_index - e}


def v1_plan_valid(record):
    """The production plan must keep the stop strictly below the entry zone, or risk can be zero."""
    return Decimal(str(record["stop"])) < Decimal(str(record["entry_zone"][0]))


def v1_trade(p, candidate, *, slippage, commission):
    i = candidate["i"]
    if not v1_plan_valid(candidate["record"]):
        return None
    later = _decimal_bars(p.bars[i + 1: i + 1 + 12])
    result = simulate(candidate["record"], later, slippage=Decimal(repr(slippage)),
                      commission=Decimal(repr(commission)))
    if not result["status"].startswith("CLOSED"):
        return None
    events = result["events"]
    net = float(result["net_return_pct"]) / 100
    entry = float(result["entry"])
    risk = entry - float(candidate["record"]["stop"])
    return {"entry_date": events[0]["date"], "exit_date": events[-1]["date"], "entry": entry,
            "exit": float(events[-1]["price"]), "reason": result["status"], "net_return": net,
            "net_r": net * entry / risk if risk > 0 else None, "mae_r": float(result["mae_r"]),
            "mfe_r": float(result["mfe_r"]), "sessions_held": result["sessions_held"]}


# --- portfolio ------------------------------------------------------------------------------------------------

def run_arm(arm, prepared_by_ticker, decisions, regimes, *, cost_multiple=1):
    """decisions: [(session, candidates)] ascending. Returns admitted closed trades in entry order."""
    slippage, commission = float(SLIPPAGE) * cost_multiple, float(COMMISSION) * cost_multiple
    base, gated = arm.split("_")[0], arm.endswith("_R")
    proposals, invalid = [], 0
    for session, candidates in decisions:
        if gated and regimes.get(session, {}).get("on") is not True:
            continue
        for c in candidates[base]:
            p = prepared_by_ticker[c["ticker"]]
            if base == "V1" and not v1_plan_valid(c["record"]):
                invalid += 1
                continue
            trade = (v1_trade(p, c, slippage=slippage, commission=commission) if base == "V1"
                     else close_trade(p, c["i"], kind=base, slippage=slippage, commission=commission))
            if trade and trade["net_r"] is not None:
                proposals.append({**trade, "ticker": c["ticker"], "signal_date": session, "rank": c["rank"]})
    return admit(proposals), invalid


def admit(proposals):
    """Best-first per entry session; SLOTS positions, one per ticker; a slot frees after its exit session."""
    admitted, open_ = [], []
    for t in sorted(proposals, key=lambda t: (t["entry_date"], -t["rank"], t["ticker"])):
        open_ = [o for o in open_ if o["exit_date"] >= t["entry_date"]]
        if len(open_) >= SLOTS or any(o["ticker"] == t["ticker"] for o in open_):
            continue
        open_.append(t)
        admitted.append(t)
    return admitted


def equity_curve(trades):
    """Realized basis: each trade risks 1/SLOTS of the equity realized at its entry date."""
    events = sorted([(t["entry_date"], 0, n) for n, t in enumerate(trades)] +
                    [(t["exit_date"], 1, n) for n, t in enumerate(trades)])
    equity, peak, max_dd, stake, curve = 1.0, 1.0, 0.0, {}, []
    for date, kind, n in events:
        if kind == 0:
            stake[n] = equity / SLOTS
            continue
        equity += stake.pop(n) * trades[n]["net_return"]
        peak = max(peak, equity)
        max_dd = min(max_dd, equity / peak - 1)
        curve.append((date, equity))
    return {"total_return": equity - 1, "max_drawdown": max_dd, "points": len(curve)}


def bootstrap_ci(values, samples=BOOTSTRAP_SAMPLES, seed=SEED):
    if len(values) < 2:
        return None
    rng, n = random.Random(seed), len(values)
    means = sorted(mean(rng.choice(values) for _ in range(n)) for _ in range(samples))
    return [round(means[int(0.05 * samples)], 4), round(means[int(0.95 * samples) - 1], 4)]


def metrics(trades, *, with_ci=False):
    if not trades:
        return {"trades": 0}
    rs = [t["net_r"] for t in trades]
    rets = [t["net_return"] for t in trades]
    wins, losses = [r for r in rets if r > 0], [r for r in rets if r <= 0]
    gross_loss = -sum(losses)
    out = {"trades": len(trades), "win_rate": round(len(wins) / len(trades), 4),
           "expectancy_r": round(mean(rs), 4), "avg_net_return_pct": round(mean(rets) * 100, 3),
           "avg_win_pct": round(mean(wins) * 100, 3) if wins else None,
           "avg_loss_pct": round(mean(losses) * 100, 3) if losses else None,
           "profit_factor": round(sum(wins) / gross_loss, 3) if gross_loss else None,
           "avg_sessions_held": round(mean(t["sessions_held"] for t in trades), 2),
           "avg_mae_r": round(mean(t["mae_r"] for t in trades), 3),
           "avg_mfe_r": round(mean(t["mfe_r"] for t in trades), 3),
           **{k: round(v, 4) if isinstance(v, float) else v for k, v in equity_curve(trades).items()}}
    if with_ci:
        out["expectancy_r_ci90"] = bootstrap_ci(rs)
    return out


def periods(sessions):
    """DEVELOPMENT / VALIDATION / HOLDOUT boundaries by session (holdout = last HOLDOUT_SESSIONS)."""
    if len(sessions) <= HOLDOUT_SESSIONS + 2:
        return {"DEVELOPMENT": (sessions[0], sessions[-1])} if sessions else {}
    head = sessions[:-HOLDOUT_SESSIONS]
    mid = len(head) // 2
    return {"DEVELOPMENT": (head[0], head[mid - 1]), "VALIDATION": (head[mid], head[-1]),
            "HOLDOUT": (sessions[-HOLDOUT_SESSIONS], sessions[-1])}


def verdict(full, by_period, stressed):
    checks = {
        "min_trades": full.get("trades", 0) >= PASS_RULES["min_trades"],
        "min_expectancy_r": full.get("expectancy_r", -1) >= PASS_RULES["min_expectancy_r"],
        "min_profit_factor": (full.get("profit_factor") or 0) >= PASS_RULES["min_profit_factor"],
        "positive_in_every_period": bool(by_period) and all(
            m.get("trades", 0) > 0 and m["expectancy_r"] > 0 for m in by_period.values()),
        "positive_with_stressed_costs": stressed.get("expectancy_r", -1) > 0,
        "bootstrap_ci90_low_above_zero": bool(full.get("expectancy_r_ci90")) and full["expectancy_r_ci90"][0] > 0,
    }
    return {"result": "CANDIDATE_FOR_FORWARD_SHADOW" if all(checks.values()) else "REJECTED",
            "checks": checks}


def run(series_list, *, progress=None):
    """series_list: objects with .ticker and .bars ((date, o, h, l, c, v) tuples). Returns the report dict."""
    prepared = [prepare(s.ticker, s.bars) for s in series_list]
    prepared = [p for p in prepared if len(p.bars) >= 61]
    by_ticker = {p.ticker: p for p in prepared}
    counts = {}
    for p in prepared:
        for b in p.bars:
            counts[b.date] = counts.get(b.date, 0) + 1
    floor = max(10, int(0.30 * len(prepared)))
    sessions = sorted(d for d, n in counts.items() if n >= floor)
    regimes = regime(prepared, sessions)
    decisions = []
    for n, session in enumerate(sessions):
        decisions.append((session, signals_for_session(prepared, session)))
        if progress and n % 50 == 0:
            progress(f"signals {n}/{len(sessions)} {session}")
    bounds = periods(sessions)
    arms = {}
    for arm in ARMS:
        trades, invalid_plans = run_arm(arm, by_ticker, decisions, regimes)
        stressed, _ = run_arm(arm, by_ticker, decisions, regimes, cost_multiple=STRESS_COST_MULTIPLE)
        full = metrics(trades, with_ci=True)
        by_period = {name: metrics([t for t in trades if lo <= t["entry_date"] <= hi])
                     for name, (lo, hi) in bounds.items()}
        by_year = {}
        for t in trades:
            by_year.setdefault(t["entry_date"][:4], []).append(t)
        arms[arm] = {"full": full, "periods": by_period, "years": {y: metrics(v) for y, v in sorted(by_year.items())},
                     "stressed_costs": metrics(stressed), "verdict": verdict(full, by_period, metrics(stressed)),
                     "invalid_plans_skipped": invalid_plans,
                     "exit_reasons": _count(t["reason"] for t in trades),
                     "last_trades": [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in t.items()}
                                     for t in trades[-15:]]}
        if progress:
            progress(f"arm {arm}: {full.get('trades', 0)} trades, expectancy_r={full.get('expectancy_r')}")
    on_days = [s for s in sessions if regimes[s]["on"] is True]
    first_index = next((regimes[s]["index"] for s in sessions), None)
    return {
        "version": VERSION, "market": "EGX", "live_money": "DISABLED",
        "data": {"symbols": len(prepared), "sessions": len(sessions),
                 "first_session": sessions[0] if sessions else None,
                 "last_session": sessions[-1] if sessions else None, "periods": bounds},
        "assumptions": {"slippage_per_side": float(SLIPPAGE), "commission_per_side": float(COMMISSION),
                        "stress_cost_multiple": STRESS_COST_MULTIPLE, "slots": SLOTS,
                        "liquidity_floor_egp": LIQUIDITY_FLOOR, "pass_rules": PASS_RULES},
        "limits": ["SURVIVORSHIP_NOT_CONTROLLED", "CORPORATE_ACTIONS_AS_STORED", "EQUITY_REALIZED_BASIS",
                   "V1_OPEN_FILL_MODEL_UNRELIABLE"],
        "regime": {"on_sessions": len(on_days), "known_sessions": sum(1 for s in sessions
                                                                        if regimes[s]["on"] is not None)},
        "benchmark_equal_weight_return": (round(regimes[sessions[-1]]["index"] / first_index - 1, 4)
                                          if sessions else None),
        "arms": arms,
    }


def _count(items):
    out = {}
    for item in items:
        out[item] = out.get(item, 0) + 1
    return out


def summary_markdown(report):
    lines = [f"# {report['version']} — EGX backtest summary", "",
             f"Data: {report['data']['symbols']} symbols, {report['data']['sessions']} sessions, "
             f"{report['data']['first_session']} → {report['data']['last_session']}. "
             f"Equal-weight benchmark: {report['benchmark_equal_weight_return']}.",
             f"Limits: {', '.join(report['limits'])}. LIVE_MONEY=DISABLED.", "",
             "| Arm | Trades | Win% | Exp R | CI90 R | PF | Avg net % | Total ret | Max DD | Stressed R | Verdict |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for arm, a in report["arms"].items():
        f, s = a["full"], a["stressed_costs"]
        if not f.get("trades"):
            lines.append(f"| {arm} | 0 | | | | | | | | | {a['verdict']['result']} |")
            continue
        lines.append(f"| {arm} | {f['trades']} | {f['win_rate'] * 100:.1f} | {f['expectancy_r']} | "
                     f"{f.get('expectancy_r_ci90')} | {f['profit_factor']} | {f['avg_net_return_pct']} | "
                     f"{f['total_return']} | {f['max_drawdown']} | {s.get('expectancy_r')} | "
                     f"{a['verdict']['result']} |")
    lines += ["", "Per-period expectancy R (DEVELOPMENT / VALIDATION / HOLDOUT):", ""]
    for arm, a in report["arms"].items():
        parts = [f"{k}: {v.get('expectancy_r')} (n={v.get('trades', 0)})" for k, v in a["periods"].items()]
        lines.append(f"- {arm}: " + "; ".join(parts))
    return "\n".join(lines) + "\n"
