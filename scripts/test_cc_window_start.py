import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, time, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cc_window_start as ws
from cc_accounts import Paths

KST = timezone(timedelta(hours=9))
THURSDAY_0705 = datetime(2026, 12, 17, 7, 5, tzinfo=KST)
SCHEDULE = ws.Schedule(start=time(7, 0), days="weekdays", accounts=("local", "alt"))


def usage(resets_at: str | None = None, ok: bool = True, stale: bool = False) -> dict:
    window = {"utilization": 0.0}
    if resets_at is not None:
        window["resets_at"] = resets_at
    return {"ok": ok, "stale": stale, "windows": {"five_hour": window}}


IDLE = {"local": usage(), "alt": usage()}


class ScheduleParsingTests(unittest.TestCase):
    def test_reads_app_settings(self):
        schedule = ws.Schedule.from_dict({"startAt": "07:30", "days": "everyday", "accounts": ["alt"]})
        self.assertEqual(schedule, ws.Schedule(start=time(7, 30), days="everyday", accounts=("alt",)))

    def test_rejects_bad_values(self):
        bad = [
            {"startAt": "7am", "days": "weekdays", "accounts": []},
            {"startAt": "25:00", "days": "weekdays", "accounts": []},
            {"startAt": "07:00", "days": "weekends", "accounts": []},
            {"startAt": "07:00", "days": "weekdays", "accounts": "local"},
            {"startAt": "07:00", "days": "weekdays", "accounts": [1]},
            [],
        ]
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                ws.Schedule.from_dict(raw)

    def test_missing_file_means_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(ws.load_schedule(os.path.join(tmp, "none.json")))


class DueTests(unittest.TestCase):
    def due(self, now=THURSDAY_0705, schedule=SCHEDULE, usage_state=None, sent=None):
        return ws.due_accounts(schedule, IDLE if usage_state is None else usage_state, sent or {}, now)

    def test_idle_accounts_are_due_right_after_start(self):
        self.assertEqual(self.due(), ["local", "alt"])

    def test_only_selected_accounts(self):
        schedule = ws.Schedule(start=time(7, 0), days="weekdays", accounts=("alt",))
        self.assertEqual(self.due(schedule=schedule), ["alt"])

    def test_not_before_start(self):
        self.assertEqual(self.due(now=THURSDAY_0705.replace(hour=6, minute=59)), [])

    def test_no_late_catch_up(self):
        start = THURSDAY_0705.replace(minute=0)
        self.assertEqual(self.due(now=start + ws.START_GRACE), [])
        self.assertEqual(self.due(now=start + ws.START_GRACE - timedelta(seconds=1)), ["local", "alt"])

    def test_weekdays_skip_weekend(self):
        saturday = THURSDAY_0705 + timedelta(days=2)
        self.assertEqual(self.due(now=saturday), [])
        everyday = ws.Schedule(start=time(7, 0), days="everyday", accounts=("local",))
        self.assertEqual(self.due(now=saturday, schedule=everyday), ["local"])

    def test_running_window_is_left_alone(self):
        running = {"local": usage("2026-12-16T23:30:00+00:00"), "alt": usage("2026-12-16T21:00:00+00:00")}
        self.assertEqual(self.due(usage_state=running), ["alt"])
        just_ended = {"local": usage(THURSDAY_0705.isoformat()), "alt": usage("2026-12-16T22:05:01Z")}
        self.assertEqual(self.due(usage_state=just_ended), ["local"])

    def test_expired_token_still_starts_an_ended_window(self):
        last_known = {"local": usage("2026-12-16T20:00:00+00:00", stale=True),
                      "alt": usage("2026-12-16T23:00:00+00:00", stale=True)}
        self.assertEqual(self.due(usage_state=last_known), ["local"])

    def test_no_usage_data_is_left_alone(self):
        self.assertEqual(self.due(usage_state={"local": {"ok": False, "error": "no_credentials"}}), [])

    def test_account_without_usage_entry_is_skipped(self):
        self.assertEqual(self.due(usage_state={"alt": usage()}), ["alt"])

    def test_once_per_day_but_failures_retry(self):
        sent = {"local": {"date": "2026-12-17", "ok": True}, "alt": {"date": "2026-12-17", "ok": False}}
        self.assertEqual(self.due(sent=sent), ["alt"])
        yesterday = {"local": {"date": "2026-12-16", "ok": True}}
        self.assertEqual(self.due(sent=yesterday), ["local", "alt"])


