import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cc_accounts as acc


def completed(code: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=code, stdout="", stderr=stderr)


class AccountsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = acc.Paths(self.tmp.name)
        os.makedirs(os.path.join(self.paths.base, "rules"))
        with open(os.path.join(self.paths.base, "settings.json"), "w") as fh:
            fh.write("{}")
        self.claude = os.path.join(self.tmp.name, "bin", "claude")
        self.logout_calls = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def add(self, command: str = "claude-team", exists=lambda c: False) -> dict:
        return acc.add(command, self.paths, exists=exists, claude=self.claude)

    def fake_run(self, code: int = 0):
        def run(args, **kwargs):
            self.logout_calls.append((args, kwargs["env"]["CLAUDE_CONFIG_DIR"]))
            return completed(code, "boom" if code else "")
        return run

    def write_registry(self, accounts: list[dict]) -> None:
        with open(self.paths.registry, "w") as fh:
            json.dump({"accounts": accounts}, fh)

    def add_renamable(self) -> None:
        self.write_registry(acc.default_accounts(self.paths) + [
            {"label": "alt", "configDir": os.path.join(self.tmp.name, ".claude-alt"), "command": "alt",
             "profile": "alt", "managed": False, "renamable": True},
        ])

    def registry(self) -> list[dict]:
        with open(self.paths.registry) as fh:
            return json.load(fh)["accounts"]


class LoadTests(AccountsTestCase):
    def test_defaults_to_local_when_registry_missing(self) -> None:
        labels = [a["label"] for a in acc.load(self.paths)]

        self.assertEqual(labels, ["local"])

    def test_malformed_registry_raises_instead_of_hiding_accounts(self) -> None:
        with open(self.paths.registry, "w") as fh:
            fh.write('{"accounts": [{"label": 1}]}')

        with self.assertRaises(acc.AccountError):
            acc.load(self.paths)

    def test_default_account_uses_home_claude_json_and_default_keychain(self) -> None:
        (local,) = acc.default_accounts(self.paths)
        other = {"label": "alt", "configDir": os.path.join(self.tmp.name, ".claude-alt")}

        self.assertEqual(acc.claude_json_path(local, self.paths), os.path.join(self.tmp.name, ".claude.json"))
        self.assertIsNone(acc.keychain_config_dir(local, self.paths))
        self.assertEqual(acc.claude_json_path(other, self.paths), os.path.join(other["configDir"], ".claude.json"))
        self.assertEqual(acc.keychain_config_dir(other, self.paths), other["configDir"])


