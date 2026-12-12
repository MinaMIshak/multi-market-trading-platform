"""EDGE-BT-v1 regression tests. Fixtures are synthetic arithmetic series, not market evidence."""
import random
import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from app.edge import backtest as bt


def _dates(n, start=date(2024, 1, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() not in (4, 5):  # EGX trades Sunday-Thursday
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _walk(ticker, n, seed, drift=0.0005, vol=0.02, price=20.0, volume=1_000_000):
    rng, rows = random.Random(seed), []
    for day in _dates(n):
        prev = price
        price = max(0.5, price * (1 + drift + rng.gauss(0, vol)))
        high, low = max(prev, price) * 1.01, min(prev, price) * 0.99
        rows.append((day, prev, high, low, price, volume * (0.5 + rng.random())))
    return SimpleNamespace(ticker=ticker, bars=rows)


def _universe(n_symbols=24, n_sessions=330):
    return [_walk(f"S{k:02d}", n_sessions, seed=k, drift=0.0003 * (k % 5 - 2)) for k in range(n_symbols)]


class IndicatorTests(unittest.TestCase):
    def test_sma_and_ema_need_full_window(self):
        values = [1.0, 2.0, 3.0, 4.0]
        self.assertEqual(bt.sma(values, 3), [None, None, 2.0, 3.0])
        self.assertEqual(bt.ema(values, 3)[:2], [None, None])
        self.assertAlmostEqual(bt.ema(values, 3)[3], 3.0)

    def test_rsi_bounds(self):
        up = bt.rsi([float(i) for i in range(1, 10)], 2)
        self.assertEqual(up[-1], 100.0)
        mixed = bt.rsi([10, 9, 8, 9, 7, 6, 5.0], 2)
        self.assertTrue(0 <= mixed[-1] < 10)


class NoLookaheadTests(unittest.TestCase):
    def test_signals_do_not_change_when_future_bars_change(self):
        universe = _universe(12, 220)
        session = universe[0].bars[150][0]
        full = [bt.prepare(s.ticker, s.bars) for s in universe]
        altered = []
        for s in universe:
            rows = [r if r[0] <= session else (r[0], r[1] * 3, r[2] * 3, r[3] * 3, r[4] * 3, r[5] * 9)
                    for r in s.bars]
            altered.append(bt.prepare(s.ticker, rows))
        strip = lambda sig: {k: [(c["ticker"], c["rank"]) for c in v] for k, v in sig.items()}
        self.assertEqual(strip(bt.signals_for_session(full, session)),
                         strip(bt.signals_for_session(altered, session)))

    def test_regime_does_not_change_when_future_bars_change(self):
        universe = _universe(12, 220)
        sessions = [r[0] for r in universe[0].bars]
        cut = sessions[180]
        full = bt.regime([bt.prepare(s.ticker, s.bars) for s in universe], sessions)
        truncated = bt.regime([bt.prepare(s.ticker, [r for r in s.bars if r[0] <= cut]) for s in universe],
                              [d for d in sessions if d <= cut])
        for d in sessions:
            if d <= cut:
                self.assertEqual(full[d], truncated[d])

    def test_regime_unknown_before_fifty_sessions(self):
        universe = _universe(12, 80)
        sessions = [r[0] for r in universe[0].bars]
        result = bt.regime([bt.prepare(s.ticker, s.bars) for s in universe], sessions)
        self.assertIsNone(result[sessions[10]]["on"])


class TradeTests(unittest.TestCase):
    def _series(self, closes):
        days = _dates(len(closes))
        rows = [(d, c, c * 1.01, c * 0.99, c, 1e6) for d, c in zip(days, closes)]
        return bt.prepare("T", rows)

    def test_mean_reversion_exits_at_first_close_above_sma5(self):
        closes = [10.0] * 20 + [9.0, 8.5, 8.6, 9.5, 11.0, 11.0]
        p = self._series(closes)
        trade = bt.close_trade(p, 20, kind="MR", slippage=0.0, commission=0.0)
        self.assertEqual(trade["entry"], 8.5)
        self.assertEqual(trade["reason"], "TARGET_SMA5")
        self.assertEqual(trade["exit_date"], p.bars[23].date)
        self.assertAlmostEqual(trade["net_return"], 9.5 / 8.5 - 1)

    def test_costs_reduce_net_return(self):
        p = self._series([10.0] * 30)
        free = bt.close_trade(p, 20, kind="TOPK", slippage=0.0, commission=0.0)
        paid = bt.close_trade(p, 20, kind="TOPK", slippage=0.001, commission=0.0015)
        self.assertEqual(free["reason"], "TIME")
        self.assertEqual(free["sessions_held"], bt.TOPK_HOLD)
        self.assertAlmostEqual(free["net_return"], 0.0)
        self.assertAlmostEqual(paid["net_return"], (0.999 * 0.9985) / (1.001 * 1.0015) - 1)

    def test_disaster_stop_on_close(self):
        p = self._series([10.0] * 21 + [10.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0])
        trade = bt.close_trade(p, 20, kind="TOPK", slippage=0.0, commission=0.0)
        self.assertEqual(trade["reason"], "STOP_CLOSE")
        self.assertLess(trade["net_r"], -1)

    def test_no_trade_without_enough_future_bars(self):
        p = self._series([10.0] * 24)
        self.assertIsNone(bt.close_trade(p, 22, kind="TOPK", slippage=0.0, commission=0.0))


class PortfolioTests(unittest.TestCase):
    def test_slots_and_one_position_per_ticker(self):
        trades = [{"ticker": f"X{k % 7}", "entry_date": "2025-01-0%d" % (1 + k % 3), "exit_date": "2025-01-20",
                   "rank": k, "net_return": 0.01, "net_r": 0.1, "reason": "TIME", "mae_r": 0, "mfe_r": 0,
                   "sessions_held": 5} for k in range(20)]
        admitted = bt.admit(trades)
        self.assertEqual(len(admitted), bt.SLOTS)
        self.assertEqual(len({t["ticker"] for t in admitted}), bt.SLOTS)
        later = {**trades[0], "ticker": "NEW", "entry_date": "2025-01-21", "rank": -1}
        self.assertIn(later, bt.admit(trades + [later]))  # slots free after their exit session

    def test_equity_curve_realized_drawdown(self):
        trades = [{"entry_date": "2025-01-01", "exit_date": "2025-01-02", "net_return": -0.5},
                  {"entry_date": "2025-01-03", "exit_date": "2025-01-04", "net_return": 0.5}]
        curve = bt.equity_curve(trades)
        self.assertAlmostEqual(curve["max_drawdown"], -0.1)
        self.assertAlmostEqual(curve["total_return"], 0.99 - 1)


class EndToEndTests(unittest.TestCase):
    def test_run_reports_every_arm_with_verdict(self):
        report = bt.run(_universe())
        self.assertEqual(report["live_money"], "DISABLED")
        self.assertEqual(set(report["arms"]), set(bt.ARMS))
        self.assertIn("HOLDOUT", report["data"]["periods"])
        for arm in report["arms"].values():
            self.assertIn(arm["verdict"]["result"], ("REJECTED", "CANDIDATE_FOR_FORWARD_SHADOW"))
            self.assertEqual(set(arm["verdict"]["checks"]), set(bt.PASS_RULES))
        self.assertGreater(report["arms"]["TOPK"]["full"]["trades"], 0)
        self.assertIn("| TOPK |", bt.summary_markdown(report))

    def test_run_is_deterministic(self):
        universe = _universe(10, 200)
        self.assertEqual(bt.run(universe), bt.run(universe))


class V1PlanTests(unittest.TestCase):
    def test_plan_with_stop_inside_entry_zone_is_invalid(self):
        self.assertTrue(bt.v1_plan_valid({"stop": "9.5", "entry_zone": ["10", "10.1"]}))
        self.assertFalse(bt.v1_plan_valid({"stop": "10", "entry_zone": ["10", "10.1"]}))
        self.assertIsNone(bt.v1_trade(None, {"i": 0, "record": {"stop": "10.2", "entry_zone": ["10", "10.1"]}},
                                      slippage=0.0, commission=0.0))


class RunCliTests(unittest.TestCase):
    def test_cli_writes_json_and_markdown_reports(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        from app.edge import backtest_run
        from app.learning import sources

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(sources, "load_egx", return_value=_universe(10, 200)) as loader, \
                mock.patch("sys.stdout"):
            self.assertEqual(backtest_run.main(["--egx-db", "/x/platform.db", "--egx-data", "/x/data",
                                                "--out", tmp, "--build-revision", "abc"]), 0)
            loader.assert_called_once_with("/x/platform.db", "/x/data", None)
            report = json.loads((Path(tmp) / "edge_backtest.json").read_text())
            self.assertEqual(report["build_revision"], "abc")
            self.assertTrue((Path(tmp) / "edge_backtest.md").read_text().startswith("# EDGE-BT-v1"))


if __name__ == "__main__":
    unittest.main()
