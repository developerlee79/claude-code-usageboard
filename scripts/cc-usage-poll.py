#!/usr/bin/env python3
"""Poll each account's 5-hour and weekly usage and cache it in ~/.claude/usage-windows.json.

Calls GET /api/oauth/usage (the endpoint behind Claude Code's /usage) with each account's
OAuth token, read from that account's keychain item. Accounts come from cc_accounts
(~/.claude/accounts.json). Tokens are never printed.

Expired tokens are renewed by running `claude -p "/usage"`, which makes Claude Code refresh
its own keychain item without a model call. The refresh token is never exchanged here: it is
single-use, so a failed exchange could sign the account out. Accounts that can't be renewed
keep their last known values, marked stale.

Polls run one at a time (LOCK_PATH), so two of them never renew the same token at once and an
older poll never overwrites a newer result.

--refresh <label> polls right away and exits 1 if that account's token is still expired.

With --start-windows (passed only by the LaunchAgent) it also opens 5-hour windows early
for the accounts chosen in Usageboard (cc_window_start), which uses a little usage.
"""
import contextlib
import fcntl
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cc_accounts import KEYCHAIN_SERVICE, AccountError, keychain_config_dir, keychain_service, run_claude
from cc_accounts import load as load_accounts
from cc_usage_render import parse_iso, render_statusline
from cc_window_start import start_windows

HOME = os.path.expanduser("~")
CACHE_PATH = os.path.join(HOME, ".claude", "usage-windows.json")
STATUSLINE_PATH = os.path.join(HOME, ".claude", "usage-statusline.txt")
LOCK_PATH = os.path.join(HOME, ".claude", "usage-poll.lock")
ENDPOINT = "https://api.anthropic.com/api/oauth/usage"
BETA_HEADER = "oauth-2025-04-20"
USER_AGENT = "claude-cli/2.1.223 (external, cli)"
TIMEOUT_SEC = 15
FILE_MODE = 0o600
KEYCHAIN_ITEM_NOT_FOUND = 44
TOKEN_EXPIRED = "token_expired"
RENEW_TIMEOUT_SEC = 60
RENEW_ARGUMENTS = ["-p", "/usage", "--no-session-persistence", "--setting-sources", "",
                   "--tools", "", "--strict-mcp-config"]
REASON_TAIL = 200
TOKEN_PATTERN = re.compile(r"sk-ant-[\w-]+")
USAGE = "usage: cc-usage-poll.py [--start-windows] [--refresh <label>]\n"
WINDOW_KEYS = (
    "five_hour",
    "seven_day",
    "seven_day_opus",
    "seven_day_sonnet",
)


class KeychainError(Exception):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def keychain_credentials(service: str = KEYCHAIN_SERVICE) -> dict | None:
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-w"],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired as exc:
        raise KeychainError("keychain_timeout") from exc
    if result.returncode == KEYCHAIN_ITEM_NOT_FOUND:
        return None
    if result.returncode != 0:
        raise KeychainError("keychain_unreadable")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return None


def oauth_block(credentials: dict | None) -> dict | None:
    if not isinstance(credentials, dict):
        return None
    block = credentials.get("claudeAiOauth")
    return block if isinstance(block, dict) else None


def login_expires_at(credentials: dict | None) -> str | None:
    block = oauth_block(credentials)
    expires_at = block.get("refreshTokenExpiresAt") if block else None
    if not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool):
        return None
    moment = datetime.fromtimestamp(expires_at / 1000, timezone.utc)
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def is_expired(block: dict) -> bool:
    expires_at = block.get("expiresAt")
    if not isinstance(expires_at, (int, float)):
        return False
    return expires_at / 1000 <= datetime.now(timezone.utc).timestamp()


def fetch_usage(access_token: str) -> dict:
    request = urllib.request.Request(
        ENDPOINT,
        headers={
            "Authorization": f"Bearer {access_token}",
            "anthropic-beta": BETA_HEADER,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SEC) as response:
        return json.loads(response.read().decode("utf-8"))


def normalize_window(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    utilization = raw.get("utilization")
    if not isinstance(utilization, (int, float)):
        return None
    window = {"utilization": round(float(utilization), 1)}
    resets_at = raw.get("resets_at")
    if isinstance(resets_at, str):
        window["resets_at"] = resets_at
    return window


def normalize_usage(payload: dict) -> dict:
    windows = {}
    for key in WINDOW_KEYS:
        window = normalize_window(payload.get(key))
        if window is not None:
            windows[key] = window
    return windows


def scoped_limits(payload: dict) -> list[dict]:
    limits = payload.get("limits")
    if not isinstance(limits, list):
        return []
    scoped = []
    for limit in limits:
        if not isinstance(limit, dict) or limit.get("kind") != "weekly_scoped":
            continue
        model = (limit.get("scope") or {}).get("model") if isinstance(limit.get("scope"), dict) else None
        name = model.get("display_name") if isinstance(model, dict) else None
        percent = limit.get("percent")
        if not isinstance(name, str) or not name or not isinstance(percent, (int, float)) or isinstance(percent, bool):
            continue
        scoped.append({"key": limit.get("scope_key") or name.lower(), "name": name,
                       "utilization": float(percent), "resets_at": limit.get("resets_at")})
    return scoped


def account_state(credentials: dict | None) -> dict:
    block = oauth_block(credentials)
    if block is None:
        return {"ok": False, "error": "no_credentials"}
    token = block.get("accessToken")
    if not isinstance(token, str) or not token:
        return {"ok": False, "error": "not_logged_in"}
    if is_expired(block):
        return {"ok": False, "error": TOKEN_EXPIRED}
    try:
        payload = fetch_usage(token)
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"http_{exc.code}"}
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ValueError, OSError) as exc:
        return {"ok": False, "error": type(exc).__name__}
    windows = normalize_usage(payload)
    if not windows:
        return {"ok": False, "error": "no_window_data"}
    return {"ok": True, "windows": windows, "scoped": scoped_limits(payload)}