class AddTests(AccountsTestCase):
    def test_creates_profile_symlinks_launcher_and_registry_entry(self) -> None:
        account = self.add()

        config = self.paths.config_dir("team")
        self.assertEqual(account, {"label": "claude-team", "configDir": config, "command": "claude-team", "profile": "team", "managed": True})
        self.assertEqual(os.readlink(os.path.join(config, "settings.json")), os.path.join(self.paths.base, "settings.json"))
        self.assertTrue(os.path.islink(os.path.join(config, "rules")))
        self.assertFalse(os.path.lexists(os.path.join(config, "skills")))
        launcher = self.paths.launcher("claude-team")
        self.assertTrue(os.access(launcher, os.X_OK))
        with open(launcher) as fh:
            script = fh.read()
        self.assertIn(acc.config_line(config), script)
        self.assertIn(f'exec {shlex.quote(self.claude)} "$@"', script)
        self.assertEqual([a["label"] for a in self.registry()], ["local", "claude-team"])

    def test_launcher_quotes_paths_with_shell_metacharacters(self) -> None:
        script = acc.launcher_script('/tmp/a "b" $HOME `x`', "claude-team", "/bin/cl aude")

        result = subprocess.run(["/bin/sh", "-c", script.replace("exec", "echo") + 'echo "$CLAUDE_CONFIG_DIR"', "sh"],
                                capture_output=True, text=True)

        self.assertEqual(result.stdout.splitlines(), ["/bin/cl aude", '/tmp/a "b" $HOME `x`'])

    def test_failed_creation_rolls_back_profile_and_launcher(self) -> None:
        os.makedirs(os.path.dirname(self.paths.bin_dir), exist_ok=True)
        with open(self.paths.bin_dir, "w") as fh:
            fh.write("not a directory")

        with self.assertRaises(OSError):
            self.add()
        self.assertFalse(os.path.exists(self.paths.config_dir("team")))
        self.assertFalse(os.path.exists(self.paths.registry))

    def test_profile_folder_drops_the_claude_prefix(self) -> None:
        cases = [("claude-side", ".claude-side", "side"), ("ccq", ".claude-ccq", "ccq"), ("claude-q", ".claude-claude-q", "claude-q")]
        for command, folder, profile in cases:
            with self.subTest(command=command):
                account = self.add(command)

                self.assertEqual(account["configDir"], os.path.join(self.tmp.name, folder))
                self.assertEqual(account["profile"], profile)

    def test_prefixed_command_cannot_reuse_an_existing_folder(self) -> None:
        os.makedirs(os.path.join(self.tmp.name, ".claude-alt"))

        with self.assertRaises(acc.AccountError):
            self.add("claude-alt")

    def test_rejects_invalid_command_names(self) -> None:
        for bad in ["X", "1abc", "has space", "semi;colon", "a" * 25, "-x"]:
            with self.subTest(bad=bad), self.assertRaises(acc.AccountError):
                self.add(bad)

    def test_rejects_existing_account_label_or_command(self) -> None:
        self.add_renamable()
        for taken in ["alt", "local", "claude"]:
            with self.subTest(taken=taken), self.assertRaises(acc.AccountError):
                self.add(taken)

    def test_rejects_command_that_already_exists_on_the_mac(self) -> None:
        with self.assertRaises(acc.AccountError):
            self.add("git", exists=lambda c: c == "git")
        self.assertFalse(os.path.exists(self.paths.config_dir("git")))

    def test_rejects_when_profile_dir_already_exists(self) -> None:
        os.makedirs(self.paths.config_dir("team"))

        with self.assertRaises(acc.AccountError):
            self.add()
        self.assertFalse(os.path.exists(self.paths.registry))


