"""install-octo-lite registers the command-time hook in each agent CLI's hook
settings beside other tools' hooks, verifies it, and undoes only its own.
Spec: spec/domains/install.spec.html#install-hooks; criteria
#acceptance-hooks-register, -codex-trust, -check, -undo, and project rules
#acceptance-install-again and #acceptance-check-lines for Claude's StopFailure
entry (herdr-transport.spec.html#transport-stall-report). The other tool's
entries are shaped as this box's moshi-hook entries are.

It gives Claude Code's auto mode octo-lite's allow rules in the same settings,
beside Claude's built-in rules and the operator's: #install-auto-mode, criteria
#acceptance-auto-mode-register, -update, -check, -undo."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_install_keys import give_keys, install_command

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install-octo-lite"
# skillfile and npm stubbed unreachable: installer runs never fetch.
# Runtime tools stubbed at their floors: a verifying run finds them on any box.
OFFLINE = f"{ROOT / 'tests/offline-bin'}:{ROOT / 'tests/floor-bin'}:{os.environ['PATH']}"


def problems(run):
    """The problems a run names, but Stageshow's and the recorder's: offline,
    neither is fetched."""
    return [line for line in run.stderr.splitlines()
            if "; fix: " in line
            and not line.startswith(("Stageshow not installed", "prototype-video not installed"))]

MOSHI = "'/opt/moshi/bin/moshi-hook' {}-hook"
CLAUDE_SETTINGS = {
    "model": "opus",
    "permissions": {"allow": ["Bash(git status)"]},
    "hooks": {
        "Notification": [{"matcher": "permission_prompt", "hooks": [
            {"type": "command", "command": MOSHI.format("claude"), "async": True}]}],
        "PostToolUse": [{"matcher": "AskUserQuestion", "hooks": [
            {"type": "command", "command": MOSHI.format("claude"), "async": True}]}],
        "PreToolUse": [{"matcher": "ExitPlanMode", "hooks": [
            {"type": "command", "command": MOSHI.format("claude"), "async": True}]}],
    },
}
CODEX_HOOKS = {"hooks": {
    event: [{"hooks": [{"command": MOSHI.format("codex"), "type": "command"}]}]
    for event in ("PermissionRequest", "SessionStart", "Stop", "UserPromptSubmit")
}}
CODEX_CONFIG = """[features]
hooks = true