def is_login_over(credentials: dict | None) -> bool:
    expires_at = parse_iso(login_expires_at(credentials))
    return expires_at is not None and expires_at <= datetime.now(timezone.utc)


def redact(text: str, *credentials: dict | None) -> str:
    for block in filter(None, map(oauth_block, credentials)):
        for key in ("accessToken", "refreshToken"):
            if block.get(key):
                text = text.replace(block[key], "[redacted]")
    return TOKEN_PATTERN.sub("[redacted]", text)


def run_renewal(account: dict) -> str:
    try:
        result = run_claude(account, RENEW_ARGUMENTS, RENEW_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        return f"claude timed out after {RENEW_TIMEOUT_SEC}s"
    except (AccountError, OSError) as error:
        return str(error)
    if result.returncode == 0:
        return ""
    return (result.stderr or result.stdout or "").strip() or f"claude exited with {result.returncode}"


def renew(account: dict, expired: dict) -> tuple[dict, dict | None]:
    output = run_renewal(account)
    try:
        credentials = keychain_credentials(keychain_service(keychain_config_dir(account)))
        state = account_state(credentials)
    except KeychainError as error:
        credentials, state = expired, {"ok": False, "error": str(error)}
    reason = " ".join(redact(output, expired, credentials).split())[-REASON_TAIL:]
    outcome = "ok" if state["ok"] else f"{state['error']} ({reason})" if reason else state["error"]
    sys.stderr.write(f"{now_iso()} token renewal for {account['label']}: {outcome}\n")
    return state, credentials


def check_account(account: dict) -> tuple[dict, dict | None]:
    credentials = keychain_credentials(keychain_service(keychain_config_dir(account)))
    state = account_state(credentials)
    if state.get("error") == TOKEN_EXPIRED and not is_login_over(credentials):
        return renew(account, credentials)
    return state, credentials


def write_atomic(path: str, payload: str) -> None:
    handle, temp_path = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".cc-usage.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.chmod(temp_path, FILE_MODE)
        os.replace(temp_path, path)
    except OSError:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise


def write_cache(state: dict) -> None:
    write_atomic(CACHE_PATH, json.dumps(state, ensure_ascii=False, indent=2))
    write_atomic(STATUSLINE_PATH, render_statusline(state))


def load_previous() -> dict:
    try:
        with open(CACHE_PATH, encoding="utf-8") as fh:
            previous = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    return previous if isinstance(previous, dict) else {}


def carry_forward(previous_account: object, failure: dict) -> dict:
    if not isinstance(previous_account, dict):
        return failure
    windows = previous_account.get("windows")
    if not windows:
        return failure
    return {"ok": True, "stale": True, "error": failure["error"], "windows": windows,
            "scoped": previous_account.get("scoped") or []}


def poll(previous: dict | None = None) -> dict:
    previous_accounts = (previous or {}).get("accounts", {})
    accounts = {}
    for account in load_accounts():
        label = account["label"]
        previous_account = previous_accounts.get(label)
        try:
            state, credentials = check_account(account)
        except KeychainError as error:
            state = {"ok": False, "error": str(error)}
            expires_at = previous_account.get("loginExpiresAt") if isinstance(previous_account, dict) else None
        else:
            expires_at = login_expires_at(credentials)
        entry = state if state["ok"] else carry_forward(previous_account, state)
        short = {"short": account["short"]} if account.get("short") else {}
        accounts[label] = {**entry, "loginExpiresAt": expires_at, **short}
    return {"updatedAt": now_iso(), "accounts": accounts}


@contextlib.contextmanager
def exclusive_poll() -> Iterator[None]:
    with open(LOCK_PATH, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def summarize(state: dict) -> dict:
    summary = {}
    for label, account in state["accounts"].items():
        percent = account.get("windows", {}).get("five_hour", {}).get("utilization")
        if not account.get("ok"):
            summary[label] = account.get("error", "unknown")
        elif account.get("stale"):
            summary[label] = f"{percent} (stale: {account.get('error')})"
        else:
            summary[label] = percent
    return summary


def main(argv: list[str]) -> int:
    refresh_label = None
    if "--refresh" in argv:
        refresh_label = next(iter(argv[argv.index("--refresh") + 1:]), "")
        if not refresh_label or refresh_label.startswith("--"):
            sys.stderr.write(USAGE)
            return 64
        if all(account["label"] != refresh_label for account in load_accounts()):
            sys.stderr.write(f"No account named '{refresh_label}'\n")
            return 1
    with exclusive_poll():
        state = poll(load_previous())
        write_cache(state)
    started = {}
    if "--start-windows" in argv:
        started = start_windows(state["accounts"], load_accounts(), datetime.now().astimezone())
    print(json.dumps({**summarize(state), **({"windowStart": started} if started else {})}, ensure_ascii=False))
    if refresh_label and state["accounts"][refresh_label].get("error") == TOKEN_EXPIRED:
        sys.stderr.write(f"The token for '{refresh_label}' is still expired\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
