import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cc_alerts as alerts

DEFAULT = alerts.AlertSettings()


def account(label: str = "alt", five: float | None = 10.0, week: float | None = 10.0,
            signed_in: bool = True, ok: bool = True, stale: bool = False) -> dict:
    windows = {}
    if five is not None:
        windows["five_hour"] = {"utilization": five, "resetsAt": "2026-01-01T05:00:00+00:00"}
    if week is not None:
        windows["seven_day"] = {"utilization": week, "resetsAt": "2026-01-07T00:00:00+00:00"}
    return {"label": label, "loggedIn": signed_in, "usage": {"ok": ok, "stale": stale, "windows": windows}}


def run(steps: list[list[dict]], settings: alerts.AlertSettings = DEFAULT) -> list[list[tuple]]:
    state: dict = {}
    fired = []
    for accounts in steps:
        events, state = alerts.evaluate(accounts, state, settings)
        fired.append([(e["label"], e["kind"], e.get("window")) for e in events])
    return fired


class EvaluateTests(unittest.TestCase):
    def test_first_sighting_is_a_silent_baseline(self) -> None:
        self.assertEqual(run([[account(five=100.0, week=95.0)]]), [[]])

    def test_running_low_fires_once_when_crossing_the_threshold(self) -> None:
        fired = run([[account(five=70.0)], [account(five=81.0)], [account(five=85.0)]])

        self.assertEqual(fired, [[], [("alt", "low", "five_hour")], []])

    def test_threshold_is_respected(self) -> None:
        settings = alerts.AlertSettings(threshold=10)

        fired = run([[account(five=70.0)], [account(five=85.0)], [account(five=91.0)]], settings)

        self.assertEqual(fired, [[], [], [("alt", "low", "five_hour")]])

    def test_jumping_straight_to_full_sends_only_reached(self) -> None:
        fired = run([[account(week=50.0)], [account(week=100.0)], [account(week=100.0)]])

        self.assertEqual(fired, [[], [("alt", "reached", "seven_day")], []])

    def test_back_after_reset_and_alerts_rearm_for_next_cycle(self) -> None:
        fired = run([
            [account(five=90.0)],
            [account(five=100.0)],
            [account(five=0.0)],
            [account(five=85.0)],
        ])

        self.assertEqual(fired, [[], [("alt", "reached", "five_hour")],
                                 [("alt", "back", "five_hour")], [("alt", "low", "five_hour")]])

    def test_dropping_from_full_into_the_low_zone_sends_only_back(self) -> None:
        fired = run([[account(five=50.0)], [account(five=100.0)], [account(five=99.0)], [account(five=99.5)]])

        self.assertEqual(fired, [[], [("alt", "reached", "five_hour")], [("alt", "back", "five_hour")], []])

    def test_usage_above_100_counts_as_reached(self) -> None:
        fired = run([[account(week=50.0)], [account(week=104.0)], [account(week=0.0)]])

        self.assertEqual(fired, [[], [("alt", "reached", "seven_day")], [("alt", "back", "seven_day")]])

    def test_missing_window_keeps_its_state_until_it_returns(self) -> None:
        fired = run([[account(five=50.0)], [account(five=None)], [account(five=85.0)], [account(five=None)], [account(five=86.0)]])

        self.assertEqual(fired, [[], [], [("alt", "low", "five_hour")], [], []])

    def test_signing_back_in_starts_a_fresh_baseline(self) -> None:
        fired = run([
            [account(five=50.0)],
            [account(five=100.0)],
            [account(five=100.0, signed_in=False)],
            [account(five=10.0)],
        ])

        self.assertEqual(fired, [[], [("alt", "reached", "five_hour")], [("alt", "signed_out", None)], []])

    def test_old_usage_data_never_triggers_and_keeps_state(self) -> None:
        state: dict = {}
        _, state = alerts.evaluate([account(five=50.0)], state, DEFAULT)

        events, state = alerts.evaluate([account(five=85.0)], state, DEFAULT, usage_fresh=False)
        self.assertEqual(events, [])
        events, _ = alerts.evaluate([account(five=85.0)], state, DEFAULT)

        self.assertEqual([e["kind"] for e in events], ["low"])

    def test_low_rearms_when_usage_drops_back_without_reaching_full(self) -> None:
        fired = run([[account(five=50.0)], [account(five=85.0)], [account(five=5.0)], [account(five=82.0)]])

        self.assertEqual(fired, [[], [("alt", "low", "five_hour")], [], [("alt", "low", "five_hour")]])

    def test_signed_out_fires_on_transition_only(self) -> None:
        fired = run([[account()], [account(signed_in=False)], [account(signed_in=False)]])

        self.assertEqual(fired, [[], [("alt", "signed_out", None)], []])

    def test_expired_or_rejected_login_alerts_with_its_reason(self) -> None:
        expired = {**account(), "signInNeeded": True, "signInReason": "expired"}
        state: dict = {}
        _, state = alerts.evaluate([account(five=50.0)], state, DEFAULT)

        events, state = alerts.evaluate([expired], state, DEFAULT)
        again, _ = alerts.evaluate([expired], state, DEFAULT)

        self.assertEqual(events, [{"label": "alt", "kind": "signed_out", "reason": "expired"}])
        self.assertEqual(again, [])

    def test_new_account_that_never_signed_in_is_not_signed_out(self) -> None:
        self.assertEqual(run([[account(signed_in=False)], [account(signed_in=False)]]), [[], []])

    def test_stale_or_failed_usage_never_triggers_and_keeps_state(self) -> None:
        fired = run([
            [account(five=50.0)],
            [account(five=99.0, stale=True)],
            [account(five=99.0, ok=False)],
            [account(five=85.0)],
        ])

        self.assertEqual(fired, [[], [], [], [("alt", "low", "five_hour")]])

    def test_disabled_kinds_stay_silent_but_still_track_state(self) -> None:
        settings = alerts.AlertSettings(low=False, reached=False, back=False, signed_out=False)
        state: dict = {}
        for accounts in [[account(five=50.0)], [account(five=100.0)]]:
            events, state = alerts.evaluate(accounts, state, settings)
            self.assertEqual(events, [])

        events, _ = alerts.evaluate([account(five=100.0)], state, DEFAULT)

        self.assertEqual(events, [])

    def test_removed_accounts_are_dropped_from_state(self) -> None:
        _, state = alerts.evaluate([account("alt"), account("claude-team")], {}, DEFAULT)
        _, state = alerts.evaluate([account("alt")], state, DEFAULT)

        self.assertEqual(set(state), {"alt"})

    def test_events_carry_percent_and_reset_time(self) -> None:
        state: dict = {}
        _, state = alerts.evaluate([account(five=50.0)], state, DEFAULT)

        events, _ = alerts.evaluate([account(five=82.0)], state, DEFAULT)

        self.assertEqual(events, [{"label": "alt", "kind": "low", "window": "five_hour",
                                   "percent": 82.0, "resetsAt": "2026-01-01T05:00:00+00:00"}])