class RemoveTests(AccountsTestCase):
    def remove(self, label: str = "claude-team", alive=lambda pid: False, code: int = 0, still_signed_in: bool = False) -> dict:
        return acc.remove(label, self.paths, alive=alive, run=self.fake_run(code), now=datetime(2026, 1, 2, 3, 4, 5),
                          signed_in=lambda account, paths: still_signed_in)

    def test_refuses_tampered_entries_and_never_touches_main_config(self) -> None:
        tampered = [
            {"label": "local", "configDir": self.paths.base, "command": "claude", "managed": True},
            {"label": "trav", "configDir": self.paths.config_dir("x"), "command": "../../victim", "managed": True},
            {"label": "nul", "configDir": self.paths.config_dir("x"), "command": None, "managed": True},
            {"label": "moved", "configDir": os.path.join(self.tmp.name, "elsewhere"), "command": "moved", "managed": True},
        ]
        self.write_registry(tampered)
        for entry in tampered:
            with self.subTest(label=entry["label"]), self.assertRaises(acc.AccountError):
                self.remove(entry["label"])
        self.assertTrue(os.path.exists(os.path.join(self.paths.base, "settings.json")))
        self.assertEqual(self.logout_calls, [])

    def test_prefix_named_account_does_not_delete_longer_names_launcher(self) -> None:
        self.add("claude-team")
        self.add("claude-team2")
        with open(self.paths.launcher("claude-team2")) as fh:
            longer_script = fh.read()
        with open(self.paths.launcher("claude-team"), "w") as fh:
            fh.write(longer_script)

        result = self.remove("claude-team")

        self.assertTrue(os.path.exists(self.paths.launcher("claude-team")))
        self.assertIn("untouched", result["warnings"][0])

    def test_non_utf8_launcher_is_left_alone_without_crashing(self) -> None:
        self.add()
        with open(self.paths.launcher("claude-team"), "wb") as fh:
            fh.write(b"\xff\xfe\x00binary")

        result = self.remove()

        self.assertIn("untouched", result["warnings"][0])

    def test_nonzero_logout_exit_is_fine_when_credentials_are_gone(self) -> None:
        self.add()

        result = self.remove(code=1)

        self.assertEqual(result, {"removed": "claude-team", "warnings": []})

    def test_logs_out_deletes_launcher_trashes_profile_and_drops_entry(self) -> None:
        self.add()
        config = self.paths.config_dir("team")

        result = self.remove()

        self.assertEqual(result, {"removed": "claude-team", "warnings": []})
        self.assertEqual(self.logout_calls[0][1], config)
        self.assertEqual(self.logout_calls[0][0][1:], ["auth", "logout"])
        self.assertFalse(os.path.exists(self.paths.launcher("claude-team")))
        self.assertFalse(os.path.exists(config))
        self.assertTrue(os.path.isdir(os.path.join(self.paths.trash, ".claude-team-20260102-030405")))
        self.assertEqual([a["label"] for a in self.registry()], ["local"])
        self.assertTrue(os.path.exists(os.path.join(self.paths.base, "settings.json")))

    def test_refuses_accounts_not_added_from_dashboard(self) -> None:
        self.add_renamable()
        for label in ["local", "alt"]:
            with self.subTest(label=label), self.assertRaises(acc.AccountError):
                self.remove(label)
        self.assertEqual(self.logout_calls, [])

    def test_refuses_while_sessions_are_running(self) -> None:
        self.add()
        session_dir = os.path.join(self.paths.config_dir("team"), "sessions")
        os.makedirs(session_dir)
        with open(os.path.join(session_dir, "42.json"), "w") as fh:
            json.dump({"pid": 42, "status": "busy"}, fh)

        with self.assertRaises(acc.AccountError):
            self.remove(alive=lambda pid: pid == 42)
        self.assertTrue(os.path.isdir(self.paths.config_dir("team")))
        self.assertEqual(self.logout_calls, [])

    def test_credentials_left_after_logout_abort_before_anything_is_removed(self) -> None:
        self.add()

        with self.assertRaises(acc.AccountError) as raised:
            self.remove(code=1, still_signed_in=True)
        self.assertIn("boom", str(raised.exception))
        self.assertTrue(os.path.isdir(self.paths.config_dir("team")))
        self.assertTrue(os.path.exists(self.paths.launcher("claude-team")))
        self.assertIn("claude-team", [a["label"] for a in self.registry()])

    def test_keeps_launcher_that_points_elsewhere(self) -> None:
        self.add()
        launcher = self.paths.launcher("claude-team")
        with open(launcher, "w") as fh:
            fh.write("#!/bin/sh\necho someone else\n")

        result = self.remove()

        self.assertTrue(os.path.exists(launcher))
        self.assertIn("untouched", result["warnings"][0])

    def test_unknown_label_raises(self) -> None:
        with self.assertRaises(acc.AccountError):
            self.remove("nope")


