#!/usr/bin/env python3
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

COMMAND_PATTERN = re.compile(r"[a-z][a-z0-9-]{1,23}")
COMMAND_PREFIX = "claude-"
SHARED_ASSETS = (
    "AGENTS.md", "agents", "commands", "docs", "ecc", "hooks", "ide", "marketplace.json",
    "mcp-configs", "plugin.json", "plugins", "projects", "rules", "scripts",
    "session-aliases.json", "session-data", "settings.json", "skills", "the-security-guide.md",
)
LOCAL_LAUNCHER_HEADER = "#!/bin/sh\nunset CLAUDE_CONFIG_DIR CC_PROFILE\n"
KEYCHAIN_SERVICE = "Claude Code-credentials"
KEYCHAIN_TIMEOUT_SEC = 10
LOGOUT_TIMEOUT_SEC = 30
WHENCE_TIMEOUT_SEC = 15


class AccountError(Exception):
    pass


@dataclass(frozen=True)
class Paths:
    home: str

    @property
    def base(self) -> str:
        return os.path.join(self.home, ".claude")

    @property
    def registry(self) -> str:
        return os.path.join(self.base, "accounts.json")

    @property
    def bin_dir(self) -> str:
        return os.path.join(self.home, ".local", "bin")

    @property
    def trash(self) -> str:
        return os.path.join(self.home, ".Trash")

    def config_dir(self, command: str) -> str:
        return os.path.join(self.home, f".claude-{command}")

    def launcher(self, command: str) -> str:
        return os.path.join(self.bin_dir, command)


DEFAULT_PATHS = Paths(os.path.expanduser("~"))


def read_json(path: str) -> object:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def sessions(config_dir: str, alive: Callable[[int], bool] = is_alive) -> list[dict]:
    session_dir = os.path.join(config_dir, "sessions")
    try:
        names = os.listdir(session_dir)
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        if not name.endswith(".json"):
            continue
        data = read_json(os.path.join(session_dir, name))
        if not isinstance(data, dict) or not isinstance(data.get("pid"), int):
            continue
        if alive(data["pid"]):
            found.append(data)
    return found


def default_accounts(paths: Paths) -> list[dict]:
    return [{"label": "local", "configDir": paths.base, "command": "claude", "managed": False}]


def load(paths: Paths = DEFAULT_PATHS) -> list[dict]:
    if not os.path.exists(paths.registry):
        return default_accounts(paths)
    data = read_json(paths.registry)
    accounts = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(accounts, list) or not all(
        isinstance(a, dict) and isinstance(a.get("label"), str) and isinstance(a.get("configDir"), str)
        for a in accounts
    ):
        raise AccountError(f"{paths.registry} is malformed")
    return accounts


def write_json(path: str, data: object, indent: int | None = None) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    handle, temp_path = tempfile.mkstemp(dir=directory, prefix=f".{os.path.basename(path)}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=indent)
        os.replace(temp_path, path)
    except BaseException:
        os.unlink(temp_path)
        raise


def save(accounts: list[dict], paths: Paths) -> None:
    write_json(paths.registry, {"accounts": accounts}, indent=2)


def claude_json_path(account: dict, paths: Paths = DEFAULT_PATHS) -> str:
    if account["configDir"] == paths.base:
        return os.path.join(paths.home, ".claude.json")
    return os.path.join(account["configDir"], ".claude.json")


def keychain_config_dir(account: dict, paths: Paths = DEFAULT_PATHS) -> str | None:
    return None if account["configDir"] == paths.base else account["configDir"]


def keychain_service(config_dir: str | None = None) -> str:
    if not config_dir:
        return KEYCHAIN_SERVICE
    digest = hashlib.sha256(config_dir.encode("utf-8")).hexdigest()[:8]
    return f"{KEYCHAIN_SERVICE}-{digest}"


def has_credentials(account: dict, paths: Paths = DEFAULT_PATHS) -> bool:
    result = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", keychain_service(keychain_config_dir(account, paths))],
        capture_output=True, timeout=KEYCHAIN_TIMEOUT_SEC,
    )
    return result.returncode == 0


def command_exists(command: str) -> bool:
    result = subprocess.run(
        ["/bin/zsh", "-ic", 'whence -w -- "$1"', "zsh", command],
        capture_output=True, text=True, timeout=WHENCE_TIMEOUT_SEC,
    )
    return result.returncode == 0


def find_claude(paths: Paths) -> str:
    candidate = os.path.join(paths.bin_dir, "claude")
    if os.access(candidate, os.X_OK):
        return candidate
    found = shutil.which("claude")
    if not found:
        raise AccountError("claude CLI not found")
    return found


def run_claude(account: dict, arguments: list[str], timeout: float, paths: Paths = DEFAULT_PATHS,
               run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if key != "CLAUDE_CONFIG_DIR"}
    config_dir = keychain_config_dir(account, paths)
    if config_dir:
        env["CLAUDE_CONFIG_DIR"] = config_dir
    return run([find_claude(paths), *arguments], env=env, cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL,
               capture_output=True, text=True, timeout=timeout)


