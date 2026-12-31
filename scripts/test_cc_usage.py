#!/usr/bin/env python3
"""Spec tests for the usage poller, renderer and statusline."""
import contextlib
import fcntl
import importlib.util
import io
import json
import os
import re
import stat
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error
from datetime import datetime, timedelta, timezone

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

import cc_accounts  # noqa: E402
import cc_usage_render  # noqa: E402

_poll_spec = importlib.util.spec_from_file_location(
    "cc_usage_poll", os.path.join(SCRIPT_DIR, "cc-usage-poll.py"))
poll = importlib.util.module_from_spec(_poll_spec)
_poll_spec.loader.exec_module(poll)

fcntl_flock = fcntl.flock

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

NOW = datetime(2026, 8, 6, 1, 29, 0, tzinfo=timezone.utc)


def plain(text):
    return ANSI_RE.sub("", text)


def iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def offset_iso(**delta):
    return (NOW + timedelta(**delta)).isoformat()


def make_cache(accounts, updated_at=None):
    return {"updatedAt": updated_at or iso(NOW), "accounts": accounts}


def ok_account(windows):
    return {"ok": True, "windows": windows}


def failed_account(error):
    return {"ok": False, "error": error}


def window(utilization, resets_at=None):
    payload = {"utilization": utilization}
    if resets_at is not None:
        payload["resets_at"] = resets_at
    return payload


def stale_account(windows, error):
    return {"ok": True, "stale": True, "error": error, "windows": windows}


def two_account_cache(local_five, local_seven, alt_five, alt_seven,
                      updated_at=None):
    return make_cache({
        "local": ok_account({"five_hour": window(local_five),
                             "seven_day": window(local_seven)}),
        "alt": ok_account({"five_hour": window(alt_five),
                           "seven_day": window(alt_seven)}),
    }, updated_at=updated_at)


class NormalizeWindowTests(unittest.TestCase):
    def test_사용률을_소수_첫째자리로_반올림한다(self):
        result = poll.normalize_window({"utilization": 12.34})

        self.assertEqual(result["utilization"], 12.3)

    def test_resets_at_이_있으면_함께_저장한다(self):
        result = poll.normalize_window(
            {"utilization": 59.0, "resets_at": "2026-08-06T05:29:59+00:00"})

        self.assertEqual(result["resets_at"], "2026-08-06T05:29:59+00:00")

    def test_resets_at_이_없으면_그_필드를_넣지_않는다(self):
        result = poll.normalize_window({"utilization": 59.0})

        self.assertNotIn("resets_at", result)

    def test_윈도우가_객체가_아니면_버린다(self):
        for raw in (None, 42, "five_hour", ["utilization"]):
            with self.subTest(raw=raw):
                self.assertIsNone(poll.normalize_window(raw))

    def test_utilization_이_숫자가_아니면_버린다(self):
        for raw in ({}, {"utilization": None}, {"utilization": "59"},
                    {"utilization": {}}):
            with self.subTest(raw=raw):
                self.assertIsNone(poll.normalize_window(raw))


class NormalizeUsageTests(unittest.TestCase):
    def test_취급하는_네_윈도우_이름을_모두_보존한다(self):
        payload = {name: {"utilization": 10.0} for name in
                   ("five_hour", "seven_day", "seven_day_opus",
                    "seven_day_sonnet")}

        result = poll.normalize_usage(payload)

        self.assertEqual(set(result), {"five_hour", "seven_day",
                                       "seven_day_opus", "seven_day_sonnet"})

    def test_취급하지_않는_윈도우_이름은_버린다(self):
        payload = {"five_hour": {"utilization": 10.0},
                   "one_hour": {"utilization": 99.0},
                   "monthly": {"utilization": 5.0}}

        result = poll.normalize_usage(payload)

        self.assertEqual(list(result), ["five_hour"])

    def test_유효하지_않은_윈도우만_골라_버린다(self):
        payload = {"five_hour": {"utilization": 59.0},
                   "seven_day": {"utilization": "bad"},
                   "seven_day_opus": None}

        result = poll.normalize_usage(payload)

        self.assertEqual(list(result), ["five_hour"])
        self.assertEqual(result["five_hour"]["utilization"], 59.0)

    def test_유효한_윈도우가_없으면_빈_결과를_돌려준다(self):
        result = poll.normalize_usage({"one_hour": {"utilization": 1.0}})

        self.assertEqual(result, {})

    def test_취급_윈도우_이름_목록이_사양과_일치한다(self):
        self.assertEqual(set(poll.WINDOW_KEYS),
                         {"five_hour", "seven_day", "seven_day_opus",
                          "seven_day_sonnet"})


class IsExpiredTests(unittest.TestCase):
    def _epoch_ms(self, offset_seconds):
        return int((time.time() + offset_seconds) * 1000)

    def test_만료시각이_과거면_만료로_본다(self):
        self.assertTrue(
            poll.is_expired({"accessToken": "tok",
                             "expiresAt": self._epoch_ms(-3600)}))

    def test_만료시각이_미래면_만료가_아니다(self):
        self.assertFalse(
            poll.is_expired({"accessToken": "tok",
                             "expiresAt": self._epoch_ms(3600)}))

    def test_만료시각이_없으면_만료로_보지_않는다(self):
        self.assertFalse(poll.is_expired({"accessToken": "tok"}))


class AccountStateTests(unittest.TestCase):
    def _epoch_ms(self, offset_seconds):
        return int((time.time() + offset_seconds) * 1000)

    def test_credential_자체가_없으면_no_credentials(self):
        self.assertEqual(poll.account_state(None),
                         {"ok": False, "error": "no_credentials"})

    def test_oauth_블록이_없으면_no_credentials(self):
        self.assertEqual(poll.account_state({}),
                         {"ok": False, "error": "no_credentials"})

    def test_accessToken_이_없으면_not_logged_in(self):
        result = poll.account_state({"claudeAiOauth": {}})

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "not_logged_in")

    def test_accessToken_이_빈_문자열이면_not_logged_in(self):
        result = poll.account_state(
            {"claudeAiOauth": {"accessToken": "",
                               "expiresAt": self._epoch_ms(3600)}})

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "not_logged_in")

    def test_만료된_토큰이면_token_expired(self):
        result = poll.account_state(
            {"claudeAiOauth": {"accessToken": "sk-ant-oat-EXPIRED",
                               "expiresAt": self._epoch_ms(-60)}})

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "token_expired")

    def test_실패_결과에_액세스_토큰이_남지_않는다(self):
        token = "sk-ant-oat-SHOULD-NOT-LEAK"

        result = poll.account_state(
            {"claudeAiOauth": {"accessToken": token,
                               "expiresAt": self._epoch_ms(-60)}})

        self.assertNotIn(token, json.dumps(result))


