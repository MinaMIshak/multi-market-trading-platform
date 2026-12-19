"""Run EDGE-BT-v1 over the stored EGX series (read-only) and write the report.

    python -m app.edge.backtest_run --egx-db /abs/platform.db --egx-data /abs/data --out /abs/dir

Reads validated TradingView EGX artifacts through the existing learning loader
(no network, no writes to the database). Writes ``edge_backtest.json`` and
``edge_backtest.md`` into ``--out``. Nothing is promoted; LIVE_MONEY=DISABLED.

The report also carries report-only robustness diagnostics (per-ticker
concentration, top-10-trade dependence, excess return versus the equal-weight
benchmark per period). They are computed from the trades EDGE-BT-v1 itself
admitted, are not part of the pass gate and must not be used to tune parameters.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.edge import backtest as bt
from app.edge.backtest import summary_markdown

TOP_TRADES = 10
TOP_TICKERS = 5


def run_with_trades(series, progress=None):
    """bt.run unchanged, keeping the admitted base-cost trades and the regime index it computed."""
    captured = {"trades": {}, "regimes": None}
    run_arm, regime = bt.run_arm, bt.regime

    def _run_arm(arm, *args, cost_multiple=1, **kwargs):
        out = run_arm(arm, *args, cost_multiple=cost_multiple, **kwargs)
        if cost_multiple == 1:
            captured["trades"][arm] = out[0]
        return out

    def _regime(*args, **kwargs):
        captured["regimes"] = regime(*args, **kwargs)
        return captured["regimes"]

    bt.run_arm, bt.regime = _run_arm, _regime
    try:
        report = bt.run(series, progress=progress)
    finally:
        bt.run_arm, bt.regime = run_arm, regime
    for arm, trades in captured["trades"].items():  # fail closed if the capture is not the reported trade set
        if bt.metrics(trades, with_ci=True) != report["arms"][arm]["full"]:
            raise RuntimeError(f"diagnostics capture does not match the reported {arm} trades")
    return report, captured


def _share(part, total):
    return round(part / total, 4) if total > 0 else None


def diagnostics(report, trades_by_arm, regimes):
    """Report-only robustness diagnostics per arm. Never an input to the verdict."""
    sessions = sorted(regimes)
    out = {}
    for arm, trades in trades_by_arm.items():
        total_r = sum(t["net_r"] for t in trades)
        by_ticker = {}
        for t in trades:
            row = by_ticker.setdefault(t["ticker"], {"ticker": t["ticker"], "trades": 0, "net_r": 0.0})
            row["trades"] += 1
            row["net_r"] += t["net_r"]
        ranked = sorted(by_ticker.values(), key=lambda r: (-r["net_r"], r["ticker"]))
        top = sorted(trades, key=lambda t: -t["net_r"])[:TOP_TRADES]
        rest = sorted(trades, key=lambda t: -t["net_r"])[TOP_TRADES:]
        rest_metrics = bt.metrics(rest)
        periods = {}
        for name, (lo, hi) in report["data"]["periods"].items():
            before = [s for s in sessions if s < lo]
            start = regimes[before[-1]]["index"] if before else regimes[lo]["index"]
            benchmark = regimes[hi]["index"] / start - 1
            strategy = report["arms"][arm]["periods"][name].get("total_return")
            periods[name] = {"strategy_total_return": strategy, "benchmark_return": round(benchmark, 4),
                             "excess_return": None if strategy is None else round(strategy - benchmark, 4)}
        out[arm] = {
            "tickers": {"distinct": len(by_ticker),
                        "max_trade_share": _share(max((r["trades"] for r in ranked), default=0), len(trades)),
                        "hhi_trades": round(sum((r["trades"] / len(trades)) ** 2 for r in ranked), 4)
                        if trades else None,
                        "top1_share_of_net_r": _share(sum(r["net_r"] for r in ranked[:1]), total_r),
                        "top5_share_of_net_r": _share(sum(r["net_r"] for r in ranked[:TOP_TICKERS]), total_r),
                        "top": [{**r, "net_r": round(r["net_r"], 4)} for r in ranked[:TOP_TICKERS]]},
            "top_trades": {"n": len(top), "net_r_total": round(total_r, 4),
                           "top_net_r": round(sum(t["net_r"] for t in top), 4),
                           "top_share_of_net_r": _share(sum(t["net_r"] for t in top), total_r),
                           "expectancy_r_without_top": rest_metrics.get("expectancy_r"),
                           "profit_factor_without_top": rest_metrics.get("profit_factor"),
                           "trades_without_top": rest_metrics["trades"]},
            "excess_vs_equal_weight": periods,
        }
    return {"note": "report-only; not part of the pass gate; never tune parameters on these figures. "
                    "Strategy returns are realized-basis with 1/SLOTS stakes; the benchmark is fully invested.",
            "arms": out}


def diagnostics_markdown(diag):
    lines = ["", "## Robustness diagnostics (report-only)", "", diag["note"], "",
             "| Arm | Tickers | Max trade share | Top-1 R share | Top-5 R share | Top-10 trades R share | "
             "Exp R w/o top 10 | PF w/o top 10 |",
             "|---|---|---|---|---|---|---|---|"]
    for arm, d in diag["arms"].items():
        k, t = d["tickers"], d["top_trades"]
        lines.append(f"| {arm} | {k['distinct']} | {k['max_trade_share']} | {k['top1_share_of_net_r']} | "
                     f"{k['top5_share_of_net_r']} | {t['top_share_of_net_r']} | {t['expectancy_r_without_top']} | "
                     f"{t['profit_factor_without_top']} |")
    lines += ["", "Excess total return versus the equal-weight benchmark per period:", ""]
    for arm, d in diag["arms"].items():
        parts = [f"{k}: {v['excess_return']} (strategy {v['strategy_total_return']}, benchmark {v['benchmark_return']})"
                 for k, v in d["excess_vs_equal_weight"].items()]
        lines.append(f"- {arm}: " + "; ".join(parts))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--egx-db", required=True)
    parser.add_argument("--egx-data", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--build-revision", default=os.getenv("EGX_BUILD_REVISION"))
    args = parser.parse_args(argv)
    from app.learning import sources  # imported lazily: needs the full dependency set

    started = datetime.now(timezone.utc)
    series = sources.load_egx(args.egx_db, args.egx_data, None)
    print(f"loaded {len(series)} EGX series", file=sys.stderr, flush=True)
    report, captured = run_with_trades(series, progress=lambda message: print(message, file=sys.stderr, flush=True))
    report["diagnostics"] = diagnostics(report, captured["trades"], captured["regimes"])
    report["generated_at"] = started.isoformat()
    report["build_revision"] = args.build_revision
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    text_md = summary_markdown(report) + diagnostics_markdown(report["diagnostics"])
    for name, text in (("edge_backtest.json", json.dumps(report, indent=1, sort_keys=True)),
                       ("edge_backtest.md", text_md)):
        tmp = out / (name + ".tmp")
        tmp.write_text(text)
        os.replace(tmp, out / name)
    print(text_md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
