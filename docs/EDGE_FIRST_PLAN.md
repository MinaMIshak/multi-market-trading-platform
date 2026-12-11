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
| 1 | EDGE-BT-v1 trade-level backtest over all stored EGX history (`app/edge/backtest.py`, `tools/edge_backtest.sh`) | Report produced on the host; each arm PASS/REJECTED | Code 2026-12-11; host run 2026-12-12 |
| 1b | If no arm passes: one more pre-registered round (EDGE-BT-v2) with at most 3 new hypotheses, written down before the run | Report | by 2026-12-19 |
| 2 | Daily forward shadow of the passing arm only (existing cron/runtime), one daily report on TODAY | Uninterrupted daily records | start ≤ 2026-12-21 |
| 3 | Go / No-Go on history + forward combined | Gate below on forward trades too | 8 weeks: ~2027-02-18; 12 weeks: ~2027-03-18 |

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
