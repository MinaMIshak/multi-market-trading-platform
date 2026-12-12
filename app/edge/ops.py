"""EDGE-SHADOW-v1 operations: run status, health check and optional Telegram notifications.

    python -m app.edge.ops status --state DIR --code N --backup-code N --revision REV
    python -m app.edge.ops check  --state DIR [--notify]
    python -m app.edge.ops notify-run --state DIR

Telegram is optional and free: put TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in
~/.config/egx-edge/telegram.env (mode 600, KEY=VALUE lines). Without that file
nothing is sent. The token never enters the repository, logs or reports.
LIVE_MONEY=DISABLED.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.edge.shadow import read_ledger

CAIRO = timezone(timedelta(hours=2))  # EGX hours; Egypt DST shifts only the alert window by an hour
RUN_DAYS = (6, 0, 1, 2, 3)  # Python weekday(): Sunday..Thursday
CHECK_AFTER = (13, 30)  # by then the 10:30 run and the 13:00 retry should have succeeded
CONFIG = Path(os.path.expanduser("~/.config/egx-edge/telegram.env"))


def write_status(state: Path, *, code: int, backup_code: int | None, revision: str, now: datetime) -> dict:
    previous = load_json(state / "status.json") or {}
    report = load_json(state / "shadow_report.json") or {}
    status = {
        "last_run_at": now.isoformat(),
        "last_run_result": "OK" if code == 0 else f"FAILED exit={code}",
        "last_success_at": now.isoformat() if code == 0 else previous.get("last_success_at"),
        "backup": None if backup_code is None else ("OK" if backup_code == 0 else f"FAILED exit={backup_code}"),
        "revision": revision,
        "last_session": report.get("last_session") if code == 0 else previous.get("last_session"),
        "ledger_records": report.get("ledger_records") if code == 0 else previous.get("ledger_records"),
    }
    _atomic(state / "status.json", json.dumps(status, indent=1, sort_keys=True))
    return status


def previous_run_day(day):
    day -= timedelta(days=1)
    while day.weekday() not in RUN_DAYS:
        day -= timedelta(days=1)
    return day


def health(state: Path, now: datetime) -> dict:
    """Pure evaluation of the files in ``state``. Levels: OK, WARN, FAIL."""
    problems, warnings = [], []
    status = load_json(state / "status.json")
    if status is None:
        problems.append("no status.json: the shadow job has never completed")
    else:
        if status["last_run_result"] != "OK":
            problems.append(f"last run {status['last_run_result']} at {status['last_run_at']}")
        if status.get("backup") not in ("OK", None):
            warnings.append(f"ledger backup {status['backup']}")
        local = now.astimezone(CAIRO)
        if local.weekday() in RUN_DAYS and (local.hour, local.minute) >= CHECK_AFTER:
            success = status.get("last_success_at")
            if not success or datetime.fromisoformat(success).astimezone(CAIRO).date() != local.date():
                problems.append("no successful run today")
            expected = previous_run_day(local.date()).isoformat()
            if (status.get("last_session") or "") < expected:
                warnings.append(f"latest EGX session {status.get('last_session')} is before {expected} "
                                "(holiday, or the 08:30 data chain did not finish)")
    ledger = state / "ledger.jsonl"
    if ledger.exists():
        try:
            read_ledger(ledger.read_text().splitlines())
        except ValueError as error:
            problems.append(f"ledger integrity: {error}")
    level = "FAIL" if problems else ("WARN" if warnings else "OK")
    return {"level": level, "problems": problems, "warnings": warnings, "checked_at": now.isoformat()}


def load_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _atomic(path: Path, text: str):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def telegram_config(path: Path = CONFIG):
    if not path.exists():
        return None
    if path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PermissionError(f"{path} must be readable by its owner only (chmod 600)")
    values = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    if not values.get("TELEGRAM_BOT_TOKEN") or not values.get("TELEGRAM_CHAT_ID"):
        return None
    return values["TELEGRAM_BOT_TOKEN"], values["TELEGRAM_CHAT_ID"]


def send(text: str, config=None) -> bool:
    config = config if config is not None else telegram_config()
    if not config:
        return False
    token, chat = config
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"})
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data.encode())
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status == 200
    except OSError as error:  # never echo the URL: it contains the token
        print(f"telegram send failed: {type(error).__name__}", file=sys.stderr)
        return False


def run_message(state: Path) -> str:
    status = load_json(state / "status.json") or {}
    if status.get("last_run_result") != "OK":
        return f"EGX edge shadow: RUN FAILED ({status.get('last_run_result')}). Check edge-shadow/run.log."
    report = load_json(state / "shadow_report.json") or {}
    lines = [f"EGX edge shadow — session {report.get('last_session')} — regime ON: {report.get('last_regime_on')}",
             "PAPER ONLY. LIVE_MONEY=DISABLED."]
    for arm in ("TOPK_R", "TOPK"):
        a = report.get("arms", {}).get(arm, {})
        m = a.get("closed", {})
        lines.append(f"\n{arm}: closed {m.get('trades', 0)}, exp R {m.get('expectancy_r')}, PF {m.get('profit_factor')}")
        entries = ", ".join(c["ticker"] for c in a.get("enter_at_next_close", [])) or "none"
        lines.append(f"enter at next close: {entries}")
        for t in a.get("open", []):
            lines.append(f"open {t['ticker']}: {t['net_return'] * 100:+.2f}% ({t['sessions_held']}/5), "
                         f"close-stop {t['stop']}")
    if status.get("backup") not in ("OK", None):
        lines.append(f"\nWARNING ledger backup {status['backup']}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("status")
    s.add_argument("--state", required=True)
    s.add_argument("--code", type=int, required=True)
    s.add_argument("--backup-code", type=int)
    s.add_argument("--revision", default="unknown")
    c = sub.add_parser("check")
    c.add_argument("--state", required=True)
    c.add_argument("--notify", action="store_true")
    n = sub.add_parser("notify-run")
    n.add_argument("--state", required=True)
    args = parser.parse_args(argv)
    state, now = Path(args.state), datetime.now(timezone.utc)
    if args.command == "status":
        print(json.dumps(write_status(state, code=args.code, backup_code=args.backup_code,
                                      revision=args.revision, now=now), sort_keys=True))
        return 0
    if args.command == "notify-run":
        send(run_message(state))
        return 0
    result = health(state, now)
    state.mkdir(parents=True, exist_ok=True)
    _atomic(state / "health.json", json.dumps(result, indent=1, sort_keys=True))
    print(json.dumps(result, indent=1))
    if args.notify and result["level"] != "OK":
        send(f"EGX edge shadow health {result['level']}:\n" + "\n".join(result["problems"] + result["warnings"]))
    return {"OK": 0, "WARN": 1, "FAIL": 2}[result["level"]]


if __name__ == "__main__":
    sys.exit(main())
