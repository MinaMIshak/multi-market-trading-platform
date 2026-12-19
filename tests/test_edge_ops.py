"""EDGE-SHADOW-v1 operations tests (status, health, notifications, ledger backup script)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from app.edge import ops, shadow

ROOT = Path(__file__).resolve().parents[1]
SUNDAY_15_CAIRO = datetime(2026, 12, 13, 13, 0, tzinfo=timezone.utc)
SUNDAY_09_CAIRO = datetime(2026, 12, 13, 7, 0, tzinfo=timezone.utc)
SATURDAY = datetime(2026, 12, 12, 13, 0, tzinfo=timezone.utc)


class OpsTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)

    def _report(self, session="2026-12-10", records=1):
        (self.state / "shadow_report.json").write_text(json.dumps({
            "last_session": session, "ledger_records": records, "last_regime_on": True,
            "arms": {"TOPK_R": {"closed": {"trades": 0}, "enter_at_next_close": [{"ticker": "AAA"}],
                                "open": [{"ticker": "BBB", "net_return": 0.0123, "sessions_held": 2,
                                          "stop": 9.5}]},
                     "TOPK": {"closed": {"trades": 0}, "enter_at_next_close": [], "open": []}}}))

    def test_status_keeps_last_success_after_a_failure(self):
        self._report()
        ok = ops.write_status(self.state, code=0, backup_code=0, revision="r", now=SUNDAY_09_CAIRO)
        failed = ops.write_status(self.state, code=3, backup_code=None, revision="r", now=SUNDAY_15_CAIRO)
        self.assertEqual(failed["last_success_at"], ok["last_success_at"])
        self.assertEqual(failed["last_run_result"], "FAILED exit=3")
        self.assertEqual(failed["last_session"], "2026-12-10")

    def test_health_ok_when_today_succeeded_with_fresh_session(self):
        self._report("2026-12-10")
        ops.write_status(self.state, code=0, backup_code=0, revision="r", now=SUNDAY_09_CAIRO)
        self.assertEqual(ops.health(self.state, SUNDAY_15_CAIRO)["level"], "OK")

    def test_health_fails_when_no_run_today_on_a_run_day(self):
        self._report("2026-12-09")
        ops.write_status(self.state, code=0, backup_code=0, revision="r", now=SATURDAY)
        result = ops.health(self.state, SUNDAY_15_CAIRO)
        self.assertEqual(result["level"], "FAIL")
        self.assertIn("no successful run today", result["problems"])

    def test_health_not_checked_for_today_before_window_or_on_weekend(self):
        self._report("2026-12-09")
        ops.write_status(self.state, code=0, backup_code=0, revision="r", now=SATURDAY)
        self.assertEqual(ops.health(self.state, SUNDAY_09_CAIRO)["level"], "OK")
        self.assertEqual(ops.health(self.state, SATURDAY)["level"], "OK")

    def test_health_warns_on_stale_session_and_backup_failure(self):
        self._report("2026-12-08")
        ops.write_status(self.state, code=0, backup_code=1, revision="r", now=SUNDAY_09_CAIRO)
        result = ops.health(self.state, SUNDAY_15_CAIRO)
        self.assertEqual(result["level"], "WARN")
        self.assertEqual(len(result["warnings"]), 2)

    def test_health_fails_without_status_and_on_broken_ledger(self):
        self.assertEqual(ops.health(self.state, SATURDAY)["level"], "FAIL")
        (self.state / "ledger.jsonl").write_text(json.dumps({"session": "x", "prev_hash": "bad", "hash": "bad"}))
        self.assertTrue(any("ledger" in p for p in ops.health(self.state, SATURDAY)["problems"]))

    def test_previous_run_day_skips_friday_and_saturday(self):
        self.assertEqual(ops.previous_run_day(datetime(2026, 12, 13).date()).isoformat(), "2026-12-10")
        self.assertEqual(ops.previous_run_day(datetime(2026, 12, 14).date()).isoformat(), "2026-12-13")

    def test_run_message_lists_entries_and_open_positions(self):
        self._report()
        ops.write_status(self.state, code=0, backup_code=0, revision="r", now=SUNDAY_09_CAIRO)
        text = ops.run_message(self.state)
        self.assertIn("enter at next close: AAA", text)
        self.assertIn("open BBB: +1.23%", text)
        self.assertIn("LIVE_MONEY=DISABLED", text)

    def test_telegram_config_requires_owner_only_permissions(self):
        path = self.state / "telegram.env"
        path.write_text("TELEGRAM_BOT_TOKEN=abc\nTELEGRAM_CHAT_ID='42'\n")
        os.chmod(path, 0o644)
        with self.assertRaises(PermissionError):
            ops.telegram_config(path)
        os.chmod(path, 0o600)
        self.assertEqual(ops.telegram_config(path), ("abc", "42"))
        self.assertIsNone(ops.telegram_config(self.state / "missing.env"))

    def test_send_is_a_no_op_without_config(self):
        with mock.patch.object(ops, "telegram_config", return_value=None), \
                mock.patch("urllib.request.urlopen") as urlopen:
            self.assertFalse(ops.send("hello"))
            urlopen.assert_not_called()


class LedgerBackupScriptTests(unittest.TestCase):
    def _git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout

    def test_backup_pushes_and_continues_existing_history(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        remote = tmp / "remote.git"
        self._git("init", "-q", "--bare", str(remote))
        state = tmp / "state"
        state.mkdir()
        (state / "ledger.jsonl").write_text("one\n")
        env = {**os.environ, "EGX_EDGE_BACKUP_REMOTE": str(remote)}
        script = str(ROOT / "tools" / "edge_ledger_backup.sh")
        subprocess.run(["sh", script, str(state)], check=True, env=env, capture_output=True)
        (state / "ledger.jsonl").write_text("one\ntwo\n")
        subprocess.run(["sh", script, str(state)], check=True, env=env, capture_output=True)
        shutil.rmtree(state / "backup-repo")  # a rebuilt host must continue, not overwrite, the history
        (state / "ledger.jsonl").write_text("one\ntwo\nthree\n")
        subprocess.run(["sh", script, str(state)], check=True, env=env, capture_output=True)
        log = self._git("--git-dir", str(remote), "log", "--format=%s", "edge-shadow-ledger").splitlines()
        self.assertEqual(len(log), 3)
        content = self._git("--git-dir", str(remote), "show", "edge-shadow-ledger:ledger.jsonl")
        self.assertEqual(content, "one\ntwo\nthree\n")

    def _stub_python(self, tmp, report_session):
        """EGX_PYTHON stand-in: fakes the shadow job (no market data), runs app.edge.ops for real."""
        stub = tmp / "python"
        stub.write_text(f"""#!/bin/sh
