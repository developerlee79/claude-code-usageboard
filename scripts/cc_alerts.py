import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone

from cc_accounts import DEFAULT_PATHS, read_json, write_json
from cc_usage_render import parse_iso

STATE_PATH = os.path.join(DEFAULT_PATHS.base, "usageboard-alerts.json")
WINDOWS = ("five_hour", "seven_day")
FULL = 100.0
DEFAULT_THRESHOLD = 20
USAGE_MAX_AGE_SEC = 600


@dataclass(frozen=True)
class AlertSettings:
    low: bool = True
    threshold: int = DEFAULT_THRESHOLD
    reached: bool = True
    back: bool = True
    signed_out: bool = True

    @classmethod
    def from_json(cls, raw: str) -> "AlertSettings":
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("alert settings must be a JSON object")
        threshold = data.get("threshold", DEFAULT_THRESHOLD)
        if not isinstance(threshold, int) or isinstance(threshold, bool) or not 1 <= threshold <= 99:
            raise ValueError("threshold must be an integer between 1 and 99")
        return cls(
            low=bool(data.get("low", True)),
            threshold=threshold,
            reached=bool(data.get("reached", True)),
            back=bool(data.get("back", True)),
            signed_out=bool(data.get("signedOut", True)),
        )


def usage_is_fresh(updated_at: object, now: datetime | None = None) -> bool:
    updated = parse_iso(updated_at)
    if updated is None:
        return False
    age = ((now or datetime.now(timezone.utc)) - updated).total_seconds()
    return age <= USAGE_MAX_AGE_SEC


def event(label: str, kind: str, window: str | None = None, usage_window: dict | None = None) -> dict:
    payload = {"label": label, "kind": kind}
    if window is not None:
        payload.update({"window": window, "percent": usage_window.get("utilization"),
                        "resetsAt": usage_window.get("resetsAt")})
    return payload


def evaluate_window(label: str, window: str, prior: dict | None, usage_window: dict,
                    settings: AlertSettings) -> tuple[list[dict], dict]:
    percent = usage_window["utilization"]
    is_full = percent >= FULL
    is_low = FULL - percent <= settings.threshold
    if prior is None:
        return [], {"low": is_low, "reached": is_full}
    low_sent = bool(prior.get("low"))
    reached_sent = bool(prior.get("reached"))
    events = []
    if reached_sent and not is_full:
        if settings.back:
            events.append(event(label, "back", window, usage_window))
        reached_sent = False
    if is_full and not reached_sent:
        if settings.reached:
            events.append(event(label, "reached", window, usage_window))
        low_sent = reached_sent = True
    elif is_low and not low_sent:
        if settings.low:
            events.append(event(label, "low", window, usage_window))
        low_sent = True
    elif not is_low:
        low_sent = False
    return events, {"low": low_sent, "reached": reached_sent}


def evaluate(accounts: list[dict], state: dict, settings: AlertSettings,
             usage_fresh: bool = True) -> tuple[list[dict], dict]:
    events = []
    new_state = {}
    for account in accounts:
        label = account["label"]
        previous = state.get(label) if isinstance(state.get(label), dict) else {}
        signed_in = bool(account.get("loggedIn")) and not account.get("signInNeeded")
        entry: dict = {"signedIn": signed_in}
        new_state[label] = entry
        if previous.get("signedIn") and not signed_in and settings.signed_out:
            events.append({**event(label, "signed_out"), "reason": account.get("signInReason") or "signed_out"})
        if not signed_in:
            continue
        usage = account.get("usage") or {}
        trusted = usage_fresh and usage.get("ok") and not usage.get("stale")
        windows = usage.get("windows") or {}
        for window in WINDOWS:
            prior = previous.get(window) if isinstance(previous.get(window), dict) else None
            usage_window = windows.get(window) or {}
            if not trusted or not isinstance(usage_window.get("utilization"), (int, float)):
                if prior is not None:
                    entry[window] = prior
                continue
            window_events, entry[window] = evaluate_window(label, window, prior, usage_window, settings)
            events.extend(window_events)
    return events, new_state


def save_state(state: dict, path: str) -> None:
    write_json(path, state)


def run_alerts(accounts: list[dict], settings: AlertSettings, path: str = STATE_PATH,
               usage_fresh: bool = True) -> list[dict]:
    stored = read_json(path)
    state = stored if isinstance(stored, dict) else {}
    events, new_state = evaluate(accounts, state, settings, usage_fresh)
    if new_state != state:
        save_state(new_state, path)
    return events
