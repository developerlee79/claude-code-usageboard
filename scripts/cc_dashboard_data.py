#!/usr/bin/env python3
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cc_accounts import DEFAULT_PATHS, Paths, claude_json_path, has_credentials, load, read_json
from cc_alerts import WINDOWS, AlertSettings, run_alerts, usage_is_fresh
from cc_usage_render import parse_iso
from cc_window_start import STATE_FILE, failures_on, load_sent

USAGE_PATH = os.path.join(DEFAULT_PATHS.base, "usage-windows.json")
REJECTED_ERROR = "http_401"
MISSING_LOGIN_ERRORS = ("no_credentials", "not_logged_in")


def profile(path: str) -> dict:
    data = read_json(path)
    oauth = data.get("oauthAccount") if isinstance(data, dict) else None
    if not isinstance(oauth, dict):
        return {"loggedIn": False}
    return {
        "loggedIn": True,
        "email": oauth.get("emailAddress"),
        "organization": oauth.get("organizationName"),
    }


def usage(account_state: object) -> dict:
    if not isinstance(account_state, dict):
        return {"ok": False, "stale": False, "error": "no_data", "windows": {}, "scoped": []}
    windows = account_state.get("windows") or {}
    return {
        "ok": bool(account_state.get("ok")),
        "stale": bool(account_state.get("stale")),
        "error": account_state.get("error"),
        "windows": {
            key: {
                "utilization": windows[key].get("utilization"),
                "resetsAt": windows[key].get("resets_at"),
            }
            for key in WINDOWS
            if isinstance(windows.get(key), dict)
        },
        "scoped": [
            {"name": limit["name"], "utilization": limit["utilization"], "resetsAt": limit.get("resets_at")}
            for limit in account_state.get("scoped") or []
            if isinstance(limit, dict) and isinstance(limit.get("name"), str)
            and isinstance(limit.get("utilization"), (int, float))
        ],
    }


def sign_in_state(logged_in: bool, raw_usage: dict, now: datetime | None = None) -> dict:
    if not logged_in or raw_usage.get("error") in MISSING_LOGIN_ERRORS:
        return {"signInNeeded": True, "signInReason": "signed_out"}
    expires = parse_iso(raw_usage.get("loginExpiresAt"))
    if expires is not None and expires <= (now or datetime.now(timezone.utc)):
        return {"signInNeeded": True, "signInReason": "expired"}
    if raw_usage.get("error") == REJECTED_ERROR:
        return {"signInNeeded": True, "signInReason": "rejected"}
    return {"signInNeeded": False, "signInReason": None}


def account_profile(account: dict, paths: Paths, signed_in) -> dict:
    if not signed_in(account, paths):
        return {"loggedIn": False}
    return profile(claude_json_path(account, paths))


def account_entry(account: dict, raw_usage: dict, paths: Paths, signed_in, window_error: str | None = None) -> dict:
    details = account_profile(account, paths, signed_in)
    return {
        "label": account["label"],
        "configDir": account["configDir"],
        "command": account.get("command", account["label"]),
        "managed": bool(account.get("managed")),
        "renamable": bool(account.get("managed") or account.get("renamable")),
        "aliasCommand": account.get("aliasCommand"),
        **details,
        **sign_in_state(details["loggedIn"], raw_usage),
        "usage": usage(raw_usage or None),
        "windowStartError": window_error,
    }


def collect(accounts: list[dict] | None = None, usage_path: str = USAGE_PATH,
            paths: Paths = DEFAULT_PATHS, signed_in=has_credentials) -> dict:
    accounts = load(paths) if accounts is None else accounts
    usage_state = read_json(usage_path)
    usage_accounts = usage_state.get("accounts", {}) if isinstance(usage_state, dict) else {}
    updated_at = usage_state.get("updatedAt") if isinstance(usage_state, dict) else None
    window_errors = failures_on(datetime.now().astimezone().date(), load_sent(os.path.join(paths.base, STATE_FILE)))
    return {
        "usageUpdatedAt": updated_at,
        "usageStale": not usage_is_fresh(updated_at),
        "accounts": [
            account_entry(account, usage_accounts.get(account["label"]) or {}, paths, signed_in,
                          window_errors.get(account["label"]))
            for account in accounts
        ],
    }


def main(argv: list[str]) -> int:
    snapshot = collect()
    if argv[:1] == ["--alerts"]:
        if len(argv) != 2:
            sys.stderr.write("usage: cc_dashboard_data.py [--alerts <settings-json>]\n")
            return 64
        try:
            settings = AlertSettings.from_json(argv[1])
        except ValueError as error:
            sys.stderr.write(f"invalid alert settings: {error}\n")
            return 64
        snapshot["alerts"] = run_alerts(snapshot["accounts"], settings, usage_fresh=not snapshot["usageStale"])
    json.dump(snapshot, sys.stdout, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