def config_line(config_dir: str) -> str:
    return f"export CLAUDE_CONFIG_DIR={shlex.quote(config_dir)}\n"


def local_launcher_script(claude: str) -> str:
    return LOCAL_LAUNCHER_HEADER + f'exec {shlex.quote(claude)} "$@"\n'


def owns_local_launcher(launcher: str) -> bool:
    with open(launcher, "rb") as fh:
        return fh.read().startswith(LOCAL_LAUNCHER_HEADER.encode())


def default_account(accounts: list[dict], paths: Paths) -> dict:
    account = next((a for a in accounts if a["configDir"] == paths.base), None)
    if account is None:
        raise AccountError("The default account is missing from the registry")
    alias = account.get("aliasCommand")
    if alias is not None and not is_valid_name(alias):
        raise AccountError("The default account's alias in the registry is invalid; refusing to touch it")
    return account


def set_local_alias(command: str, paths: Paths = DEFAULT_PATHS,
                    exists: Callable[[str], bool] = command_exists, claude: str | None = None) -> dict:
    accounts = load(paths)
    account = default_account(accounts, paths)
    current = account.get("aliasCommand")
    if command == current:
        return account
    check_new_command(command, accounts, paths, exists, owner=account["label"])
    launcher = paths.launcher(command)
    updated = {**account, "aliasCommand": command}
    try:
        os.makedirs(paths.bin_dir, exist_ok=True)
        with open(launcher, "w", encoding="utf-8") as fh:
            fh.write(local_launcher_script(claude or find_claude(paths)))
        os.chmod(launcher, 0o755)
        save([updated if a is account else a for a in accounts], paths)
    except BaseException:
        if os.path.lexists(launcher):
            os.remove(launcher)
        raise
    if current:
        remove_local_launcher(paths.launcher(current))
    return updated


def remove_local_launcher(launcher: str) -> str | None:
    if not os.path.isfile(launcher):
        return None
    if not owns_local_launcher(launcher):
        return f"left {launcher} untouched: it isn't a default-account alias"
    os.remove(launcher)
    return None


def clear_local_alias(paths: Paths = DEFAULT_PATHS) -> dict:
    accounts = load(paths)
    account = default_account(accounts, paths)
    current = account.get("aliasCommand")
    if not current:
        return {"cleared": None, "warnings": []}
    updated = {key: value for key, value in account.items() if key != "aliasCommand"}
    save([updated if a is account else a for a in accounts], paths)
    warning = remove_local_launcher(paths.launcher(current))
    return {"cleared": current, "warnings": [warning] if warning else []}


def launcher_script(config_dir: str, command: str, claude: str) -> str:
    return (
        "#!/bin/sh\n"
        + config_line(config_dir)
        + f"export CC_PROFILE={shlex.quote(command)}\n"
        + f'exec {shlex.quote(claude)} "$@"\n'
    )


def add(command: str, paths: Paths = DEFAULT_PATHS,
        exists: Callable[[str], bool] = command_exists, claude: str | None = None) -> dict:
    accounts = load(paths)
    check_new_command(command, accounts, paths, exists)
    profile = profile_for(command)
    config_dir = paths.config_dir(profile)
    launcher = paths.launcher(command)
    if os.path.lexists(config_dir):
        raise AccountError(f"{config_dir} already exists")
    claude_bin = claude or find_claude(paths)
    account = {"label": command, "configDir": config_dir, "command": command, "profile": profile, "managed": True}
    try:
        create_profile(config_dir, launcher, command, claude_bin, paths)
        save(accounts + [account], paths)
    except BaseException:
        if os.path.isdir(config_dir):
            shutil.rmtree(config_dir)
        if os.path.lexists(launcher):
            os.remove(launcher)
        raise
    return account


def create_profile(config_dir: str, launcher: str, command: str, claude: str, paths: Paths) -> None:
    os.makedirs(config_dir)
    for asset in SHARED_ASSETS:
        source = os.path.join(paths.base, asset)
        if os.path.lexists(source):
            os.symlink(source, os.path.join(config_dir, asset))
    os.makedirs(paths.bin_dir, exist_ok=True)
    with open(launcher, "w", encoding="utf-8") as fh:
        fh.write(launcher_script(config_dir, command, claude))
    os.chmod(launcher, 0o755)


def logout(account: dict, paths: Paths, run: Callable[..., subprocess.CompletedProcess],
           signed_in: Callable[[dict, Paths], bool]) -> None:
    env = {**os.environ, "CLAUDE_CONFIG_DIR": account["configDir"]}
    result = run([find_claude(paths), "auth", "logout"], env=env, capture_output=True, text=True,
                 timeout=LOGOUT_TIMEOUT_SEC)
    if signed_in(account, paths):
        detail = (result.stderr or result.stdout or "").strip()[-200:]
        raise AccountError(f"Couldn't sign '{account['label']}' out ({detail or f'exit {result.returncode}'}); nothing was removed")


