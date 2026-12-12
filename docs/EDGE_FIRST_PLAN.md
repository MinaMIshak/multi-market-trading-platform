# Edge-first plan (operator direction, 2026-12-11)

PAPER/SHADOW ONLY. LIVE_MONEY=DISABLED. No paid data, credits or subscriptions.

## Why

From 2026-09-24 to 2026-12-11, about 5% of commits touched strategy logic. The
only trade-level evidence (`docs/EGX_STRATEGY_AUDIT_2026-10-14.md`) shows
EGX-RANK-v1 at 5.4% win rate, −0.94R net expectancy and profit factor 0.057
over 74 closed (28 independent) trades in one regime. No strategy rule changed
after that audit. The platform has the data, the simulator and the safety
foundations; what it lacks is a strategy with a measured edge.

## Goal

A Paper Trading MVP for EGX that runs daily and is backed by a strategy that
passes the pre-registered gate below on history and then on forward shadow.

## Phases

| Phase | Work | Exit gate | Target date |
|---|---|---|---|
| 0 | Freeze evidence/attestation/delivery, US and intraday work (see AGENTS.md "Edge-first rule") | Rule committed | 2026-12-11 (done) |
| 1 | EDGE-BT-v1 trade-level backtest over all stored EGX history (`app/edge/backtest.py`, `tools/edge_backtest.sh`) | Report produced on the host; each arm PASS/REJECTED | Done 2026-12-12: TOPK_R and TOPK pass |
| 1b | (not needed) If no arm passes: one more pre-registered round (EDGE-BT-v2) with at most 3 new hypotheses, written down before the run | Report | by 2026-12-19 |
| 2 | Daily forward shadow of the passing arm only (existing cron/runtime), one daily report on TODAY | Uninterrupted daily records | first ledger record 2026-12-13 |
| 3 | Go / No-Go on history + forward combined | Gate below on forward trades too | 8 weeks: ~2027-02-18; 12 weeks: ~2027-03-18 |

## Phase 1 result (host run 2026-12-12, revision 247ab93)

230 symbols, 661 sessions (2024-03-14 → 2026-12-09); equal-weight benchmark +149%.

| Arm | Trades | Exp R | CI90 R | PF | Max DD | Holdout R (n) | Verdict |
|---|---|---|---|---|---|---|---|
| V1 | 488 | 0.097 | [0.000, 0.194] | 1.11 | −36% | −0.024 (103) | REJECTED |
| V1_R | 421 | 0.160 | [0.059, 0.265] | 1.25 | −22% | 0.149 (71) | REJECTED |
| MR | 631 | −0.007 | [−0.034, 0.021] | 0.97 | −30% | −0.037 (123) | REJECTED |
| MR_R | 546 | −0.016 | [−0.048, 0.014] | 0.92 | −29% | −0.024 (90) | REJECTED |
| TOPK | 510 | 0.126 | [0.059, 0.196] | 1.47 | −37% | 0.065 (99) | PASS |
| TOPK_R | 450 | 0.195 | [0.120, 0.277] | 1.83 | −19% | 0.097 (67) | PASS |

Reading: the EGX-RANK-v1 score carries information; the V1 stop/target plan
wastes it. The regime gate helps every arm. Mean reversion has no edge here.
The holdout is weaker than the full period, survivorship is not controlled and
the period was a strong nominal bull market, so forward results are expected
below the historical figures. Phase 2 runs TOPK_R, with TOPK as control.

## Phase 2: EDGE-SHADOW-v1

`app/edge/shadow.py`, `tools/edge_shadow.sh`, daily Sun–Thu after the 08:30
chain. Decisions for session S go into an append-only, hash-chained ledger
(`$EGX_STATE/edge-shadow/ledger.jsonl`) before the paper entry at the close of
S+1; decisions recorded after that close are LATE and excluded. Forward start:
2026-12-10. Phase 3 applies the pass gate to forward trades (at least 40
closed forward trades before any decision, in addition to the backtest).