class FailureTests(unittest.TestCase):
    def test_only_todays_failures(self):
        sent = {
            "local": {"date": "2026-12-17", "ok": False, "error": "Not logged in"},
            "alt": {"date": "2026-12-17", "ok": True, "error": None},
            "old": {"date": "2026-12-16", "ok": False, "error": "boom"},
            "blank": {"date": "2026-12-17", "ok": False, "error": None},
        }
        self.assertEqual(ws.failures_on(THURSDAY_0705.date(), sent),
                         {"local": "Not logged in", "blank": "unknown error"})


class StartWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = Paths(home=self.tmp.name)
        os.makedirs(self.paths.bin_dir)
        self.claude = os.path.join(self.paths.bin_dir, "claude")
        with open(self.claude, "w") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(self.claude, 0o755)
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, returncode=0, stderr="", raises=None):
        def run(args, **kwargs):
            self.calls.append((args, kwargs))
            if raises:
                raise raises
            return subprocess.CompletedProcess(args, returncode, stdout="", stderr=stderr)
        return run

    def test_default_account_runs_without_config_dir(self):
        account = {"label": "local", "configDir": self.paths.base}
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/elsewhere"}):
            error = ws.start_window(account, self.paths, self.runner())
        self.assertIsNone(error)
        args, kwargs = self.calls[0]
        self.assertNotIn("CLAUDE_CONFIG_DIR", kwargs["env"])
        self.assertEqual(args[0], self.claude)
        self.assertEqual(args[1:3], ["-p", ws.PROMPT])
        self.assertEqual(args[args.index("--model") + 1], "haiku")
        self.assertIn("--no-session-persistence", args)
        self.assertEqual(args[args.index("--setting-sources") + 1], "")

    def test_profile_account_uses_its_config_dir(self):
        account = {"label": "alt", "configDir": "/Users/x/.claude-alt"}
        ws.start_window(account, self.paths, self.runner())
        self.assertEqual(self.calls[0][1]["env"]["CLAUDE_CONFIG_DIR"], "/Users/x/.claude-alt")

    def test_failure_is_reported(self):
        account = {"label": "alt", "configDir": "/Users/x/.claude-alt"}
        self.assertEqual(ws.start_window(account, self.paths, self.runner(1, "Not logged in\n")), "Not logged in")
        self.assertEqual(ws.start_window(account, self.paths, self.runner(2)), "exit 2")
        timeout = subprocess.TimeoutExpired("claude", ws.SEND_TIMEOUT_SEC)
        self.assertEqual(ws.start_window(account, self.paths, self.runner(raises=timeout)), "timed out")


class RunTests(unittest.TestCase):
    def test_sends_records_and_skips_unknown_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = os.path.join(tmp, "window.json")
            state_path = os.path.join(tmp, "state.json")
            with open(settings_path, "w") as fh:
                json.dump({"startAt": "07:00", "days": "weekdays", "accounts": ["local", "gone", "alt"]}, fh)
            accounts = [{"label": "local", "configDir": "/a"}, {"label": "alt", "configDir": "/b"}]
            usage_state = {"local": usage(), "gone": usage(), "alt": usage()}
            started = []

            def start(account):
                started.append(account["label"])
                return None if account["label"] == "local" else "boom"

            results = ws.start_windows(usage_state, accounts, THURSDAY_0705, start, settings_path, state_path)
            with open(state_path) as fh:
                saved = json.load(fh)
            again = ws.start_windows(usage_state, accounts, THURSDAY_0705, start, settings_path, state_path)

        self.assertEqual(started, ["local", "alt", "alt"])
        self.assertEqual(results, {"local": None, "alt": "boom"})
        self.assertEqual(saved["local"], {"date": "2026-12-17", "ok": True, "error": None})
        self.assertEqual(saved["alt"], {"date": "2026-12-17", "ok": False, "error": "boom"})
        self.assertEqual(again, {"alt": "boom"})

    def test_off_without_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "state.json")
            results = ws.start_windows({}, [], THURSDAY_0705, lambda a: None, os.path.join(tmp, "none.json"), state_path)
            self.assertEqual(results, {})
            self.assertFalse(os.path.exists(state_path))


if __name__ == "__main__":
    unittest.main()