class EmptyCredentialsTests(unittest.TestCase):
    def test_로그인_전_빈_객체는_no_credentials_로_판정된다(self):
        self.assertEqual(poll.account_state({}), {"ok": False, "error": "no_credentials"})


class ScopedLimitsTests(unittest.TestCase):
    LIMITS = [
        {"kind": "session", "percent": 61, "resets_at": "2026-01-01T10:00:00+00:00", "scope": None},
        {"kind": "weekly_all", "percent": 97, "resets_at": "2026-01-03T22:00:00+00:00", "scope": None},
        {"kind": "session_scoped", "percent": 12, "resets_at": "2026-01-01T10:00:00+00:00",
         "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}, "scope_key": "fable"},
        {"kind": "weekly_scoped", "percent": 52, "resets_at": "2026-01-03T22:00:00+00:00",
         "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}, "scope_key": "fable"},
    ]

    def test_모델별_주간_한도만_뽑는다(self):
        self.assertEqual(poll.scoped_limits({"limits": self.LIMITS}), [
            {"key": "fable", "name": "Fable", "utilization": 52.0, "resets_at": "2026-01-03T22:00:00+00:00"}])

    def test_목록이_없거나_형식이_틀린_항목은_건너뛴다(self):
        broken = [
            {"kind": "weekly_scoped", "percent": "52", "scope": {"model": {"display_name": "X"}}},
            {"kind": "weekly_scoped", "percent": 10, "scope": None},
            {"kind": "weekly_scoped", "percent": 10, "scope": {"model": {"display_name": ""}}},
            "junk",
        ]
        for payload in [{}, {"limits": None}, {"limits": "x"}, {"limits": broken}]:
            with self.subTest(payload=payload):
                self.assertEqual(poll.scoped_limits(payload), [])

    def test_이어받을_때_모델별_한도도_함께_넘긴다(self):
        previous = {"ok": True, "windows": {"five_hour": window(59.0)},
                    "scoped": [{"key": "fable", "name": "Fable", "utilization": 52.0, "resets_at": None}]}

        result = poll.carry_forward(previous, {"ok": False, "error": "URLError"})

        self.assertEqual(result["scoped"], previous["scoped"])


class LoginExpiryTests(unittest.TestCase):
    def test_갱신_토큰_만료_시각을_UTC_ISO_로_돌려준다(self):
        credentials = {"claudeAiOauth": {"refreshTokenExpiresAt": 1767225600123}}

        self.assertEqual(poll.login_expires_at(credentials), "2026-01-01T00:00:00Z")

    def test_값이_없거나_형식이_틀리면_None(self):
        for credentials in [None, {}, {"claudeAiOauth": {}}, {"claudeAiOauth": {"refreshTokenExpiresAt": "soon"}},
                            {"claudeAiOauth": {"refreshTokenExpiresAt": True}}]:
            with self.subTest(credentials=credentials):
                self.assertIsNone(poll.login_expires_at(credentials))

    def test_결과에_토큰_값은_들어가지_않는다(self):
        credentials = {"claudeAiOauth": {"refreshTokenExpiresAt": 1767225600123, "refreshToken": "secret-refresh"}}

        self.assertNotIn("secret", json.dumps(poll.login_expires_at(credentials)))


class KeychainServiceTests(unittest.TestCase):
    """Pins Claude Code's keychain naming: "Claude Code-credentials" plus "-" and the first
    8 hex chars of sha256(CLAUDE_CONFIG_DIR). If Claude Code changes the rule, profile
    accounts silently stop updating, so this catches it."""

    def test_기본_프로필은_접미사가_없다(self):
        self.assertEqual(poll.keychain_service(), "Claude Code-credentials")
        self.assertEqual(poll.keychain_service(None), "Claude Code-credentials")
        self.assertEqual(poll.keychain_service(""), "Claude Code-credentials")

    def test_config_dir_는_경로_sha256_앞8자를_접미사로_받는다(self):
        self.assertEqual(
            poll.keychain_service("/Users/example/.claude-alt"),
            "Claude Code-credentials-465abecf",
        )

    def test_경로가_다르면_접미사도_다르다(self):
        self.assertNotEqual(
            poll.keychain_service("/Users/example/.claude-alt"),
            poll.keychain_service("/Users/example/.claude-bot"),
        )

    def test_끝_슬래시는_다른_서비스명이_된다(self):
        self.assertNotEqual(
            poll.keychain_service("/Users/example/.claude-alt"),
            poll.keychain_service("/Users/example/.claude-alt/"),
        )


class WriteAtomicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "cache.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_내용을_그대로_기록한다(self):
        poll.write_atomic(self.path, '{"a": 1}')

        with open(self.path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), '{"a": 1}')

    def test_소유자만_읽고_쓸_수_있게_0600_으로_만든다(self):
        poll.write_atomic(self.path, "payload")

        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        self.assertEqual(mode, 0o600)

    def test_기존_파일을_덮어쓴다(self):
        poll.write_atomic(self.path, "old")
        poll.write_atomic(self.path, "new")

        with open(self.path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "new")

    def test_부분_기록_임시파일을_남기지_않는다(self):
        poll.write_atomic(self.path, "payload")

        self.assertEqual(os.listdir(self.tmp.name), ["cache.json"])


class LoadCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_캐시_파일이_없으면_None(self):
        missing = os.path.join(self.tmp.name, "usage-windows.json")

        self.assertIsNone(cc_usage_render.load_cache(missing))

    def test_캐시_파일을_읽어_dict_로_돌려준다(self):
        path = os.path.join(self.tmp.name, "usage-windows.json")
        payload = two_account_cache(59.0, 75.0, 1.0, 0.0)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

        self.assertEqual(cc_usage_render.load_cache(path), payload)


class ColorForTests(unittest.TestCase):
    def test_50퍼센트_미만은_초록(self):
        for percent in (0.0, 12.3, 49.9):
            with self.subTest(percent=percent):
                self.assertEqual(cc_usage_render.color_for(percent),
                                 cc_usage_render.GREEN)

    def test_50퍼센트_이상_80퍼센트_미만은_노랑(self):
        for percent in (50.0, 65.5, 79.9):
            with self.subTest(percent=percent):
                self.assertEqual(cc_usage_render.color_for(percent),
                                 cc_usage_render.YELLOW)

    def test_80퍼센트_이상은_빨강(self):
        for percent in (80.0, 95.0, 100.0):
            with self.subTest(percent=percent):
                self.assertEqual(cc_usage_render.color_for(percent),
                                 cc_usage_render.RED)


class StatuslineTests(unittest.TestCase):
    def test_캐시가_없으면_빈_문자열(self):
        self.assertEqual(cc_usage_render.render_statusline(None, now=NOW), "")

    def test_두_계정을_라벨과_퍼센트로_이어_붙인다(self):
        cache = two_account_cache(59.0, 75.0, 1.0, 0.0)

        line = cc_usage_render.render_statusline(cache, now=NOW)

        self.assertEqual(plain(line), "L 59%·75% A 1%·0%")

    def test_퍼센트는_소수점_없이_반올림한다(self):
        cache = two_account_cache(58.6, 75.4, 1.2, 0.4)

        line = cc_usage_render.render_statusline(cache, now=NOW)

        self.assertEqual(plain(line), "L 59%·75% A 1%·0%")

    def test_정확히_반인_사용률은_올려_반올림한다(self):
        cache = two_account_cache(0.5, 2.5, 58.5, 75.5)

        line = cc_usage_render.render_statusline(cache, now=NOW)

        self.assertEqual(plain(line), "L 1%·3% A 59%·76%")

    def test_shows_every_account_in_cache_order_with_short_labels(self):
        cache = make_cache({
            "alt": dict(ok_account({"five_hour": window(10.0), "seven_day": window(20.0)}), short="S"),
            "team": ok_account({"five_hour": window(30.0), "seven_day": window(40.0)}),
            "local": ok_account({"five_hour": window(50.0), "seven_day": window(60.0)}),
        })

        line = cc_usage_render.render_statusline(cache, now=NOW)

        self.assertEqual(plain(line), "S 10%·20% T 30%·40% L 50%·60%")

    def test_실패_계정은_퍼센트_대신_하이픈_하나만_표시한다(self):
        cache = make_cache({
            "local": ok_account({"five_hour": window(59.0),
                                 "seven_day": window(75.0)}),
            "alt": failed_account("not_logged_in"),
        })

        line = cc_usage_render.render_statusline(cache, now=NOW)

        self.assertEqual(plain(line), "L 59%·75% A -")

    def test_갱신이_10분보다_오래되면_앞에_물결을_붙인다(self):
        cache = two_account_cache(59.0, 75.0, 1.0, 0.0,
                                  updated_at=iso(NOW - timedelta(minutes=11)))

        line = cc_usage_render.render_statusline(cache, now=NOW)

        self.assertTrue(plain(line).startswith("~"), plain(line))

    def test_갱신이_10분_안이면_물결을_붙이지_않는다(self):
        cache = two_account_cache(59.0, 75.0, 1.0, 0.0,
                                  updated_at=iso(NOW - timedelta(minutes=5)))

        line = cc_usage_render.render_statusline(cache, now=NOW)

        self.assertFalse(plain(line).startswith("~"), plain(line))

    def test_낡음_기준은_10분이다(self):
        self.assertEqual(cc_usage_render.STALE_AFTER_SEC, 600)

    def test_사용률_구간에_맞는_색을_입힌다(self):
        cache = two_account_cache(90.0, 20.0, 60.0, 0.0)

        line = cc_usage_render.render_statusline(cache, now=NOW)

        self.assertIn(cc_usage_render.RED, line)
        self.assertIn(cc_usage_render.GREEN, line)
        self.assertIn(cc_usage_render.YELLOW, line)


class ReportTests(unittest.TestCase):
    def _full_cache(self, updated_at=None):
        return make_cache({
            "local": ok_account({
                "five_hour": window(59.0, offset_iso(hours=4)),
                "seven_day": window(75.4, offset_iso(days=3)),
                "seven_day_opus": window(12.3, offset_iso(days=3)),
            }),
            "alt": ok_account({"five_hour": window(1.0)}),
        }, updated_at=updated_at)

    def test_캐시가_없으면_폴러_실행_안내를_준다(self):
        text = plain(cc_usage_render.render_report(None, now=NOW))

        self.assertIn("cc-usage-poll.py", text)
        self.assertIn("first", text)

    def test_머리에_갱신_후_경과_초를_표시한다(self):
        cache = self._full_cache(
            updated_at=iso(NOW - timedelta(seconds=90)))

        head = plain(cc_usage_render.render_report(cache, now=NOW)).splitlines()[0]

        self.assertIn("90", head)

    def test_윈도우_이름을_한국어_라벨로_표시한다(self):
        text = plain(cc_usage_render.render_report(self._full_cache(), now=NOW))

        self.assertIn("5-hour", text)
        self.assertIn("Weekly", text)
        self.assertIn("Weekly Opus", text)

    def test_사용률을_소수_첫째자리로_표시한다(self):
        text = plain(cc_usage_render.render_report(self._full_cache(), now=NOW))

        self.assertIn("59.0", text)
        self.assertIn("75.4", text)

    def test_리셋까지_남은_시간을_함께_표시한다(self):
        cache = make_cache({
            "local": ok_account({
                "five_hour": window(59.0, offset_iso(hours=3, minutes=25))}),
        })

        text = plain(cc_usage_render.render_report(cache, now=NOW))

        self.assertIn("resets in 3h 25m", text)

    def test_실패_계정의_사유를_한국어로_표시한다(self):
        cases = {"not_logged_in": "not signed in",
                 "no_credentials": "no credentials",
                 "token_expired": "token expired",
                 "no_window_data": "no window data"}

        for error, korean in cases.items():
            with self.subTest(error=error):
                cache = make_cache({"alt": failed_account(error)})

                text = plain(cc_usage_render.render_report(cache, now=NOW))

                self.assertIn(korean, text)

    def test_한_계정이_실패해도_다른_계정_결과를_보여준다(self):
        cache = make_cache({
            "local": ok_account({"five_hour": window(59.0)}),
            "alt": failed_account("not_logged_in"),
        })

        text = plain(cc_usage_render.render_report(cache, now=NOW))

        self.assertIn("59.0", text)
        self.assertIn("not signed in", text)


class HumanizeRemainingTests(unittest.TestCase):
    def test_1일_이상은_일과_시간으로_표기한다(self):
        self.assertEqual(
            cc_usage_render.humanize_remaining(offset_iso(days=2, hours=3), NOW),
            "2d 3h")

    def test_1시간_이상_1일_미만은_시간과_분으로_표기한다(self):
        self.assertEqual(
            cc_usage_render.humanize_remaining(
                offset_iso(hours=3, minutes=25), NOW),
            "3h 25m")

    def test_1시간_미만은_분으로만_표기한다(self):
        self.assertEqual(
            cc_usage_render.humanize_remaining(offset_iso(minutes=42), NOW),
            "42m")

    def test_이미_지난_시각은_곧_리셋(self):
        self.assertEqual(
            cc_usage_render.humanize_remaining(offset_iso(minutes=-5), NOW),
            "now")

    def test_파싱_불가한_값은_하이픈(self):
        for raw in (None, "", "not-a-date", 12345, {}):
            with self.subTest(raw=raw):
                self.assertEqual(cc_usage_render.humanize_remaining(raw, NOW),
                                 "-")


class LoadPreviousTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_cache_path = poll.CACHE_PATH
        poll.CACHE_PATH = os.path.join(self.tmp.name, "usage-windows.json")

    def tearDown(self):
        poll.CACHE_PATH = self.original_cache_path
        self.tmp.cleanup()

    def test_직전_캐시_파일이_없으면_빈_상태로_시작한다(self):
        self.assertEqual(poll.load_previous(), {})

    def test_직전_캐시_파일이_깨졌으면_빈_상태로_시작한다(self):
        with open(poll.CACHE_PATH, "w", encoding="utf-8") as fh:
            fh.write('{"accounts": {"local":')

        self.assertEqual(poll.load_previous(), {})

    def test_직전_캐시_파일이_멀쩡하면_그_내용을_읽는다(self):
        payload = two_account_cache(59.0, 75.0, 1.0, 0.0)
        with open(poll.CACHE_PATH, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

        self.assertEqual(poll.load_previous(), payload)


class CarryForwardTests(unittest.TestCase):
    def test_직전_윈도우_값이_있으면_성공으로_이어받고_낡음과_사유를_남긴다(self):
        previous = {"ok": True, "windows": {
            "five_hour": window(59.0, "2026-08-06T05:29:59+00:00"),
            "seven_day": window(75.0)}}
        failure = {"ok": False, "error": "URLError"}

        result = poll.carry_forward(previous, failure)

        self.assertTrue(result["ok"])
        self.assertEqual(result["windows"], previous["windows"])
        self.assertTrue(result["stale"])
        self.assertEqual(result["error"], "URLError")

    def test_직전_윈도우_값이_없으면_실패_상태를_그대로_둔다(self):
        failure = {"ok": False, "error": "URLError"}
        previous_without_windows = (
            None,
            {},
            {"ok": False, "error": "not_logged_in"},
            {"ok": True, "windows": {}},
            "junk",
            42,
        )

        for previous in previous_without_windows:
            with self.subTest(previous=previous):
                self.assertEqual(poll.carry_forward(previous, failure), failure)


class StaleStatuslineTests(unittest.TestCase):
    def test_낡은_값을_쓰는_계정이_있으면_앞에_물결을_붙인다(self):
        fresh = iso(NOW)
        cases = {
            "local": make_cache({
                "local": stale_account({"five_hour": window(59.0),
                                        "seven_day": window(75.0)}, "URLError"),
                "alt": ok_account({"five_hour": window(1.0),
                                   "seven_day": window(0.0)}),
            }, updated_at=fresh),
            "alt": make_cache({
                "local": ok_account({"five_hour": window(59.0),
                                     "seven_day": window(75.0)}),
                "alt": stale_account({"five_hour": window(1.0),
                                      "seven_day": window(0.0)}, "URLError"),
            }, updated_at=fresh),
        }

        for account, cache in cases.items():
            with self.subTest(account=account):
                line = plain(cc_usage_render.render_statusline(cache, now=NOW))

                self.assertTrue(line.startswith("~"), line)
                self.assertIn("59%·75%", line)
                self.assertIn("1%·0%", line)


class StaleReportTests(unittest.TestCase):
    def test_낡은_값을_쓰는_계정은_직전_값_표시와_사유를_보여준다(self):
        cache = make_cache({
            "local": stale_account({"five_hour": window(59.0)},
                                   "no_window_data"),
        })

        text = plain(cc_usage_render.render_report(cache, now=NOW))

        self.assertIn("last known value", text)
        self.assertIn("59.0", text)
        self.assertTrue("no window data" in text,
                        text)


class SummarizeTests(unittest.TestCase):
    def test_정상_계정은_5시간_사용률_숫자로_요약한다(self):
        state = make_cache({
            "local": ok_account({"five_hour": window(59.0),
                                 "seven_day": window(75.0)}),
        })

        summary = poll.summarize(state)

        self.assertIn("59", str(summary["local"]))

    def test_실패_계정은_실패_사유_문자열로_요약한다(self):
        state = make_cache({"alt": failed_account("not_logged_in")})

        summary = poll.summarize(state)

        self.assertIn("not_logged_in", str(summary["alt"]))

    def test_낡은_값을_쓰는_계정은_사용률과_함께_사유를_요약에_남긴다(self):
        state = make_cache({
            "local": stale_account({"five_hour": window(59.0),
                                    "seven_day": window(75.0)}, "URLError"),
        })

        summary = poll.summarize(state)

        rendered = str(summary["local"])
        self.assertIn("59", rendered)
        self.assertIn("URLError", rendered)

    def test_5시간_윈도우가_없어도_요약이_예외로_죽지_않는다(self):
        state = make_cache({
            "local": ok_account({"seven_day": window(75.0)}),
            "alt": ok_account({}),
        })

        summary = poll.summarize(state)

        self.assertEqual(set(summary), {"local", "alt"})


def _transcript_aged(directory, age_sec):
    path = os.path.join(directory, "session.jsonl")
    with open(path, "w") as fh:
        fh.write("{}\n")
    stamp = NOW.timestamp() - age_sec
    os.utime(path, (stamp, stamp))
    return path


class SessionIdleTests(unittest.TestCase):
    def test_유휴_기준은_30분이다(self):
        self.assertEqual(cc_usage_render.IDLE_HIDE_SEC, 30 * 60)

    def test_방금_활동한_세션은_유휴가_아니다(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _transcript_aged(tmp, 5)

            self.assertLess(cc_usage_render.session_idle_seconds(path, NOW), 10)
            self.assertFalse(cc_usage_render.is_session_idle(path, NOW))

    def test_30분_초과로_조용하면_유휴로_본다(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _transcript_aged(tmp, cc_usage_render.IDLE_HIDE_SEC + 60)

            self.assertTrue(cc_usage_render.is_session_idle(path, NOW))

    def test_정확히_30분은_아직_유휴가_아니다(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _transcript_aged(tmp, cc_usage_render.IDLE_HIDE_SEC)

            self.assertFalse(cc_usage_render.is_session_idle(path, NOW))

    def test_transcript_경로가_없거나_잘못되면_유휴_판정을_보류한다(self):
        self.assertIsNone(cc_usage_render.session_idle_seconds(None, NOW))
        self.assertIsNone(cc_usage_render.session_idle_seconds("", NOW))
        self.assertIsNone(cc_usage_render.session_idle_seconds("/nonexistent/x.jsonl", NOW))
        self.assertFalse(cc_usage_render.is_session_idle("/nonexistent/x.jsonl", NOW))


class StatuslineComposeTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "cc_statusline", os.path.join(SCRIPT_DIR, "cc_statusline.py"))
        self.statusline = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.statusline)
        self.statusline.usage_segment = lambda: "L 75%·77% A 8%·1%"
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ.pop("CC_PROFILE", None)

    def _payload(self, age_sec):
        return {
            "session_id": "abcd1234",
            "transcript_path": _transcript_aged(self.tmp.name, age_sec),
            "workspace": {"current_dir": "/Users/x/IdeaProjects/my-app"},
            "model": {"display_name": "Opus 5"},
        }

    def test_활동_중이면_사용량을_보여준다(self):
        line = self.statusline.compose(self._payload(30), NOW)

        self.assertIn("L 75%·77%", line)
        self.assertIn("my-app | Opus 5", line)

    def test_30분_넘게_조용하면_사용량을_감춘다(self):
        line = self.statusline.compose(self._payload(cc_usage_render.IDLE_HIDE_SEC + 1), NOW)

        self.assertNotIn("75%", line)
        self.assertIn("my-app | Opus 5", line)

    def test_사용량_파일이_비어도_나머지는_남는다(self):
        self.statusline.usage_segment = lambda: ""

        line = self.statusline.compose(self._payload(10), NOW)

        self.assertEqual(line, "my-app | Opus 5")

    def test_프로필_배지는_유휴여도_남는다(self):
        os.environ["CC_PROFILE"] = "alt"
        self.addCleanup(os.environ.pop, "CC_PROFILE", None)

        line = self.statusline.compose(self._payload(cc_usage_render.IDLE_HIDE_SEC + 1), NOW)

        self.assertIn("[ALT]", plain(line))
        self.assertNotIn("75%", line)



class MainWindowStartTests(unittest.TestCase):
    def run_main(self, argv):
        calls = []
        state = {"updatedAt": "2026-12-17T00:00:00Z", "accounts": {}}
        with unittest.mock.patch.object(poll, "poll", return_value=state), \
                unittest.mock.patch.object(poll, "write_cache"), \
                unittest.mock.patch.object(poll, "LOCK_PATH", os.devnull), \
                unittest.mock.patch.object(poll, "load_accounts", return_value=[]), \
                unittest.mock.patch.object(poll, "start_windows",
                                           side_effect=lambda *args: calls.append(args) or {}), \
                unittest.mock.patch("sys.stdout"):
            self.assertEqual(poll.main(argv), 0)
        return calls

    def test_only_launch_agent_flag_starts_windows(self):
        self.assertEqual(self.run_main([]), [])
        self.assertEqual(len(self.run_main(["--start-windows"])), 1)


class KeychainCredentialsTests(unittest.TestCase):
    def read(self, **run):
        with unittest.mock.patch.object(poll.subprocess, "run", **run):
            return poll.keychain_credentials("synthetic-service")

    def completed(self, code, stdout=""):
        return poll.subprocess.CompletedProcess(["security"], code, stdout=stdout, stderr="")

    def test_returns_parsed_credentials_on_success(self):
        payload = {"claudeAiOauth": {"accessToken": "synthetic-token"}}

        self.assertEqual(self.read(return_value=self.completed(0, json.dumps(payload) + "\n")), payload)

    def test_missing_item_or_unusable_output_means_no_credentials(self):
        for code, stdout in [(44, ""), (0, ""), (0, "\n"), (0, "not json")]:
            with self.subTest(code=code, stdout=stdout):
                self.assertIsNone(self.read(return_value=self.completed(code, stdout)))

    def test_other_exit_codes_raise_keychain_unreadable(self):
        for code in (1, 36, 45, 51, 128, -9):
            with self.subTest(code=code):
                with self.assertRaises(poll.KeychainError) as caught:
                    self.read(return_value=self.completed(code))
                self.assertEqual(str(caught.exception), "keychain_unreadable")

    def test_no_answer_in_time_raises_keychain_timeout(self):
        with self.assertRaises(poll.KeychainError) as caught:
            self.read(side_effect=poll.subprocess.TimeoutExpired(["security"], 1))

        self.assertEqual(str(caught.exception), "keychain_timeout")


class PollKeychainFailureTests(unittest.TestCase):
    CODES = ("keychain_timeout", "keychain_unreadable")
    PREVIOUS = {
        "ok": True,
        "windows": {"five_hour": {"utilization": 41.0, "resets_at": "2099-01-01T05:00:00+00:00"}},
        "scoped": [{"key": "fable", "name": "Fable", "utilization": 52.0,
                    "resets_at": "2099-01-03T22:00:00+00:00"}],
        "loginExpiresAt": "2099-02-01T00:00:00Z",
    }

    def poll_accounts(self, outcomes, previous):
        accounts = [{"label": label, "configDir": "/synthetic/" + label, "command": label, "managed": True}
                    for label in outcomes]
        by_service = {poll.keychain_service(a["configDir"]): outcomes[a["label"]] for a in accounts}

        def credentials(service):
            outcome = by_service[service]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with unittest.mock.patch.object(poll, "load_accounts", return_value=accounts), \
                unittest.mock.patch.object(poll, "keychain_credentials", side_effect=credentials), \
                unittest.mock.patch.object(poll, "fetch_usage",
                                           return_value={"five_hour": {"utilization": 7.0}}):
            return poll.poll(previous)["accounts"]

    def test_keeps_previous_values_and_login_expiry_as_stale(self):
        already_stale = {**self.PREVIOUS, "stale": True, "error": "URLError"}
        for code in self.CODES:
            for before in (self.PREVIOUS, already_stale):
                with self.subTest(code=code, before=before.get("error")):
                    entry = self.poll_accounts({"alt": poll.KeychainError(code)},
                                               make_cache({"alt": before}))["alt"]

                    self.assertEqual(entry, {**self.PREVIOUS, "stale": True, "error": code})

    def test_without_previous_data_reports_the_failure(self):
        for code in self.CODES:
            for previous in (None, make_cache({"other": self.PREVIOUS})):
                with self.subTest(code=code, previous=previous):
                    entry = self.poll_accounts({"alt": poll.KeychainError(code)}, previous)["alt"]

                    self.assertEqual((entry["ok"], entry["error"], entry["loginExpiresAt"]), (False, code, None))

    def test_failure_of_one_account_leaves_the_others_fresh(self):
        healthy = {"claudeAiOauth": {"accessToken": "synthetic-token",
                                     "expiresAt": int((time.time() + 3600) * 1000),
                                     "refreshTokenExpiresAt": 4102444800000}}
        accounts = self.poll_accounts(
            {"first": healthy, "broken": poll.KeychainError("keychain_timeout"), "last": healthy},
            make_cache({label: self.PREVIOUS for label in ("first", "broken", "last")}))

        self.assertEqual(accounts["broken"]["error"], "keychain_timeout")
        for label in ("first", "last"):
            with self.subTest(label=label):
                entry = accounts[label]
                self.assertTrue(entry["ok"])
                self.assertFalse(entry.get("stale"))
                self.assertEqual(entry["windows"], {"five_hour": {"utilization": 7.0}})
                self.assertEqual(entry["loginExpiresAt"], "2100-01-01T00:00:00Z")

    def test_missing_credentials_drop_the_previous_login_expiry(self):
        entry = self.poll_accounts({"alt": None}, make_cache({"alt": self.PREVIOUS}))["alt"]

        self.assertEqual((entry["error"], entry["loginExpiresAt"]), ("no_credentials", None))


class KeychainFailureReportTests(unittest.TestCase):
    def test_shows_human_text_instead_of_the_raw_code(self):
        windows = {"five_hour": window(41.0)}
        for make in (failed_account, lambda error: stale_account(windows, error)):
            signed_out = plain(cc_usage_render.render_report(
                make_cache({"alt": make("no_credentials")}), now=NOW))
            for code in ("keychain_timeout", "keychain_unreadable"):
                with self.subTest(code=code, stale=make is not failed_account):
                    text = plain(cc_usage_render.render_report(make_cache({"alt": make(code)}), now=NOW))

                    self.assertNotIn(code, text)
                    self.assertNotEqual(text, signed_out)


FAR_LOGIN_EXPIRY_MS = 4102444800000
FAR_LOGIN_EXPIRY = "2100-01-01T00:00:00Z"
RENEWED_LOGIN_EXPIRY_MS = 4133980800000
RENEWED_LOGIN_EXPIRY = "2101-01-01T00:00:00Z"


def oauth(access, refresh, expires_in, **extra):
    return {"claudeAiOauth": {"accessToken": access, "refreshToken": refresh,
                              "expiresAt": int((time.time() + expires_in) * 1000),
                              "refreshTokenExpiresAt": FAR_LOGIN_EXPIRY_MS, **extra}}


def without_login_expiry(credentials):
    block = {k: v for k, v in credentials["claudeAiOauth"].items() if k != "refreshTokenExpiresAt"}
    return {"claudeAiOauth": block}


class TokenRenewalTestCase(unittest.TestCase):
    PREVIOUS = {"ok": True, "windows": {"five_hour": {"utilization": 41.0}},
                "loginExpiresAt": "2099-02-01T00:00:00Z"}
    FRESH_WINDOWS = {"five_hour": {"utilization": 7.0}}

    def setUp(self):
        self.expired = oauth("old-access", "old-refresh", -60)
        self.renewed = oauth("new-access", "new-refresh", 3600,
                             refreshTokenExpiresAt=RENEWED_LOGIN_EXPIRY_MS)
        self.valid = oauth("valid-access", "valid-refresh", 3600)
        self.keychain = {}
        self.after_cli = {}
        self.cli_outcome = poll.subprocess.CompletedProcess(["claude"], 0, stdout="", stderr="")
        self.cli_calls = []
        self.keychain_reads = 0
        self.fetched_tokens = []
        self.fetch_error = None
        self.written = []
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        fakes = {
            "load_accounts": self.load_accounts,
            "keychain_credentials": self.read_keychain,
            "fetch_usage": self.fetch_usage,
            "run_claude": self.run_claude,
            "write_cache": self.written.append,
            "load_previous": lambda: None,
            "start_windows": lambda *args, **kwargs: {},
        }
        patches = [unittest.mock.patch.object(poll, name, side_effect=fake) for name, fake in fakes.items()]
        self.lock_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.lock_dir.cleanup)
        self.lock_path = os.path.join(self.lock_dir.name, "poll.lock")
        patches += [
            unittest.mock.patch.object(poll, "LOCK_PATH", self.lock_path),
            unittest.mock.patch.object(poll.subprocess, "run", side_effect=AssertionError("real process started")),
            contextlib.redirect_stdout(self.stdout),
            contextlib.redirect_stderr(self.stderr),
        ]
        for patch in patches:
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)

    def load_accounts(self):
        return [{"label": label, "configDir": "/synthetic/" + label, "command": label, "managed": True}
                for label in self.keychain]

    def read_keychain(self, service):
        self.keychain_reads += 1
        label = next(l for l in self.keychain if poll.keychain_service("/synthetic/" + l) == service)
        outcome = self.keychain[label]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def fetch_usage(self, access_token):
        self.fetched_tokens.append(access_token)
        if self.fetch_error is not None:
            raise self.fetch_error
        return self.FRESH_WINDOWS

    def run_claude(self, account, arguments, timeout):
        label = account["label"]
        self.cli_calls.append((label, list(arguments), timeout))
        self.keychain[label] = self.after_cli.get(label, self.keychain[label])
        if isinstance(self.cli_outcome, Exception):
            raise self.cli_outcome
        return self.cli_outcome

    def reset(self, **keychain):
        self.keychain = keychain
        self.after_cli = {}
        self.cli_calls.clear()
        self.written.clear()
        self.fetched_tokens.clear()
        self.keychain_reads = 0
        for stream in (self.stdout, self.stderr):
            stream.seek(0)
            stream.truncate()

    def poll_entries(self, previous=None):
        return poll.poll(previous)["accounts"]

    def log_lines(self):
        return self.stderr.getvalue().splitlines()

    def failed_cli(self, stdout="", stderr=""):
        return poll.subprocess.CompletedProcess(["claude"], 1, stdout=stdout, stderr=stderr)


class PollTokenRenewalTests(TokenRenewalTestCase):
    def test_expired_token_is_renewed_and_usage_fetched_with_the_new_one(self):
        self.reset(alt=self.expired)
        self.after_cli = {"alt": self.renewed}

        entry = self.poll_entries(make_cache({"alt": self.PREVIOUS}))["alt"]

        self.assertEqual(self.cli_calls, [
            ("alt", ["-p", "/usage", "--no-session-persistence", "--setting-sources", "",
                     "--tools", "", "--strict-mcp-config"], 60)])
        self.assertEqual(self.fetched_tokens, ["new-access"])
        self.assertTrue(entry["ok"])
        self.assertFalse(entry.get("stale"))
        self.assertEqual(entry["windows"], self.FRESH_WINDOWS)
        self.assertEqual(entry["loginExpiresAt"], RENEWED_LOGIN_EXPIRY)

    def test_each_expired_account_gets_its_own_attempt_and_log_line(self):
        self.reset(first=self.expired, second=self.expired)
        self.after_cli = {"first": self.renewed, "second": self.renewed}

        self.poll_entries()

        self.assertEqual(sorted(call[0] for call in self.cli_calls), ["first", "second"])
        self.assertEqual(sorted(line.split(" ", 1)[1] for line in self.log_lines()),
                         ["token renewal for first: ok", "token renewal for second: ok"])

    def test_no_attempt_and_no_log_line_when_renewal_is_not_applicable(self):
        cases = {
            "valid token": self.valid,
            "no credentials": None,
            "no oauth block": {},
            "no access token": {"claudeAiOauth": {}},
            "empty access token": oauth("", "old-refresh", -60),
            "login period over": oauth("old-access", "old-refresh", -60,
                                       refreshTokenExpiresAt=int((time.time() - 60) * 1000)),
        }
        for name, credentials in cases.items():
            with self.subTest(name):
                self.reset(alt=credentials)

                self.poll_entries()

                self.assertEqual(self.cli_calls, [])
                self.assertEqual(self.stderr.getvalue(), "")

    def test_unknown_login_expiry_does_not_prevent_the_attempt(self):
        self.reset(alt=without_login_expiry(self.expired))
        self.after_cli = {"alt": self.renewed}

        self.assertTrue(self.poll_entries()["alt"]["ok"])

    def test_token_still_expired_after_one_attempt_keeps_previous_windows_as_stale(self):
        self.reset(alt=self.expired)

        entry = self.poll_entries(make_cache({"alt": self.PREVIOUS}))["alt"]

        self.assertEqual(len(self.cli_calls), 1)
        self.assertEqual((entry["error"], entry["stale"], entry["windows"]),
                         ("token_expired", True, self.PREVIOUS["windows"]))

    def test_failed_attempt_leaves_the_other_accounts_fresh(self):
        outcomes = {
            "cli missing": cc_accounts.AccountError("claude not found"),
            "os error": OSError("exec failed"),
            "timeout": poll.subprocess.TimeoutExpired(["claude"], 60),
            "non-zero exit": self.failed_cli(stderr="boom"),
        }
        for name, outcome in outcomes.items():
            with self.subTest(name):
                self.reset(first=self.valid, broken=self.expired, last=self.valid)
                self.cli_outcome = outcome

                entries = self.poll_entries(make_cache(
                    {label: self.PREVIOUS for label in ("first", "broken", "last")}))

                self.assertEqual(entries["broken"]["error"], "token_expired")
                for label in ("first", "last"):
                    self.assertEqual((entries[label]["windows"], bool(entries[label].get("stale"))),
                                     (self.FRESH_WINDOWS, False))

    def test_keychain_failure_after_renewal_becomes_the_error_and_keeps_known_login_expiry(self):
        for code in ("keychain_timeout", "keychain_unreadable"):
            for previous in (None, make_cache({"alt": self.PREVIOUS})):
                with self.subTest(code=code, previous=previous is not None):
                    self.reset(alt=self.expired)
                    self.after_cli = {"alt": poll.KeychainError(code)}

                    entry = self.poll_entries(previous)["alt"]

                    self.assertEqual((entry["error"], entry["loginExpiresAt"]), (code, FAR_LOGIN_EXPIRY))
                    self.assertEqual(len(self.log_lines()), 1)
                    self.assertIn("token renewal for alt: " + code, self.log_lines()[0])

    def test_log_line_starts_with_an_iso_time(self):
        self.reset(alt=self.expired)
        self.after_cli = {"alt": self.renewed}

        self.poll_entries()

        stamp = self.log_lines()[0].split(" ", 1)[0]
        self.assertRegex(stamp, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")

    def test_failed_attempt_logs_code_and_reason_on_a_single_line(self):
        cases = {
            "cli missing": (cc_accounts.AccountError("claude not found"), ["claude not found"]),
            "os error": (OSError("exec failed"), ["exec failed"]),
            "timeout": (poll.subprocess.TimeoutExpired(["claude"], 60), []),
            "multi-line stderr": (self.failed_cli(stderr="first problem\nsecond problem\r\n"),
                                  ["first problem", "second problem"]),
            "multi-line stdout": (self.failed_cli(stdout="first problem\nsecond problem\n"),
                                  ["first problem", "second problem"]),
        }
        for name, (outcome, reasons) in cases.items():
            with self.subTest(name):
                self.reset(alt=self.expired)
                self.cli_outcome = outcome

                self.poll_entries()

                self.assertEqual(len(self.log_lines()), 1)
                self.assertRegex(self.log_lines()[0], r"^\S+ token renewal for alt: token_expired\W+\w")
                for reason in reasons:
                    self.assertIn(reason, self.log_lines()[0])

    def test_token_values_never_reach_the_log_or_the_result(self):
        formats = {
            "anthropic": ["sk-ant-oat01-SYNTHETIC-old_A", "sk-ant-ort01-SYNTHETIC-old_R",
                          "sk-ant-oat01-SYNTHETIC-new_A", "sk-ant-ort01-SYNTHETIC-new_R"],
            "arbitrary": ["Zq7.oldaccess/81+x==", "Zq7.oldrefresh/82+x==",
                          "Zq7.newaccess/83+x==", "Zq7.newrefresh/84+x=="],
        }
        for format_name, tokens in formats.items():
            echo = "rejected " + " ".join(tokens) + "\nquoted '" + "','".join(tokens) + "'"
            ok = poll.subprocess.CompletedProcess(["claude"], 0, stdout=echo, stderr=echo)
            timeout = poll.subprocess.TimeoutExpired(["claude", echo], 60, output=echo, stderr=echo)
            expired = oauth(tokens[0], tokens[1], -60)
            renewed = oauth(tokens[2], tokens[3], 3600)
            still_expired = oauth(tokens[2], tokens[3], -60)
            cases = {
                "renewed": (ok, renewed, None),
                "exit 0 but still expired": (ok, still_expired, None),
                "stderr": (self.failed_cli(stderr=echo), still_expired, None),
                "stdout": (self.failed_cli(stdout=echo), still_expired, None),
                "account error": (cc_accounts.AccountError(echo), still_expired, None),
                "os error": (OSError(echo), still_expired, None),
                "timeout": (timeout, still_expired, None),
                "usage request": (ok, renewed, urllib.error.URLError(echo)),
            }
            if format_name == "anthropic":
                cases["keychain unreadable afterwards"] = (
                    self.failed_cli(stderr=echo), poll.KeychainError("keychain_timeout"), None)
            for name, (outcome, after, fetch_error) in cases.items():
                with self.subTest(format=format_name, case=name):
                    self.reset(alt=expired)
                    self.after_cli = {"alt": after}
                    self.cli_outcome = outcome
                    self.fetch_error = fetch_error

                    state = poll.poll(None)

                    self.assertEqual(len(self.cli_calls), 1)
                    visible = self.stderr.getvalue() + self.stdout.getvalue() + json.dumps(state)
                    self.assertEqual([t for t in tokens if t in visible], [])


class RefreshCommandTests(TokenRenewalTestCase):
    def test_exits_0_and_writes_the_cache_when_the_token_is_no_longer_expired(self):
        for name, credentials in {"renewed": self.expired, "already valid": self.valid}.items():
            with self.subTest(name):
                self.reset(alt=credentials)
                self.after_cli = {"alt": self.renewed}

                self.assertEqual(poll.main(["--refresh", "alt"]), 0)
                self.assertEqual([state["accounts"]["alt"]["windows"] for state in self.written],
                                 [self.FRESH_WINDOWS])

    def test_exits_1_with_the_reason_and_still_writes_the_cache_when_token_stays_expired(self):
        self.reset(alt=self.expired)
        self.cli_outcome = self.failed_cli(stderr="synthetic reason")

        self.assertEqual(poll.main(["--refresh", "alt"]), 1)
        self.assertIn("synthetic reason", self.stderr.getvalue())
        self.assertEqual([state["accounts"]["alt"]["error"] for state in self.written], ["token_expired"])

    def test_exit_code_ignores_other_accounts_that_stay_expired(self):
        self.reset(alt=self.valid, other=self.expired)

        self.assertEqual(poll.main(["--refresh", "alt"]), 0)

    def test_waits_for_a_running_poll_before_reading_previous_results(self):
        self.reset(alt=self.valid)
        with open(self.lock_path, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with unittest.mock.patch.object(poll.fcntl, "flock", side_effect=lambda lock, mode: fcntl_flock(
                    lock, mode | fcntl.LOCK_NB)):
                with self.assertRaises(BlockingIOError):
                    poll.main([])

        self.assertEqual((self.keychain_reads, self.written), (0, []))

    def test_bad_label_is_rejected_without_polling(self):
        cases = [
            (["--refresh", "nope"], 1),
            (["--refresh"], 64),
            (["--refresh", "--start-windows"], 64),
        ]
        for argv, code in cases:
            with self.subTest(argv=argv):
                self.reset(alt=self.expired)

                self.assertEqual(poll.main(argv), code)
                self.assertEqual((self.keychain_reads, self.cli_calls, self.fetched_tokens, self.written),
                                 (0, [], [], []))


if __name__ == "__main__":
    unittest.main(verbosity=2)