[hooks.state."/home/op/.codex/hooks.json:stop:0:0"]
trusted_hash = "sha256:0a9e"
"""
EVENTS = {".claude/settings.json": ["PostToolUse", "PostToolUseFailure", "StopFailure", "SessionStart"],
          ".codex/hooks.json": ["PreToolUse", "PostToolUse"]}
# Tool events run the hook on shell commands; StopFailure on every API error,
# SessionStart on every start, a compaction's included.
MATCHERS = {"PreToolUse": "Bash", "PostToolUse": "Bash", "PostToolUseFailure": "Bash", "StopFailure": None,
            "SessionStart": None}
# An operator's own auto mode settings: one allow rule, no "$defaults".
OPERATOR_RULE = "Deploys: running scripts/deploy against the staging host is allowed."
AUTO_MODE = {"environment": ["Trusted repo: github.com/op/app"], "allow": [OPERATOR_RULE]}
# The rules' eight steps, receipt, decision receipt, merge, merged branches,
# tracker archive, own process, X token, browser job, and the spec anchors
# requiring them (install.spec.html#install-auto-mode); the own process one has none.
STEPS = 8
ANCHORS = ("#acceptance-receipt", "#gates-judgement", "#gates-merge-check", "#gates-fix",
           "#roles-merged-branch", "#roles-tracker-archive", "#roles-research-x", "#gates-browser-job",
           "#aside-route")


def octo_lite_rules(allow: list) -> list:
    return [r for r in allow if r.startswith("octo-lite: ")]


class InstallCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prefix = Path(tmp.name).resolve() / "prefix"
        self.claude = self.prefix / ".claude/settings.json"
        self.codex = self.prefix / ".codex/hooks.json"
        self.config = self.prefix / ".codex/config.toml"
        self.claude.parent.mkdir(parents=True)
        self.codex.parent.mkdir(parents=True)
        self.claude.write_text(json.dumps(CLAUDE_SETTINGS, indent=2))
        self.codex.write_text(json.dumps(CODEX_HOOKS, indent=2))
        self.config.write_text(CODEX_CONFIG)
        self.hook = str(self.prefix / ".local/bin/octo-lite-command-time")
        give_keys(self.prefix)

    def install(self, *extra: str, ok: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run([str(INSTALLER), "--prefix", str(self.prefix), *extra],
                                capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                env={**os.environ, "PATH": OFFLINE})
        if ok:
            self.assertEqual([], problems(result), result.stderr)
        return result


class InstallHooksTests(InstallCase):
    def without_ours(self, path: Path) -> dict:
        """The settings at PATH but octo-lite's hook entries and Claude's
        auto mode, which AutoModeTests cover."""
        data = json.loads(path.read_text())
        data.pop("autoMode", None)
        for event in list(data["hooks"]):
            data["hooks"][event] = [g for g in data["hooks"][event]
                                    if g["hooks"] != [{"type": "command", "command": self.hook}]]
            if not data["hooks"][event]:
                del data["hooks"][event]
        return data

    def test_register_beside_other_tools_hooks(self) -> None:
        self.install()
        for path, original in ((self.claude, CLAUDE_SETTINGS), (self.codex, CODEX_HOOKS)):
            with self.subTest(settings=path.name):
                data = json.loads(path.read_text())
                for event in EVENTS[str(path.relative_to(self.prefix))]:
                    entry = {"hooks": [{"type": "command", "command": self.hook}]}
                    if MATCHERS[event]:
                        entry["matcher"] = MATCHERS[event]
                    self.assertIn(entry, data["hooks"][event])
                self.assertEqual(original, self.without_ours(path), "other entries unchanged")
        self.assertEqual(Path(self.hook).resolve(), (ROOT / "scripts/octo-lite-command-time").resolve())
        before = (self.claude.read_text(), self.codex.read_text())
        self.install()
        self.assertEqual(before, (self.claude.read_text(), self.codex.read_text()), "registered once")

    def test_report_names_codex_trust_and_no_trust_is_recorded(self) -> None:
        result = self.install()
        self.assertIn("Codex runs octo-lite's command-time hook only once you trust it in Codex",
                      result.stdout)
        self.assertEqual(CODEX_CONFIG, self.config.read_text())
        self.config.unlink()
        self.install()
        self.assertFalse(self.config.exists(), "no trust written for the operator")

    def without_hooks(self) -> None:
        """Claude's settings as installed, but with the operator's hooks alone."""
        data = {**json.loads(self.claude.read_text()), "hooks": CLAUDE_SETTINGS["hooks"]}
        self.claude.write_text(json.dumps(data, indent=2))

    def test_check_fails_naming_settings_that_lack_the_hook(self) -> None:
        self.install()
        self.assertEqual([], problems(self.install("--check")))
        self.without_hooks()
        result = self.install("--check", ok=False)
        self.assertEqual([f"missing command-time hook (PostToolUse, PostToolUseFailure, StopFailure,"
                          f" SessionStart):"
                          f" {self.claude}; fix: {install_command(INSTALLER, self.prefix)}"], problems(result))

    def test_an_install_from_before_an_entry_gains_it_on_install_again(self) -> None:
        # acceptance-install-again, acceptance-check-lines: a box whose Claude
        # settings an earlier octo-lite wrote, without a later entry.
        self.install()
        for event in ("StopFailure", "SessionStart"):
            with self.subTest(event=event):
                data = json.loads(self.claude.read_text())
                del data["hooks"][event]
                self.claude.write_text(json.dumps(data, indent=2))
                self.assertEqual([f"missing command-time hook ({event}): {self.claude};"
                                  f" fix: {install_command(INSTALLER, self.prefix)}"],
                                 problems(self.install("--check", ok=False)))
                self.install()
                self.assertEqual([{"hooks": [{"type": "command", "command": self.hook}]}],
                                 json.loads(self.claude.read_text())["hooks"][event])
                self.assertEqual([], problems(self.install("--check")))

    def test_check_names_every_settings_file_that_lacks_the_hook(self) -> None:
        self.install()
        self.without_hooks()
        self.codex.write_text(json.dumps(CODEX_HOOKS, indent=2))
        result = self.install("--check", ok=False)
        self.assertEqual([[str(self.claude)], [str(self.codex)]],
                         [[p for p in (str(self.claude), str(self.codex)) if p in line]
                          for line in problems(result)])

    def test_undo_removes_only_octo_lites_hook(self) -> None:
        self.install()
        self.install("--undo")
        # Claude's built-in rules, put in by install, stay (#acceptance-auto-mode-undo).
        self.assertEqual({**CLAUDE_SETTINGS, "autoMode": {"allow": ["$defaults"]}},
                         json.loads(self.claude.read_text()))
        self.assertEqual(CODEX_HOOKS, json.loads(self.codex.read_text()))

    def test_unreadable_settings_are_left_untouched_and_reported(self) -> None:
        self.claude.write_text("{not json")
        result = self.install()
        self.assertEqual("{not json", self.claude.read_text())
        self.assertIn(str(self.claude), result.stderr)
        self.assertIn(self.hook, self.codex.read_text())
        self.claude.chmod(0o000)
        self.addCleanup(self.claude.chmod, 0o644)
        self.codex.write_text(json.dumps(CODEX_HOOKS, indent=2))
        result = self.install()
        self.assertIn(str(self.claude), result.stderr)
        self.assertIn(self.hook, self.codex.read_text())

    def test_settings_the_installer_cannot_write_are_left_untouched_and_reported(self) -> None:
        locked = self.prefix / "dotfiles"
        locked.mkdir()
        (locked / "settings.json").write_text(self.claude.read_text())
        self.claude.unlink()
        self.claude.symlink_to(locked / "settings.json")
        locked.chmod(0o555)
        self.addCleanup(locked.chmod, 0o755)
        result = self.install()
        self.assertEqual(CLAUDE_SETTINGS, json.loads(self.claude.read_text()))
        self.assertIn(str(self.claude), result.stderr)
        self.assertIn(self.hook, self.codex.read_text())
        self.assertTrue((self.prefix / ".local/state/octo-lite/onboarding.toml").exists())

    def test_settings_keep_their_link_and_mode(self) -> None:
        real = self.prefix / "dotfiles/settings.json"
        real.parent.mkdir()
        self.claude.rename(real)
        self.claude.symlink_to(real)
        real.chmod(0o600)
        self.install()
        self.assertTrue(self.claude.is_symlink())
        self.assertIn(self.hook, real.read_text())
        self.assertEqual(0o600, real.stat().st_mode & 0o777)


class AutoModeTests(InstallCase):
    def setUp(self) -> None:
        super().setUp()
        self.claude.write_text(json.dumps({**CLAUDE_SETTINGS, "autoMode": AUTO_MODE}, indent=2))

    def auto_mode(self) -> dict:
        return json.loads(self.claude.read_text())["autoMode"]

    def set_allow(self, allow: list) -> None:
        data = json.loads(self.claude.read_text())
        data["autoMode"]["allow"] = allow
        self.claude.write_text(json.dumps(data, indent=2))

    def test_register_beside_builtin_and_operator_rules(self) -> None:
        # acceptance-auto-mode-register, acceptance-install-again
        self.install()
        auto = self.auto_mode()
        ours = octo_lite_rules(auto["allow"])
        self.assertEqual(["$defaults", OPERATOR_RULE], [r for r in auto["allow"] if r not in ours])
        self.assertEqual(STEPS, len(ours), ours)
        for anchor in ANCHORS:
            self.assertTrue(any(anchor in r for r in ours), anchor)
        self.assertEqual(AUTO_MODE["environment"], auto["environment"], "no other entry touched")
        self.assertNotIn("autoMode", json.loads(self.codex.read_text()), "Codex has no auto mode")
        before = self.claude.read_text()
        self.install()
        self.assertEqual(before, self.claude.read_text(), "set once")

    def test_after_pull_replaces_a_reworded_rule(self) -> None:
        # acceptance-auto-mode-update: the rule an earlier commit wrote, reworded since.
        self.install()
        current = self.auto_mode()["allow"]
        old = "octo-lite: Own processes: an agent killing its own process is allowed."
        self.set_allow([old if r == octo_lite_rules(current)[0] else r for r in current])
        self.install("--after-pull")
        self.assertEqual(current, self.auto_mode()["allow"])

    def test_check_names_the_settings_lacking_a_rule(self) -> None:
        # acceptance-auto-mode-check, acceptance-check-lines
        self.install()
        current = self.auto_mode()["allow"]
        fix = install_command(INSTALLER, self.prefix)
        for lacking in ("$defaults", octo_lite_rules(current)[-1]):
            with self.subTest(lacking=lacking[:30]):
                self.set_allow([r for r in current if r != lacking])
                lines = problems(self.install("--check", ok=False))
                self.assertEqual(1, len(lines), lines)
                self.assertTrue(lines[0].startswith("missing auto mode allow rules ("), lines)
                self.assertTrue(lines[0].endswith(f"): {self.claude}; fix: {fix}"), lines)
        self.install()
        self.assertEqual([], problems(self.install("--check")))

    def test_undo_removes_only_octo_lites_rules(self) -> None:
        # acceptance-auto-mode-undo, disk acceptance-disk-own-only-rule
        self.set_allow(["$defaults", OPERATOR_RULE])
        self.install()
        self.install("--undo")
        self.assertEqual({**AUTO_MODE, "allow": ["$defaults", OPERATOR_RULE]}, self.auto_mode())

    def test_an_allow_list_not_a_list_is_left_untouched_and_reported(self) -> None:
        self.set_allow(OPERATOR_RULE)
        before = self.claude.read_text()
        result = self.install()
        self.assertEqual(before, self.claude.read_text())
        self.assertIn(str(self.claude), result.stderr)


if __name__ == "__main__":
    unittest.main()