class SettingsTests(unittest.TestCase):
    def test_parses_json_with_defaults(self) -> None:
        settings = alerts.AlertSettings.from_json('{"threshold": 30, "back": false}')

        self.assertEqual(settings, alerts.AlertSettings(threshold=30, back=False))

    def test_rejects_bad_input(self) -> None:
        for raw in ["[]", '{"threshold": 0}', '{"threshold": 100}', '{"threshold": "20"}', "not json"]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                alerts.AlertSettings.from_json(raw)


class FreshnessTests(unittest.TestCase):
    def test_recent_usage_is_fresh_and_old_or_missing_is_not(self) -> None:
        now = alerts.parse_iso("2026-01-01T00:10:00Z")
        cases = [("2026-01-01T00:08:00Z", True), ("2026-01-01T00:00:01Z", True),
                 ("2025-12-31T23:59:00Z", False), (None, False), ("garbage", False)]
        for updated_at, fresh in cases:
            with self.subTest(updated_at=updated_at):
                self.assertEqual(alerts.usage_is_fresh(updated_at, now), fresh)


class RunAlertsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "alerts.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_state_survives_between_runs(self) -> None:
        alerts.run_alerts([account(five=50.0)], DEFAULT, self.path)
        first = alerts.run_alerts([account(five=85.0)], DEFAULT, self.path)
        again = alerts.run_alerts([account(five=85.0)], DEFAULT, self.path)

        self.assertEqual([e["kind"] for e in first], ["low"])
        self.assertEqual(again, [])

    def test_corrupt_state_file_restarts_from_a_silent_baseline(self) -> None:
        with open(self.path, "w") as fh:
            fh.write("{broken")

        self.assertEqual(alerts.run_alerts([account(five=100.0)], DEFAULT, self.path), [])
        with open(self.path) as fh:
            self.assertIn("alt", json.load(fh))


if __name__ == "__main__":
    unittest.main()