## Operations (EDGE-SHADOW-v1)

| Concern | Mechanism |
|---|---|
| Code cannot change mid-test | `tools/edge_release.sh [REV]`: clean `git archive` of a commit, edge tests run inside it, made read-only, then `edge-releases/current` switches atomically. Cron runs only `current`. Rollback: run it with the older revision. |
| Ledger loss | `tools/edge_ledger_backup.sh` after every successful run pushes the ledger and reports to the orphan branch `edge-shadow-ledger`; a rebuilt host continues that history. |
| Silent failure | `status.json` after every run; `tools/edge_health.sh` at 14:00 Sun–Thu (FAIL: no successful run today, failed run, broken ledger chain; WARN: stale session, backup failure). |
| Visibility | Optional Telegram (free bot): daily entries/open positions after each run, alerts from the health check. Config `~/.config/egx-edge/telegram.env`, mode 600, never in the repo. |
| Regressions | GitHub Actions `ci.yml`: edge tests and shell syntax on every push; full suite as a second job. |

Crontab (egx-agent, Cairo time):

```
30 10 * * 0-4 sh /home/egx-agent/edge-releases/current/tools/edge_shadow.sh >/dev/null 2>&1 # EGX_EDGE_SHADOW
0 13 * * 0-4 sh /home/egx-agent/edge-releases/current/tools/edge_shadow.sh >/dev/null 2>&1 # EGX_EDGE_SHADOW_RETRY
0 14 * * 0-4 sh /home/egx-agent/edge-releases/current/tools/edge_health.sh >/dev/null 2>&1 # EGX_EDGE_HEALTH
0 9 * * 0 sh /home/egx-agent/edge-releases/current/tools/edge_release.sh >> /home/egx-agent/er1-autopilot/state/edge-shadow/release.log 2>&1 # EGX_EDGE_RELEASE
```

Weekly improvement loop: a scheduled Claude session every Saturday reads the
`edge-shadow-ledger` branch and CI, fixes problems and pushes to
`agent/er1c-free-acquisition`; the Sunday 09:00 cron deploys the latest revision
only if the edge tests pass inside the release. `RULE_FILES` in
`app/edge/shadow.py` are hashed into every ledger record: if the decision rules
change, the shadow refuses to append (health FAIL) until a new version with its
own ledger is registered, so routine improvements cannot alter the test.

## Pre-registered arms (EDGE-BT-v1)

Defined exactly in the `app/edge/backtest.py` docstring and frozen before the
first host run:

- `V1`, `V1_R`: EGX-RANK-v1 unchanged, without and with the EGX-REGIME-v1 gate.
- `MR`, `MR_R`: EGX-MR-v1 mean reversion (close > EMA100, RSI(2) < 10, exit
  first close above SMA(5) or 7 sessions, 2.5 ATR disaster stop on close).
- `TOPK`, `TOPK_R`: top 5 EGX-RANK-v1 scores among liquid uptrend names, hold 5
  sessions, close-based.

Common: 5 slots, one position per ticker, close-based fills for new arms
(the EGX daily open equals the previous close in most vendor bars), production
cost model (0.15% commission + 0.10% slippage per side) and a 2x cost stress.
Periods: DEVELOPMENT / VALIDATION halves, then a 120-session HOLDOUT.

## Pass gate

All must hold: ≥ 100 trades; net expectancy ≥ +0.10R; profit factor ≥ 1.3;
positive expectancy in DEVELOPMENT, VALIDATION and HOLDOUT; positive under 2x
costs; bootstrap 90% CI of expectancy above zero. Passing means
"candidate for forward shadow", never promotion or live money.

## Known limits

Survivorship is not controlled (only symbols with a stored series), corporate
actions follow the stored series, the equity curve is on a realized basis, and
V1 keeps the production open-based fill model. Verify the cost model against
the broker's actual EGX fee schedule before Phase 3.