class RenameTests(AccountsTestCase):
    def rename(self, label: str = "claude-team", command: str = "claude-side", exists=lambda c: False) -> dict:
        return acc.rename_command(label, command, self.paths, exists=exists, claude=self.claude)

    def test_moves_launcher_keeps_profile_dir_and_updates_registry(self) -> None:
        self.add()
        config = self.paths.config_dir("team")

        updated = self.rename()

        self.assertEqual(updated["command"], "claude-side")
        self.assertEqual(updated["configDir"], config)
        self.assertFalse(os.path.exists(self.paths.launcher("claude-team")))
        with open(self.paths.launcher("claude-side")) as fh:
            script = fh.read()
        self.assertIn(acc.config_line(config), script)
        self.assertIn("CC_PROFILE=claude-side", script)
        self.assertTrue(os.path.isdir(config))
        entry = next(a for a in self.registry() if a["label"] == "claude-team")
        self.assertEqual((entry["command"], entry["profile"]), ("claude-side", "team"))

    def test_renamed_account_can_still_be_removed(self) -> None:
        self.add()
        self.rename()

        result = acc.remove("claude-team", self.paths, alive=lambda pid: False, run=self.fake_run(),
                            signed_in=lambda account, paths: False)

        self.assertEqual(result["warnings"], [])
        self.assertFalse(os.path.exists(self.paths.launcher("claude-side")))
        self.assertFalse(os.path.exists(self.paths.config_dir("team")))

    def test_can_rename_back_to_its_own_label(self) -> None:
        self.add()
        self.rename(command="claude-side")

        self.assertEqual(self.rename(command="claude-team")["command"], "claude-team")

    def test_renamable_account_can_be_renamed_but_not_removed(self) -> None:
        self.add_renamable()
        updated = self.rename("alt", "claude-other")

        self.assertEqual((updated["command"], updated["configDir"]), ("claude-other", os.path.join(self.tmp.name, ".claude-alt")))
        with open(self.paths.launcher("claude-other")) as fh:
            self.assertIn(acc.config_line(os.path.join(self.tmp.name, ".claude-alt")), fh.read())
        with self.assertRaises(acc.AccountError):
            acc.remove("alt", self.paths, alive=lambda pid: False, run=self.fake_run(),
                       signed_in=lambda account, paths: False)
        self.assertEqual(self.logout_calls, [])

    def test_default_claude_command_cannot_be_renamed(self) -> None:
        with self.assertRaises(acc.AccountError):
            self.rename("local", "claude-main")

    def test_rejects_builtin_invalid_taken_and_existing_commands(self) -> None:
        self.add_renamable()
        self.add()
        cases = [
            ("local", "claude-extra", lambda c: False),
            ("claude-team", "Bad Name", lambda c: False),
            ("claude-team", "alt", lambda c: False),
            ("claude-team", "git", lambda c: c == "git"),
        ]
        for label, command, exists in cases:
            with self.subTest(label=label, command=command), self.assertRaises(acc.AccountError):
                self.rename(label, command, exists)
        self.assertTrue(os.path.exists(self.paths.launcher("claude-team")))
        self.assertEqual(next(a for a in self.registry() if a["label"] == "claude-team")["command"], "claude-team")

    def test_failed_registry_save_removes_new_launcher(self) -> None:
        self.add()
        original_save = acc.save

        def failing_save(accounts, paths):
            raise OSError("disk full")
        acc.save = failing_save
        try:
            with self.assertRaises(OSError):
                self.rename()
        finally:
            acc.save = original_save
        self.assertFalse(os.path.exists(self.paths.launcher("claude-side")))
        self.assertTrue(os.path.exists(self.paths.launcher("claude-team")))


class LocalAliasTests(AccountsTestCase):
    def set_alias(self, command: str = "claude-main", exists=lambda c: False) -> dict:
        return acc.set_local_alias(command, self.paths, exists=exists, claude=self.claude)

    def local_entry(self) -> dict:
        return next(a for a in self.registry() if a["label"] == "local")

    def test_alias_opens_default_account_with_config_override_cleared(self) -> None:
        self.set_alias()

        with open(self.paths.launcher("claude-main")) as fh:
            script = fh.read()
        self.assertTrue(script.startswith(acc.LOCAL_LAUNCHER_HEADER))
        self.assertIn(f'exec {shlex.quote(self.claude)} "$@"', script)
        self.assertEqual((self.local_entry()["command"], self.local_entry()["aliasCommand"]), ("claude", "claude-main"))

    def test_alias_launcher_ignores_inherited_account_variables(self) -> None:
        self.set_alias()
        with open(self.paths.launcher("claude-main")) as fh:
            script = fh.read().replace(f"exec {shlex.quote(self.claude)}", 'echo "[$CLAUDE_CONFIG_DIR][$CC_PROFILE]"; :')

        result = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True,
                                env={**os.environ, "CLAUDE_CONFIG_DIR": "/elsewhere", "CC_PROFILE": "alt"})

        self.assertEqual(result.stdout.strip(), "[][]")

    def test_changing_alias_replaces_old_launcher(self) -> None:
        self.set_alias("claude-main")
        self.set_alias("claude-home")

        self.assertFalse(os.path.exists(self.paths.launcher("claude-main")))
        self.assertTrue(os.path.exists(self.paths.launcher("claude-home")))
        self.assertEqual(self.local_entry()["aliasCommand"], "claude-home")

    def test_clear_removes_launcher_and_field(self) -> None:
        self.set_alias()

        result = acc.clear_local_alias(self.paths)

        self.assertEqual(result, {"cleared": "claude-main", "warnings": []})
        self.assertFalse(os.path.exists(self.paths.launcher("claude-main")))
        self.assertNotIn("aliasCommand", self.local_entry())

    def test_clear_keeps_a_foreign_file_at_the_alias_path(self) -> None:
        self.set_alias()
        with open(self.paths.launcher("claude-main"), "w") as fh:
            fh.write("#!/bin/sh\necho mine\n")

        result = acc.clear_local_alias(self.paths)

        self.assertTrue(os.path.exists(self.paths.launcher("claude-main")))
        self.assertIn("untouched", result["warnings"][0])

    def test_alias_cannot_take_an_account_or_existing_command(self) -> None:
        self.add_renamable()
        self.add()
        for command, exists in [("alt", lambda c: False), ("claude-team", lambda c: False), ("git", lambda c: c == "git")]:
            with self.subTest(command=command), self.assertRaises(acc.AccountError):
                self.set_alias(command, exists)

    def test_new_account_cannot_take_the_alias_name_even_if_its_launcher_is_gone(self) -> None:
        self.set_alias("claude-main")
        os.remove(self.paths.launcher("claude-main"))

        with self.assertRaises(acc.AccountError):
            self.add("claude-main")


