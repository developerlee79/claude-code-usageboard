import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Callable

from cc_accounts import DEFAULT_PATHS, Paths, find_claude, keychain_config_dir, read_json, write_json
from cc_usage_render import parse_iso

SETTINGS_FILE = "usageboard-window.json"
STATE_FILE = "usageboard-window-state.json"
SETTINGS_PATH = os.path.join(DEFAULT_PATHS.base, SETTINGS_FILE)
STATE_PATH = os.path.join(DEFAULT_PATHS.base, STATE_FILE)
START_GRACE = timedelta(minutes=15)
SEND_TIMEOUT_SEC = 120
ERROR_TAIL = 200
PROMPT = "Reply with just OK."
DAYS = {"weekdays": range(5), "everyday": range(7)}
TIME_PATTERN = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
COMMAND = ["--model", "haiku", "--no-session-persistence", "--setting-sources", "",
           "--tools", "", "--strict-mcp-config"]


@dataclass(frozen=True)
class Schedule:
    start: time
    days: str
    accounts: tuple[str, ...]

    @classmethod
    def from_dict(cls, data: object) -> "Schedule":
        if not isinstance(data, dict):
            raise ValueError("window settings must be a JSON object")
        match = TIME_PATTERN.fullmatch(str(data.get("startAt")))
        if not match:
            raise ValueError("startAt must be HH:MM")
        days = data.get("days")
        if days not in DAYS:
            raise ValueError(f"days must be one of {', '.join(DAYS)}")
        accounts = data.get("accounts")
        if not isinstance(accounts, list) or not all(isinstance(label, str) for label in accounts):
            raise ValueError("accounts must be a list of labels")
        return cls(time(int(match[1]), int(match[2])), days, tuple(accounts))


def load_schedule(path: str = SETTINGS_PATH) -> Schedule | None:
    data = read_json(path)
    return None if data is None else Schedule.from_dict(data)


def load_sent(path: str = STATE_PATH) -> dict:
    sent = read_json(path)
    return sent if isinstance(sent, dict) else {}


def is_idle(account_usage: object, now: datetime) -> bool:
    if not isinstance(account_usage, dict) or not account_usage.get("ok"):
        return False
    resets_at = parse_iso(account_usage.get("windows", {}).get("five_hour", {}).get("resets_at"))
    return resets_at is None or resets_at <= now


def due_accounts(schedule: Schedule, usage: dict, sent: dict, now: datetime) -> list[str]:
    start = datetime.combine(now.date(), schedule.start, now.tzinfo)
    if now.weekday() not in DAYS[schedule.days] or not start <= now < start + START_GRACE:
        return []
    today = now.date().isoformat()
    return [
        label for label in schedule.accounts
        if not (sent.get(label, {}).get("date") == today and sent[label].get("ok"))
        and is_idle(usage.get(label), now)
    ]


def failures_on(day: date, sent: dict) -> dict[str, str]:
    return {
        label: entry.get("error") or "unknown error"
        for label, entry in sent.items()
        if isinstance(entry, dict) and entry.get("date") == day.isoformat() and not entry.get("ok")
    }


def start_window(account: dict, paths: Paths = DEFAULT_PATHS,
                 runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> str | None:
    env = {key: value for key, value in os.environ.items() if key != "CLAUDE_CONFIG_DIR"}
    config_dir = keychain_config_dir(account, paths)
    if config_dir:
        env["CLAUDE_CONFIG_DIR"] = config_dir
    try:
        result = runner([find_claude(paths), "-p", PROMPT, *COMMAND], env=env, cwd=tempfile.gettempdir(),
                        capture_output=True, text=True, timeout=SEND_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        return "timed out"
    if result.returncode == 0:
        return None
    return (result.stderr or result.stdout or "").strip()[-ERROR_TAIL:] or f"exit {result.returncode}"


def start_windows(usage: dict, accounts: list[dict], now: datetime,
                  start: Callable[[dict], str | None] = start_window,
                  settings_path: str = SETTINGS_PATH, state_path: str = STATE_PATH) -> dict[str, str | None]:
    schedule = load_schedule(settings_path)
    if schedule is None:
        return {}
    by_label = {account["label"]: account for account in accounts}
    sent = load_sent(state_path)
    due = [label for label in due_accounts(schedule, usage, sent, now) if label in by_label]
    if not due:
        return {}
    results = {label: start(by_label[label]) for label in due}
    today = now.date().isoformat()
    write_json(state_path, {**sent, **{label: {"date": today, "ok": error is None, "error": error}
                                       for label, error in results.items()}})
    return results
