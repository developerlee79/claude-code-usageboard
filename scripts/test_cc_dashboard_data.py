import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cc_dashboard_data as dash


def write(path: str, payload: object) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(payload if isinstance(payload, str) else json.dumps(payload))


class CollectTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.paths = dash.Paths(self.root)
        self.config = os.path.join(self.root, ".claude-alt")
        self.claude_json = os.path.join(self.config, ".claude.json")
        self.usage_path = os.path.join(self.root, "usage.json")
        self.accounts = [{"label": "alt", "configDir": self.config, "command": "alt", "managed": True}]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def collect(self, signed_in=True) -> dict:
        return dash.collect(self.accounts, self.usage_path, self.paths,
                            lambda account, paths: signed_in)["accounts"][0]

    def test_carries_command_and_managed_flag_for_the_app(self) -> None:
        account = self.collect()

        self.assertNotIn("sessions", account)
        self.assertEqual((account["command"], account["managed"], account["renamable"]), ("alt", True, True))
        self.assertIsNone(account["aliasCommand"])

    def test_reports_todays_window_start_failure(self) -> None:
        self.assertIsNone(self.collect()["windowStartError"])
        today = dash.datetime.now().astimezone().date().isoformat()
        write(os.path.join(self.paths.base, "usageboard-window-state.json"),
              {"alt": {"date": today, "ok": False, "error": "Not logged in"}})

        self.assertEqual(self.collect()["windowStartError"], "Not logged in")

    def test_flags_usage_as_stale_when_the_poller_stopped_or_never_ran(self) -> None:
        missing = dash.collect(self.accounts, self.usage_path, self.paths, lambda account, paths: True)
        write(self.usage_path, {"updatedAt": "2000-01-01T00:00:00Z", "accounts": {}})
        old = dash.collect(self.accounts, self.usage_path, self.paths, lambda account, paths: True)
        write(self.usage_path, {"updatedAt": dash.datetime.now(dash.timezone.utc).isoformat(), "accounts": {}})
        recent = dash.collect(self.accounts, self.usage_path, self.paths, lambda account, paths: True)

        self.assertEqual((missing["usageStale"], old["usageStale"], recent["usageStale"]), (True, True, False))

    def test_sign_in_state_covers_signed_out_expired_and_rejected(self) -> None:
        now = dash.datetime(2026, 1, 15, 12, 0, tzinfo=dash.timezone.utc)
        cases = [
            (False, {}, (True, "signed_out")),
            (True, {"loginExpiresAt": "2026-01-15T11:51:12Z"}, (True, "expired")),
            (True, {"loginExpiresAt": "2026-02-01T00:00:00Z", "error": "http_401"}, (True, "rejected")),
            (True, {"loginExpiresAt": "2026-02-01T00:00:00Z", "error": "token_expired"}, (False, None)),
            (True, {}, (False, None)),
        ]
        for logged_in, raw, expected in cases:
            with self.subTest(raw=raw, logged_in=logged_in):
                state = dash.sign_in_state(logged_in, raw, now)
                self.assertEqual((state["signInNeeded"], state["signInReason"]), expected)

    def test_collect_reports_expired_login_from_poller_data(self) -> None:
        write(self.claude_json, {"oauthAccount": {"emailAddress": "a@example.com"}})
        write(self.usage_path, {"updatedAt": "2026-01-01T00:00:00Z", "accounts": {
            "alt": {"ok": True, "windows": {}, "loginExpiresAt": "2000-01-01T00:00:00Z"}}})

        account = self.collect()

        self.assertEqual((account["signInNeeded"], account["signInReason"]), (True, "expired"))

    def test_passes_model_specific_weekly_limits_through(self) -> None:
        write(self.usage_path, {"updatedAt": "2026-01-01T00:00:00Z", "accounts": {"alt": {
            "ok": True, "windows": {},
            "scoped": [{"key": "fable", "name": "Fable", "utilization": 52.0, "resets_at": "2026-01-03T22:00:00+00:00"},
                       {"key": "broken", "name": 7, "utilization": "x"}]}}})

        scoped = self.collect()["usage"]["scoped"]

        self.assertEqual(scoped, [{"name": "Fable", "utilization": 52.0, "resetsAt": "2026-01-03T22:00:00+00:00"}])

    def test_reads_accounts_from_registry_when_not_given(self) -> None:
        write(self.paths.registry, {"accounts": self.accounts + [{"label": "claude-team", "configDir": os.path.join(self.root, ".claude-team")}]})

        labels = [a["label"] for a in dash.collect(None, self.usage_path, self.paths,
                                                   lambda account, paths: False)["accounts"]]

        self.assertEqual(labels, ["alt", "claude-team"])

    def test_maps_usage_windows_for_the_account_label(self) -> None:
        write(self.usage_path, {
            "updatedAt": "2026-01-01T00:00:00Z",
            "accounts": {
                "local": {"ok": True, "windows": {"five_hour": {"utilization": 1.0, "resets_at": "x"}}},
                "alt": {"ok": True, "stale": True, "error": "token_expired", "windows": {
                    "five_hour": {"utilization": 70.0, "resets_at": "2026-01-01T05:00:00+00:00"},
                    "seven_day": {"utilization": 39.0, "resets_at": "2026-01-07T00:00:00+00:00"},
                    "seven_day_opus": {"utilization": 5.0, "resets_at": "y"},
                }},
            },
        })

        usage = self.collect()["usage"]

        self.assertEqual(usage["windows"], {
            "five_hour": {"utilization": 70.0, "resetsAt": "2026-01-01T05:00:00+00:00"},
            "seven_day": {"utilization": 39.0, "resetsAt": "2026-01-07T00:00:00+00:00"},
        })
        self.assertTrue(usage["stale"])
        self.assertEqual(usage["error"], "token_expired")

    def test_missing_usage_and_profile_are_reported_not_raised(self) -> None:
        account = self.collect()

        self.assertFalse(account["loggedIn"])
        self.assertEqual(account["usage"], {"ok": False, "stale": False, "error": "no_data", "windows": {}, "scoped": []})

    def test_reads_profile_from_oauth_account(self) -> None:
        write(self.claude_json, {"oauthAccount": {"emailAddress": "a@example.com", "organizationName": "Org"}})

        account = self.collect()

        self.assertTrue(account["loggedIn"])
        self.assertEqual((account["email"], account["organization"]), ("a@example.com", "Org"))

    def test_copied_profile_without_keychain_login_is_not_signed_in(self) -> None:
        write(self.claude_json, {"oauthAccount": {"emailAddress": "someone-else@example.com"}})

        account = self.collect(signed_in=False)

        self.assertFalse(account["loggedIn"])
        self.assertNotIn("email", account)

    def test_missing_login_needs_sign_in_even_when_keychain_item_exists(self) -> None:
        now = dash.datetime(2026, 1, 15, 12, 0, tzinfo=dash.timezone.utc)
        for error in ("no_credentials", "not_logged_in"):
            for expires in (None, "2026-02-01T00:00:00Z"):
                with self.subTest(error=error, expires=expires):
                    state = dash.sign_in_state(True, {"error": error, "loginExpiresAt": expires}, now)
                    self.assertEqual(state, {"signInNeeded": True, "signInReason": "signed_out"})

    def test_temporary_failures_need_sign_in_only_once_the_login_expired(self) -> None:
        now = dash.datetime(2026, 1, 15, 12, 0, tzinfo=dash.timezone.utc)
        cases = [
            ("keychain_timeout", "2026-02-01T00:00:00Z", (False, None)),
            ("keychain_unreadable", "2026-02-01T00:00:00Z", (False, None)),
            ("URLError", "2026-02-01T00:00:00Z", (False, None)),
            ("keychain_timeout", "2026-01-15T11:51:12Z", (True, "expired")),
        ]
        for error, expires, expected in cases:
            with self.subTest(error=error, expires=expires):
                state = dash.sign_in_state(True, {"error": error, "loginExpiresAt": expires}, now)
                self.assertEqual((state["signInNeeded"], state["signInReason"]), expected)


if __name__ == "__main__":
    unittest.main()