class SessionsTests(AccountsTestCase):
    def write_session(self, name: str, payload: object) -> None:
        session_dir = os.path.join(self.tmp.name, "cfg", "sessions")
        os.makedirs(session_dir, exist_ok=True)
        with open(os.path.join(session_dir, name), "w") as fh:
            fh.write(payload if isinstance(payload, str) else json.dumps(payload))

    def live(self, alive=lambda pid: True) -> list[int]:
        return sorted(s["pid"] for s in acc.sessions(os.path.join(self.tmp.name, "cfg"), alive))

    def test_drops_sessions_whose_process_is_gone(self) -> None:
        self.write_session("1.json", {"pid": 1})
        self.write_session("2.json", {"pid": 2})

        self.assertEqual(self.live(alive=lambda pid: pid == 1), [1])

    def test_skips_half_written_and_non_session_files(self) -> None:
        self.write_session("1.json", '{"pid": 1, "sta')
        self.write_session("2.abc.key", "x")
        self.write_session("3.json", {"pid": "3"})

        self.assertEqual(self.live(), [])

    def test_missing_session_dir_means_no_sessions(self) -> None:
        self.assertEqual(self.live(), [])


class IsAliveTests(unittest.TestCase):
    def test_current_process_is_alive(self) -> None:
        self.assertTrue(acc.is_alive(os.getpid()))

    def test_unused_pid_is_dead(self) -> None:
        self.assertFalse(acc.is_alive(2**22 + 12345))


class MainTests(AccountsTestCase):
    def test_bad_usage_returns_64(self) -> None:
        self.assertEqual(acc.main(["frobnicate"]), 64)


class RunClaudeTests(AccountsTestCase):
    def test_runs_the_cli_without_stdin_in_the_accounts_own_config(self) -> None:
        cli = self.paths.launcher("claude")
        os.makedirs(self.paths.bin_dir)
        with open(cli, "w") as fh:
            fh.write("#!/bin/sh\nexit 1\n")
        os.chmod(cli, 0o755)
        (local,) = acc.default_accounts(self.paths)
        extra = {"label": "alt", "configDir": os.path.join(self.tmp.name, ".claude-alt"), "command": "alt"}
        environment = {"PATH": self.paths.bin_dir, "CLAUDE_CONFIG_DIR": "/elsewhere"}

        for account, config_dir in [(local, None), (extra, extra["configDir"])]:
            with self.subTest(label=account["label"]), unittest.mock.patch.dict(os.environ, environment):
                run = unittest.mock.Mock(return_value=completed())

                result = acc.run_claude(account, ["-p", "/usage"], 60, self.paths, run)

                run.assert_called_once()
                (command,), options = run.call_args
                self.assertIs(result, run.return_value)
                self.assertEqual(list(command), [cli, "-p", "/usage"])
                self.assertEqual((options["stdin"], options["timeout"]), (subprocess.DEVNULL, 60))
                self.assertEqual(options["env"].get("CLAUDE_CONFIG_DIR"), config_dir)


if __name__ == "__main__":
    unittest.main()