if [ "$2" = app.edge.shadow_run ]; then
  [ "${{FAKE_SHADOW_CODE:-0}}" -eq 0 ] || exit "$FAKE_SHADOW_CODE"
  printf '{{"last_session": "{report_session}", "ledger_records": 1, "arms": {{}}}}' > "$8/shadow_report.json"
  printf 'rec\\n' >> "$8/ledger.jsonl"
  exit 0
fi
exec {sys.executable} "$@"
""")
        stub.chmod(0o755)
        return stub

    def _env(self, tmp, remote, stub, **extra):
        return {**os.environ, "EGX_EDGE_BACKUP_REMOTE": str(remote), "EGX_STATE": str(tmp / "state"),
                "EGX_PYTHON": str(stub), "PYTHONPATH": str(ROOT), "HOME": str(tmp), **extra}

    def test_shadow_run_pushes_its_own_status_and_health_check_pushes_health(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        remote = tmp / "remote.git"
        self._git("init", "-q", "--bare", str(remote))
        stub = self._stub_python(tmp, "2026-12-16")
        env = self._env(tmp, remote, stub)
        subprocess.run(["sh", str(ROOT / "tools" / "edge_shadow.sh")], check=True, env=env, capture_output=True)
        pushed = json.loads(self._git("--git-dir", str(remote), "show", "edge-shadow-ledger:status.json"))
        local = json.loads((tmp / "state" / "edge-shadow" / "status.json").read_text())
        self.assertEqual(pushed["last_run_result"], "OK")
        self.assertEqual(pushed["last_session"], "2026-12-16")
        self.assertEqual(pushed["last_run_at"][:10], local["last_run_at"][:10])
        self.assertEqual(local["backup"], "OK")

        failed = self._env(tmp, remote, stub, FAKE_SHADOW_CODE="3")
        run = subprocess.run(["sh", str(ROOT / "tools" / "edge_shadow.sh")], env=failed, capture_output=True)
        self.assertEqual(run.returncode, 3)
        pushed = json.loads(self._git("--git-dir", str(remote), "show", "edge-shadow-ledger:status.json"))
        self.assertEqual(pushed["last_run_result"], "FAILED exit=3")  # a failure reaches GitHub too

        subprocess.run(["sh", str(ROOT / "tools" / "edge_health.sh")], env=env, capture_output=True)
        pushed = json.loads(self._git("--git-dir", str(remote), "show", "edge-shadow-ledger:health.json"))
        local = json.loads((tmp / "state" / "edge-shadow" / "health.json").read_text())
        self.assertEqual(pushed, local)


if __name__ == "__main__":
    unittest.main()
