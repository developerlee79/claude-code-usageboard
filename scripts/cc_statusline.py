#!/usr/bin/env python3
"""Compose a Claude Code statusline: profile badge, usage segment, folder and model.

The usage segment is hidden once the session has been quiet for 30 minutes, so an idle
session doesn't show old numbers as if they were current. Activity is the transcript mtime.
"""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cc_usage_render import IDLE_HIDE_SEC, is_session_idle, session_idle_seconds

HOME = os.path.expanduser("~")
USAGE_LINE_PATH = os.path.join(HOME, ".claude", "usage-statusline.txt")
RENDER_LOG_PATH = os.path.join(HOME, ".claude", "statusline-render.log")
PROFILE_COLOR = 245
BADGE_FG = 16


def profile_badge(profile: str) -> str | None:
    if not profile:
        return None
    return f"\033[1;48;5;{PROFILE_COLOR};38;5;{BADGE_FG}m [{profile.upper()}] \033[0m"


def read_payload() -> dict:
    try:
        return json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return {}


def usage_segment() -> str:
    try:
        with open(USAGE_LINE_PATH, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def log_render(payload: dict, idle: float | None) -> None:
    session = str(payload.get("session_id", ""))[:8] or "-"
    stamp = int(datetime.now(timezone.utc).timestamp())
    idle_text = "-" if idle is None else f"{idle:.0f}"
    try:
        with open(RENDER_LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {session} {idle_text}\n")
    except OSError:
        pass


def compose(payload: dict, now: datetime) -> str:
    parts = []
    badge = profile_badge(os.environ.get("CC_PROFILE", ""))
    if badge:
        parts.append(badge)
    if not is_session_idle(payload.get("transcript_path"), now, IDLE_HIDE_SEC):
        segment = usage_segment()
        if segment:
            parts.append(segment)
    cwd = payload.get("workspace", {}).get("current_dir") or os.getcwd()
    model = payload.get("model", {}).get("display_name", "")
    parts.append(os.path.basename(cwd) + (f" | {model}" if model else ""))
    return " ".join(parts)


def main() -> int:
    payload = read_payload()
    now = datetime.now(timezone.utc)
    log_render(payload, session_idle_seconds(payload.get("transcript_path"), now))
    print(compose(payload, now))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
