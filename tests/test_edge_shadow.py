"""EDGE-SHADOW-v1 regression tests. Fixtures are synthetic arithmetic series, not market evidence."""
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from app.edge import shadow
from tests.test_edge_backtest import _universe


def _cut(universe, last):
    return [SimpleNamespace(ticker=s.ticker, bars=[r for r in s.bars if r[0] <= last]) for s in universe]


class ShadowTests(unittest.TestCase):
    def setUp(self):
        self.universe = _universe(16, 260)
        self.sessions = [r[0] for r in self.universe[0].bars]
        self.start = self.sessions[200]
        patcher = mock.patch.object(shadow, "FORWARD_START", self.start)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _day(self, n, lines, when):
        return shadow.run_daily(_cut(self.universe, self.sessions[n]), lines, revision="t", now=when)

    def test_appends_each_forward_session_once_and_chain_verifies(self):
        added, _ = self._day(202, [], "2000-01-01T00:00:00Z")
        self.assertEqual([json.loads(l)["session"] for l in added], self.sessions[200:203])
        again, _ = self._day(202, added, "2000-01-01T00:00:00Z")
        self.assertEqual(again, [])
        more, _ = self._day(204, added, "2000-01-01T00:00:00Z")
        self.assertEqual(len(shadow.read_ledger(added + more)), 5)

    def test_tampered_ledger_is_rejected(self):
        added, _ = self._day(202, [], "2000-01-01T00:00:00Z")
        record = json.loads(added[1])
        record["arms"]["TOPK"] = []
        with self.assertRaises(ValueError):
            shadow.read_ledger([added[0], json.dumps(record, sort_keys=True), added[2]])

    def test_performance_uses_ledger_picks_not_recomputation(self):
        added, _ = self._day(200, [], "2000-01-01T00:00:00Z")
        record = json.loads(added[0])
        self.assertTrue(record["arms"]["TOPK"])
        _, rep = self._day(215, added, "2000-01-01T00:00:00Z")
        traded = {t["ticker"] for t in rep["arms"]["TOPK"]["closed_trades"] + rep["arms"]["TOPK"]["open"]
                  if t["signal_date"] == self.start}
        self.assertTrue(traded <= {p["ticker"] for p in record["arms"]["TOPK"]})
        self.assertGreater(len(traded), 0)

    def test_decisions_recorded_after_entry_close_are_late(self):
        added, _ = self._day(203, [], "2999-01-01T00:00:00Z")  # recorded after every entry session
        _, rep = self._day(215, added, "2999-01-01T00:00:00Z")
        arm = rep["arms"]["TOPK"]
        self.assertGreater(arm["late_excluded"], 0)
        self.assertEqual(arm["closed"]["trades"], 0)

    def test_latest_decision_becomes_next_close_entries(self):
        added, rep = self._day(200, [], "2000-01-01T00:00:00Z")
        picks = [p["ticker"] for p in json.loads(added[0])["arms"]["TOPK"]]
        self.assertEqual([c["ticker"] for c in rep["arms"]["TOPK"]["enter_at_next_close"]], picks)
        self.assertIn("Paper entries at the next session's close", shadow.markdown(rep))

    def test_regime_gate_empties_topk_r_when_off(self):
        added, _ = self._day(210, [], "2000-01-01T00:00:00Z")
        for line in added:
            rec = json.loads(line)
            if rec["regime_on"] is not True:
                self.assertEqual(rec["arms"]["TOPK_R"], [])
            else:
                self.assertEqual(rec["arms"]["TOPK_R"], rec["arms"]["TOPK"])

    def test_changed_decision_rules_stop_the_ledger(self):
        added, _ = shadow.run_daily(_cut(self.universe, self.sessions[201]), [], now="2000-01-01T00:00:00Z",
                                    rules="a" * 64)
        self.assertEqual(json.loads(added[0])["rules_sha"], "a" * 64)
        with self.assertRaises(shadow.RulesChanged):
            shadow.run_daily(_cut(self.universe, self.sessions[203]), added, now="2000-01-01T00:00:00Z",
                             rules="b" * 64)
        same, _ = shadow.run_daily(_cut(self.universe, self.sessions[203]), added, now="2000-01-01T00:00:00Z",
                                   rules="a" * 64)
        self.assertEqual(len(same), 2)

    def test_rules_sha_covers_the_rule_files(self):
        self.assertEqual(len(shadow.rules_sha()), 64)
        self.assertIn("app/strategies/egx_ranking.py", shadow.RULE_FILES)


if __name__ == "__main__":
    unittest.main()
