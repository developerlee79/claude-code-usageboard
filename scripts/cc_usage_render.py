#!/usr/bin/env python3
"""Render usage-windows.json for people: a one-line ANSI statusline and the cclimits report."""
import json
import math
import os
from datetime import datetime, timezone

HOME = os.path.expanduser("~")
CACHE_PATH = os.path.join(HOME, ".claude", "usage-windows.json")
STALE_AFTER_SEC = 600
IDLE_HIDE_SEC = 1800
WARN_PERCENT = 50
DANGER_PERCENT = 80
BAR_WIDTH = 20
WINDOW_NAMES = (("five_hour", "5-hour"), ("seven_day", "Weekly"), ("seven_day_opus", "Weekly Opus"))
ERROR_TEXT = {
    "not_logged_in": "not signed in",
    "no_credentials": "no credentials",
    "token_expired": "token expired (opening a session refreshes it)",
    "keychain_timeout": "keychain did not respond in time",
    "keychain_unreadable": "keychain could not be read",
    "no_window_data": "no window data",
}
GREEN = "\033[38;5;71m"
YELLOW = "\033[38;5;178m"
RED = "\033[38;5;167m"
DIM = "\033[38;5;244m"
RESET = "\033[0m"


def load_cache(path: str = CACHE_PATH) -> dict | None:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def color_for(percent: float) -> str:
    if percent >= DANGER_PERCENT:
        return RED
    if percent >= WARN_PERCENT:
        return YELLOW
    return GREEN


def age_seconds(cache: dict, now: datetime) -> float | None:
    updated = parse_iso(cache.get("updatedAt"))
    return None if updated is None else (now - updated).total_seconds()


def window_percent(account: dict, key: str) -> float | None:
    window = account.get("windows", {}).get(key)
    if not isinstance(window, dict):
        return None
    percent = window.get("utilization")
    return float(percent) if isinstance(percent, (int, float)) else None


def humanize_remaining(resets_at: object, now: datetime) -> str:
    target = parse_iso(resets_at)
    if target is None:
        return "-"
    seconds = (target - now).total_seconds()
    if seconds <= 0:
        return "now"
    hours, remainder = divmod(int(seconds), 3600)
    minutes = remainder // 60
    if hours >= 24:
        days, hours = divmod(hours, 24)
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def format_percent(percent: float) -> str:
    return f"{math.floor(percent + 0.5):d}%"


def short_label(label: str, account: dict) -> str:
    short = account.get("short")
    return short if isinstance(short, str) and short else label[:1].upper()


def account_segment(label: str, account: dict) -> str:
    if not account.get("ok"):
        return f"{DIM}{label} -{RESET}"
    percents = [window_percent(account, key) for key in ("five_hour", "seven_day")]
    if all(percent is None for percent in percents):
        return f"{DIM}{label} -{RESET}"
    parts = [
        f"{DIM}-{RESET}" if percent is None else f"{color_for(percent)}{format_percent(percent)}{RESET}"
        for percent in percents
    ]
    return f"{DIM}{label}{RESET} " + f"{DIM}·{RESET}".join(parts)


def session_idle_seconds(transcript_path: object, now: datetime) -> float | None:
    if not isinstance(transcript_path, str) or not transcript_path:
        return None
    try:
        mtime = os.stat(transcript_path).st_mtime
    except OSError:
        return None
    return now.timestamp() - mtime


def is_session_idle(transcript_path: object, now: datetime, limit_sec: int = IDLE_HIDE_SEC) -> bool:
    idle = session_idle_seconds(transcript_path, now)
    return idle is not None and idle > limit_sec


def render_statusline(cache: dict | None, now: datetime | None = None) -> str:
    if not cache:
        return ""
    now = now or datetime.now(timezone.utc)
    accounts = cache.get("accounts", {})
    segments = [
        account_segment(short_label(label, account), account)
        for label, account in accounts.items()
        if isinstance(account, dict)
    ]
    if not segments:
        return ""
    age = age_seconds(cache, now)
    aged_out = age is not None and age > STALE_AFTER_SEC
    carried = any(account.get("stale") for account in accounts.values() if isinstance(account, dict))
    stale = f"{DIM}~{RESET}" if aged_out or carried else ""
    return stale + f"{DIM} {RESET}".join(segments)


def render_report(cache: dict | None, now: datetime | None = None) -> str:
    if not cache:
        return "No usage cache yet. Run cc-usage-poll.py first.\n"
    now = now or datetime.now(timezone.utc)
    age = age_seconds(cache, now)
    lines = [f"Claude usage (updated {'-' if age is None else f'{int(age)}s ago'})", ""]
    for name, account in cache.get("accounts", {}).items():
        if not isinstance(account, dict):
            continue
        if not account.get("ok"):
            reason = ERROR_TEXT.get(account.get("error", ""), account.get("error", "unknown"))
            lines.extend([f"  {name}  {DIM}{reason}{RESET}", ""])
            continue
        if account.get("stale"):
            reason = ERROR_TEXT.get(account.get("error", ""), account.get("error", "unknown"))
            lines.append(f"  {name}  {DIM}last known value · fetch failed ({reason}){RESET}")
        else:
            lines.append(f"  {name}")
        for window_key, window_name in WINDOW_NAMES:
            window = account.get("windows", {}).get(window_key)
            if not isinstance(window, dict):
                continue
            percent = float(window.get("utilization", 0))
            filled = min(BAR_WIDTH, int(round(percent / (100 / BAR_WIDTH))))
            bar = "#" * filled + "." * (BAR_WIDTH - filled)
            remaining = humanize_remaining(window.get("resets_at"), now)
            lines.append(
                f"    {window_name:12s} {color_for(percent)}{percent:5.1f}%{RESET} "
                f"{DIM}{bar}{RESET}  resets in {remaining}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    print(render_report(load_cache()), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
