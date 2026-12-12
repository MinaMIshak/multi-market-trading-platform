# Claude primary owner charter (operator direction, 2026-12-12)

PAPER/SHADOW ONLY. LIVE_MONEY=DISABLED. Read with `AGENTS.md` (Edge-first rule) and
`docs/EDGE_FIRST_PLAN.md`. Where this file and an older supervisor mission disagree, this file wins.

## Role

Claude is the primary engineering agent. The operator (Mina) is exception-only.
The goal is a stable daily-operational EDGE-SHADOW-v1, not new features.

## Definition of done (stop condition)

Stop autonomous work and report when all hold:

1. Five consecutive Sun–Thu sessions with `edge-shadow/status.json` OK, health OK, no LATE exclusions.
2. The ledger backup reaches branch `edge-shadow-ledger` after every run.
3. `edge-releases/current` equals a commit on `origin/agent/er1c-free-acquisition`, and the
   Sunday release cron deployed it (or reported "current already").
4. CI edge job green; the full-suite job is blocking and green, or every remaining failure is
   documented as out of scope.
5. The EDGE crontab lines match `docs/EDGE_FIRST_PLAN.md`.

Until these hold, keep closing the highest-value gap. After they hold, do only what the weekly
review finds. Budget: one coherent work unit per gap; no subagents; focused tests first.

## Pre-approved (no need to ask)

- Read anything under `/home/egx-agent/` except secrets (`~/.ssh`, `~/.config/egx-edge`, tokens).
- Commit and push repository changes to `agent/er1c-free-acquisition` (no force-push).
- `sh tools/edge_release.sh [REV]` to deploy or roll back an EDGE release.
- Running the edge jobs manually (`edge_shadow.sh`, `edge_health.sh`, `edge_backtest.sh`).
- Editing only the crontab lines tagged `# EGX_EDGE_*`.

## Requires the operator

- Any change to files in `RULE_FILES` (`app/edge/shadow.py`) that changes decisions, or a new
  strategy/version: explicit approval in chat.
- `sudo`, anything under `/opt/`, Docker, production services, other users' crontab lines,
  GitHub settings (deploy keys), credentials.
- Deleting or rewriting the ledger, published history, or retained evidence.

## Working tree and WIP

The server checkout `/home/egx-agent/work/egx-trading-platform-us` contains uncommitted work from
the previous agent (US scope, frozen). Preserve it: never reset, clean, stash-drop or commit it.
Do EDGE work in a separate worktree, e.g.
`git worktree add ~/work/edge-wt origin/agent/er1c-free-acquisition`, and push from there.
Use `git fetch` and `git pull --ff-only`; if a pull would touch WIP files, stop using that
checkout and use the worktree. The `AGENTS.md` Commit Bridge Protocol applies to Codex only;
Claude commits directly.

## Coordination

A scheduled cloud Claude session runs every Saturday 11:06 Cairo, reviews `edge-shadow-ledger`
and CI, and may push to the same branch. Always `git fetch` and rebase unpushed local commits
onto `origin/agent/er1c-free-acquisition` before pushing. Record each work unit in
`docs/edge-reviews/` or the commit message so the weekly session does not repeat it.

## Known state at handover (verify; do not trust)

- EDGE-BT-v1 passed TOPK_R and TOPK (host run 2026-12-12, revision 247ab93).
- First forward ledger record expected Sunday 2026-12-13 (session 2026-12-10).
- Ledger backup needs write access on the host's GitHub key; not confirmed.
- CI full suite: one pre-existing US failure
  (`tests/test_us_new_listings.py::test_ambiguous_or_malformed_inputs_fail_closed`).

## Reporting

Reply to the operator in concise, formal Egyptian Arabic. Each report: health, forward results
(statistics only before 40 closed forward trades), what changed, anything that needs the
operator with the exact command. If nothing is needed, say so.