def is_valid_name(value: object) -> bool:
    return isinstance(value, str) and COMMAND_PATTERN.fullmatch(value) is not None


def profile_for(command: str) -> str:
    stripped = command.removeprefix(COMMAND_PREFIX)
    return stripped if is_valid_name(stripped) else command


def managed_account(accounts: list[dict], label: str, paths: Paths, allow_renamable: bool = False) -> dict:
    account = next((a for a in accounts if a["label"] == label), None)
    if account is None:
        raise AccountError(f"No account named '{label}'")
    if not (account.get("managed") or (allow_renamable and account.get("renamable"))):
        raise AccountError(f"'{label}' was not added from the dashboard, so it can't be changed here")
    command = account.get("command")
    profile = account.get("profile", command)
    if not is_valid_name(command) or not is_valid_name(profile) or account["configDir"] != paths.config_dir(profile):
        raise AccountError(f"The registry entry for '{label}' doesn't match a dashboard-created account; refusing to touch it")
    return account


def check_new_command(command: str, accounts: list[dict], paths: Paths,
                      exists: Callable[[str], bool], owner: str | None = None) -> None:
    if not is_valid_name(command):
        raise AccountError("Command must be 2-24 characters: lowercase letters, digits or '-', starting with a letter")
    if any(command in (a["label"], a.get("command"), a.get("aliasCommand")) for a in accounts if a["label"] != owner):
        raise AccountError(f"'{command}' is already an account")
    if os.path.lexists(paths.launcher(command)) or exists(command):
        raise AccountError(f"'{command}' is already a command on this Mac")


def rename_command(label: str, command: str, paths: Paths = DEFAULT_PATHS,
                   exists: Callable[[str], bool] = command_exists, claude: str | None = None) -> dict:
    accounts = load(paths)
    account = managed_account(accounts, label, paths, allow_renamable=True)
    if command == account["command"]:
        return account
    check_new_command(command, accounts, paths, exists, owner=label)
    old_launcher = paths.launcher(account["command"])
    new_launcher = paths.launcher(command)
    updated = {**account, "command": command, "profile": account.get("profile", account["command"])}
    try:
        os.makedirs(paths.bin_dir, exist_ok=True)
        with open(new_launcher, "w", encoding="utf-8") as fh:
            fh.write(launcher_script(account["configDir"], command, claude or find_claude(paths)))
        os.chmod(new_launcher, 0o755)
        save([updated if a["label"] == label else a for a in accounts], paths)
    except BaseException:
        if os.path.lexists(new_launcher):
            os.remove(new_launcher)
        raise
    if os.path.isfile(old_launcher) and owns_launcher(old_launcher, account["configDir"]):
        os.remove(old_launcher)
    return updated


def owns_launcher(launcher: str, config_dir: str) -> bool:
    with open(launcher, "rb") as fh:
        return config_line(config_dir).encode() in fh.read()


def remove(label: str, paths: Paths = DEFAULT_PATHS, alive: Callable[[int], bool] = is_alive,
           run: Callable[..., subprocess.CompletedProcess] = subprocess.run, now: datetime | None = None,
           signed_in: Callable[[dict, Paths], bool] = has_credentials) -> dict:
    accounts = load(paths)
    account = managed_account(accounts, label, paths)
    live = sessions(account["configDir"], alive)
    if live:
        raise AccountError(f"'{label}' has {len(live)} running session(s); quit them first")

    logout(account, paths, run, signed_in)
    warnings = []
    launcher = paths.launcher(account["command"])
    if os.path.isfile(launcher):
        if owns_launcher(launcher, account["configDir"]):
            os.remove(launcher)
        else:
            warnings.append(f"left {launcher} untouched: it does not point at {account['configDir']}")
    if os.path.isdir(account["configDir"]):
        stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
        os.makedirs(paths.trash, exist_ok=True)
        shutil.move(account["configDir"],
                    os.path.join(paths.trash, f"{os.path.basename(account['configDir'])}-{stamp}"))
    save([a for a in accounts if a["label"] != label], paths)
    return {"removed": label, "warnings": warnings}


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["list"]:
            result: object = load()
        elif len(argv) == 2 and argv[0] == "add":
            result = add(argv[1])
        elif len(argv) == 2 and argv[0] == "remove":
            result = remove(argv[1])
        elif len(argv) == 3 and argv[0] == "rename":
            result = rename_command(argv[1], argv[2])
        elif len(argv) == 2 and argv[0] == "set-alias":
            result = set_local_alias(argv[1])
        elif argv == ["clear-alias"]:
            result = clear_local_alias()
        else:
            sys.stderr.write("usage: cc_accounts.py list | add <command> | remove <label> | "
                             "rename <label> <command> | set-alias <command> | clear-alias\n")
            return 64
    except (AccountError, OSError, subprocess.SubprocessError) as error:
        sys.stderr.write(f"{error}\n")
        return 1
    json.dump(result, sys.stdout, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
