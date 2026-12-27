"""Fresh-install test of octo-lite's own onboarding (ADR peer boundaries):
nothing asked, onboarding.toml published in octo-lite's own state, and the
start command installed on PATH."""

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import tomllib
import unittest
from pathlib import Path

from tests.test_box_lock import DOCTOR
from tests.test_herdr import FAKE_HERDR, fake_herdr_env, origin_of, part_handed
from tests.test_install_keys import give_keys, install_command, main_installer

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts/install-octo-lite"
SPAWN = ROOT / "skills/herdr-comms/assets/herdr-spawn"
# skillfile and npm stubbed unreachable: installer runs never fetch.
# Runtime tools stubbed at their floors: a verifying run finds them on any box.
FLOORS = ROOT / "tests/floor-bin"
OFFLINE = f"{ROOT / 'tests/offline-bin'}:{FLOORS}:{os.environ['PATH']}"


def problems(run):
    """The problems a run names, but Stageshow's and the recorder's: offline,
    neither is fetched."""
    return [line for line in run.stderr.splitlines()
            if "; fix: " in line
            and not line.startswith(("Stageshow not installed", "prototype-video not installed"))]


class OnboardingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prefix = Path(tmp.name) / "prefix"
        # --prefix is the one root: an exported XDG home must stay untouched.
        self.sentinel = Path(tmp.name) / "xdg"
        self.sentinel.mkdir()
        self.env = {**os.environ, "PATH": OFFLINE, "XDG_STATE_HOME": str(self.sentinel / "state"),
                    "XDG_CONFIG_HOME": str(self.sentinel / "config")}
        self.onboarding = self.prefix / ".local/state/octo-lite/onboarding.toml"
        self.installer = INSTALLER
        give_keys(self.prefix)

    def run_installer(self, *extra):
        r = subprocess.run([str(self.installer), "--prefix", str(self.prefix), *extra],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, env=self.env)
        self.assertEqual(problems(r), [], r.stderr)
        return r

    def install(self, *extra):
        self.run_installer(*extra)
        return tomllib.loads(self.onboarding.read_text())

    def test_onboarding_with_nothing_on_its_input_asks_nothing_and_is_done(self):
        # spec/domains/install.spec.html#acceptance-install-no-ask; a plain
        # install after it is done too (#install-onboarding)
        for run in (("--onboard",), ()):
            state = self.install(*run)
            self.assertEqual(state["status"], "done")
            self.assertTrue(state["doc"].endswith("README.md#onboarding"))
            self.assertNotIn("consent", state)
        # beside it only the Aside rails give_keys set up (install.spec.html#install-aside)
        self.assertEqual(sorted(p.name for p in self.onboarding.parent.iterdir()),
                         ["browser-job", "decision-signers", "onboarding.toml"])
        self.assertFalse((self.prefix / ".config/octo-lite").exists())

    def test_after_pull_runs_the_main_checkout_with_the_last_roots_and_project(self):
        # spec/domains/install.spec.html#install-after-pull, #install-setup-check,
        # #install-doctor, #install-operating-model
        checkout = self.prefix.parent / "project"
        checkout.mkdir()
        (checkout / "AGENTS.md").write_text("# project\n")
        main = main_installer(INSTALLER)
        state_home = str(self.onboarding.parents[1].resolve())
        roots = ["--prefix", str(self.prefix.resolve()), "--state-home", state_home]
        project = ["--project", str(checkout.resolve())]
        doctor = [str(Path(main).with_name("octo-lite-lock")), "--queue", state_home]
        state = self.install("--onboard", *project)
        self.assertEqual(state["after_pull"], [main, "--after-pull", *roots, *project])
        self.assertEqual(state["check"], [main, "--check", *roots, *project])
        self.assertEqual(state["doctor"], doctor)
        self.assertEqual(state["set_operating_model"], [main, *roots, "--operating-model"])
        # every run rewrites them
        state = self.install()
        self.assertEqual((state["after_pull"], state["check"], state["doctor"], state["status"]),
                         ([main, "--after-pull", *roots], [main, "--check", *roots], doctor, "done"))

    def test_check_writes_no_state(self):
        self.install()
        self.onboarding.unlink()
        r = subprocess.run([str(self.installer), "--prefix", str(self.prefix), "--check"],
                           capture_output=True, text=True, env=self.env)
        # the onboarding file gone, Aside's Mac is no longer recorded
        self.assertEqual([line.split(":")[0] for line in problems(r)], ["no Mac picked for Aside"])
        self.assertFalse(self.onboarding.exists())

    def test_every_run_records_the_clone_commit(self):
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(self.install()["commit"], head)

    def test_start_command_is_on_path(self):
        self.install()
        start = self.prefix / ".local/bin/octo-lite-start"
        self.assertEqual(start.resolve(), (ROOT / "scripts/octo-lite-start").resolve())

    # --- Spec Chat wake provider ------------------------------------------

    def with_herdr(self):
        bindir = self.prefix / "fakebin"
        bindir.mkdir(parents=True)
        (bindir / "herdr").write_text("#!/bin/sh\n")
        (bindir / "herdr").chmod(0o755)
        self.env["PATH"] = f"{bindir}:{self.env['PATH']}"

    wake = property(lambda self: self.prefix / ".local/state/spec-chat/hosting/default/providers/wake.toml")

    def test_herdr_box_registers_the_waker_and_undo_keeps_it(self):
        """Gap 6: undo keeps wake.toml because spec-chat depends on it."""
        self.with_herdr()
        self.install()
        waker = str(self.prefix / ".local/bin/herdr-wake")
        self.assertEqual(tomllib.loads(self.wake.read_text()), {
            "check": [waker, "check", "{owner}"],
            "send": [waker, "send", "{owner}", "{artifact}", "{message}"],
        })
        self.assertEqual(Path(waker).resolve(), (ROOT / "skills/herdr-comms/assets/herdr-wake").resolve())
        self.install("--undo")
        self.assertTrue(self.wake.exists(), "wake.toml should survive undo")

    def test_prefix_writes_nothing_under_exported_xdg(self):
        self.with_herdr()
        self.install("--onboard")
        self.assertTrue(self.wake.exists())
        self.assertEqual(list(self.sentinel.iterdir()), [])

    def test_install_keeps_a_foreign_wake_file(self):
        self.with_herdr()
        self.wake.parent.mkdir(parents=True)
        self.wake.write_text('check = ["other"]\n')
        self.install()
        self.assertEqual(self.wake.read_text(), 'check = ["other"]\n')

    def test_undo_keeps_a_changed_wake_file(self):
        self.with_herdr()
        self.install()
        self.wake.write_text('check = ["other"]\n')
        self.install("--undo")
        self.assertTrue(self.wake.exists())

    def test_no_herdr_no_wake_file(self):
        self.env["PATH"] = f"{ROOT / 'tests/offline-bin'}:/usr/bin:/bin"
        self.install()
        self.assertFalse(self.wake.exists())
        # nor any restart in Herdr (install.spec.html#install-herdr-restore)
        self.assertFalse((self.prefix / ".config/herdr").exists())

    # --- octo-lite's restart in Herdr (install.spec.html#install-herdr-restore)

    herdr_config = property(lambda self: self.prefix / ".config/herdr/config.toml")
    # The operator's own settings, with Herdr's resume left to Herdr, or set on.
    OWN = 'onboarding = false\n[ui]\nagent_panel_sort = "priority"\n\n[theme]\nname = "gruvbox"\n'
    OWN_ON = 'onboarding = false\n\n[session]\nresume_agents_on_restore = true\n\n[theme]\nname = "gruvbox"\n'

    def herdr(self, *args):
        """Herdr, tests/floor-bin/herdr, asked about the prefix's config folder."""
        return subprocess.run([str(FLOORS / "herdr"), *args], capture_output=True, text=True, check=True,
                              env={**self.env, "XDG_CONFIG_HOME": str(self.prefix / ".config")}).stdout

    def herdr_plugins(self):
        return json.loads(self.herdr("plugin", "list", "--json"))["result"]["plugins"]

    def herdr_lists(self):
        """Each plugin Herdr lists: its folder and whether enabled."""
        return [(p["plugin_root"], p["enabled"]) for p in self.herdr_plugins()]

    def own_config(self, text):
        self.herdr_config.parent.mkdir(parents=True, exist_ok=True)
        self.herdr_config.write_text(text)

    def test_install_links_the_plugin_and_turns_herdrs_resume_off_keeping_the_operators_settings(self):
        # spec/domains/install.spec.html#acceptance-herdr-restore-install; a
        # second run changes nothing (#acceptance-install-again)
        for own in (self.OWN, self.OWN_ON):
            with self.subTest(own=own):
                self.own_config(own)
                self.install()
                written = self.herdr_config.read_text()
                self.install()
                self.assertEqual(self.herdr_config.read_text(), written)
                self.assertEqual(self.herdr_lists(), [(str(ROOT / "herdr-plugin"), True)])
                config, before = tomllib.loads(written), tomllib.loads(own)
                self.assertIs(config.pop("session")["resume_agents_on_restore"], False)
                before.pop("session", None)
                self.assertEqual(config, before)

    def test_check_names_the_plugin_not_linked_and_resume_on_each_fixed_by_the_installer(self):
        # spec/domains/install.spec.html#acceptance-herdr-restore-check,
        # #acceptance-check-lines
        self.install()
        for plugin in self.herdr_plugins():
            self.herdr("plugin", "unlink", plugin["plugin_id"])
        self.own_config(self.OWN_ON)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stderr)
        fix = install_command(INSTALLER, self.prefix)
        self.assertEqual(problems(r), [
            f"octo-lite's Herdr plugin not linked and enabled: {ROOT / 'herdr-plugin'}; fix: {fix}",
            f"Herdr's own resume of agents on restart on: {os.path.realpath(self.herdr_config)}; fix: {fix}"])
        subprocess.run(shlex.split(fix[1:-1]), capture_output=True, env=self.env)
        self.assertEqual(problems(self.check()), [])

    def test_undo_unlinks_the_plugin_and_removes_only_the_setting_octo_lite_wrote(self):
        # spec/domains/install.spec.html#acceptance-herdr-restore-undo
        self.own_config(self.OWN)
        self.install()
        self.run_installer("--undo")
        self.assertEqual(self.herdr_lists(), [])
        self.assertEqual(self.herdr_config.read_text(), self.OWN)
        # a [session] of the operator's own stays, octo-lite's line alone gone
        own = self.OWN.replace("[theme]", "[session]\nstartup_per_agent_delay_ms = 250\n\n[theme]")
        self.own_config(own)
        self.install()
        self.run_installer("--undo")
        self.assertEqual(self.herdr_config.read_text(), own)
        # octo-lite's plugin linked from a clone since removed
        self.herdr("plugin", "link", str(self.prefix.parent / "gone/herdr-plugin"), "--enabled")
        self.run_installer("--undo")
        self.assertEqual(self.herdr_lists(), [])
        # the operator's own resume off is no setting octo-lite wrote
        own = self.OWN.replace("[theme]", "[session]\nresume_agents_on_restore = false\n\n[theme]")
        self.own_config(own)
        self.install()
        self.run_installer("--undo")
        self.assertEqual(self.herdr_config.read_text(), own)

    def test_undo_with_herdr_not_running_names_the_plugin_it_leaves_linked(self):
        # Herdr 0.9.0 unlinks only through its running server
        # (spec/domains/install.spec.html#install-check: one problem, its fix)
        self.install()
        self.env["HERDR_STUB_NO_SERVER"] = "1"
        r = subprocess.run([str(INSTALLER), "--prefix", str(self.prefix), "--undo"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines(), [
            f"octo-lite's Herdr plugin left linked: {ROOT / 'herdr-plugin'}, Herdr: "
            + json.dumps({"id": "cli:plugin", "error": {
                "code": "server_not_running", "message": f"no herdr server is running at"
                f" {os.path.realpath(self.prefix)}/.config/herdr/herdr.sock; run `herdr` to start or attach it"}})
            + "; fix: resolve Herdr's error, such as starting Herdr, then run "
            + install_command(INSTALLER, self.prefix, "--undo")])
        self.assertEqual(self.herdr_lists(), [(str(ROOT / "herdr-plugin"), True)])

    # --- Dangling link safety (F-D2) -----------------------------------------

    def test_foreign_dangling_link_is_reported_and_left_untouched(self):
        """A dangling link not pointing into this repo is never deleted."""
        skills = self.prefix / ".claude/skills"
        skills.mkdir(parents=True)
        foreign = skills / "my-own-skill"
        foreign.symlink_to("/nonexistent/foreign/path")
        r = self.run_installer()
        self.assertTrue(foreign.is_symlink(), "foreign dangling link was deleted")
        self.assertIn("not ours", r.stdout)

    def test_foreign_dangling_link_at_install_path_is_left(self):
        """A foreign dangling link at a path the installer links is not replaced."""
        skills = self.prefix / ".claude/skills"
        skills.mkdir(parents=True)
        foreign = skills / "commit"
        foreign.symlink_to("/nonexistent/foreign/commit")
        r = self.run_installer()
        self.assertEqual(os.readlink(foreign), "/nonexistent/foreign/commit")
        self.assertIn(f"skipped: {foreign}", r.stdout)

    def test_own_dangling_link_is_pruned(self):
        """A dangling link pointing into this repo is pruned."""
        skills = self.prefix / ".claude/skills"
        skills.mkdir(parents=True)
        own = skills / "deleted-skill"
        own.symlink_to(str(ROOT / "nonexistent-deleted-skill"))
        r = self.run_installer()
        self.assertFalse(own.exists() or own.is_symlink(), "own dangling link was not pruned")
        self.assertIn("pruned", r.stdout)

    def test_dangling_link_into_other_same_origin_clone_is_pruned(self):
        """A dangling link into another clone of this repo (same origin) is ours."""
        origin = subprocess.run(["git", "-C", str(ROOT), "remote", "get-url", "origin"],
                                capture_output=True, text=True, check=True).stdout.strip()
        clone = self.prefix.parent / "other-clone"
        subprocess.run(["git", "init", "-q", str(clone)], check=True)
        subprocess.run(["git", "-C", str(clone), "remote", "add", "origin", origin], check=True)
        agents = self.prefix / ".claude/agents"
        agents.mkdir(parents=True)
        own = agents / "merger.md"
        own.symlink_to(str(clone / "agents/merger.md"))
        r = self.run_installer()
        self.assertFalse(own.is_symlink(), "same-origin dangling link was not pruned")
        self.assertNotIn("not ours", r.stdout + r.stderr)

    def test_live_link_into_nested_same_origin_worktree_is_adopted(self):
        """A live link into a same-origin clone nested in this repo is adopted."""
        origin = subprocess.run(["git", "-C", str(ROOT), "remote", "get-url", "origin"],
                                capture_output=True, text=True, check=True).stdout.strip()
        (ROOT / ".claude/worktrees").mkdir(parents=True, exist_ok=True)
        nested = tempfile.TemporaryDirectory(dir=ROOT / ".claude/worktrees")
        self.addCleanup(nested.cleanup)
        clone = Path(nested.name)
        subprocess.run(["git", "init", "-q", str(clone)], check=True)
        subprocess.run(["git", "-C", str(clone), "remote", "add", "origin", origin], check=True)
        (clone / "agents").mkdir()
        (clone / "agents/implementer.md").write_text("x")
        agents = self.prefix / ".claude/agents"
        agents.mkdir(parents=True)
        link = agents / "implementer.md"
        link.symlink_to(str(clone / "agents/implementer.md"))
        r = self.run_installer()
        self.assertIn(f"adopted: {link}", r.stdout)

    def test_foreign_dangling_link_in_bin_is_left(self):
        """A dangling link in ~/.local/bin not pointing into this repo is left."""
        bindir = self.prefix / ".local/bin"
        bindir.mkdir(parents=True)
        foreign = bindir / "my-own-tool"
        foreign.symlink_to("/nonexistent/user/tool")
        self.install()
        self.assertTrue(foreign.is_symlink(), "foreign dangling bin link was deleted")

    # --- Spec Chat skill linking removed (F-D3) ------------------------------

    def test_spec_chat_skills_are_not_linked(self):
        """octo-lite no longer links spec-chat skills (ADR-004)."""
        self.install()
        for name in ("spec-chat-shape", "spec-chat-review"):
            self.assertFalse((self.prefix / ".claude/skills" / name).exists(),
                             f"{name} should not be linked by octo-lite")
            self.assertFalse((self.prefix / ".codex/skills" / name).exists(),
                             f"{name} should not be linked by octo-lite")

    # --- Version floors -------------------------------------------------------

    def test_check_reports_version_floors(self):
        """--check prints version floor status for runtime tools."""
        self.run_installer()
        r = self.run_installer("--check")
        self.assertIn("version floors", r.stdout)
        self.assertIn("git:", r.stdout)

    def test_check_names_a_dangling_link_of_ours_once_fixed_by_install(self):
        """Install replaces a dangling link of ours, so the check names it once
        with install as its fix, never as a link to move aside."""
        self.run_installer()
        for rel in (".claude/skills/commit", ".agents/skills/commit"):
            with self.subTest(rel):
                link = self.prefix / rel
                link.unlink()
                link.symlink_to(ROOT / "skills/gone")
                r = subprocess.run([str(INSTALLER), "--prefix", str(self.prefix), "--check"],
                                   capture_output=True, text=True, env=self.env)
                self.assertEqual(problems(r), [f"dangling legacy link: {link};"
                                               f" fix: {install_command(INSTALLER, self.prefix)}"])
                self.run_installer()
                self.assertEqual(link.resolve(), ROOT / "skills/commit")

    def test_check_names_a_dangling_legacy_link_once(self):
        """A dangling legacy link of ours, in a linked directory or not, is
        named once by the check and removed by installing."""
        self.run_installer()
        for rel in (".codex/octo-lite/roles", ".codex/octo-lite-role-skills.json"):
            with self.subTest(rel):
                link = self.prefix / rel
                link.symlink_to(ROOT / "gone-legacy")
                r = subprocess.run([str(INSTALLER), "--prefix", str(self.prefix), "--check"],
                                   capture_output=True, text=True, env=self.env)
                self.assertEqual(problems(r), [f"dangling legacy link: {link};"
                                               f" fix: {install_command(INSTALLER, self.prefix)}"])
                self.run_installer()
                self.assertFalse(link.is_symlink())

    def test_dangling_legacy_link_not_ours_is_left_by_check_and_install(self):
        """A legacy path dangling into a deleted clone of someone else's is
        not ours in either mode: named so, never removed."""
        self.run_installer()
        link = self.prefix / ".claude/agents/octo-lite-implementer.md"
        link.symlink_to(self.prefix.parent / "deleted-clone/agents/octo-lite-implementer.md")
        r = subprocess.run([str(INSTALLER), "--prefix", str(self.prefix), "--check"],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(problems(r), [])
        self.assertIn(f"dangling link (not ours): {link}", r.stdout)
        r = self.run_installer()
        self.assertTrue(link.is_symlink(), "install removed a link the check called not ours")
        self.assertIn(f"dangling link (not ours): {link}", r.stdout)

    def with_floors(self, missing=(), found=None):
        """A box with none of MISSING: each tool in FOUND prints its version,
        the rest are the floor stubs, then the system's own commands."""
        bindir = self.prefix.parent / "floors"
        bindir.mkdir()
        for name, version in (found or {}).items():
            (bindir / name).write_text(f"#!/bin/sh\necho {version}\n")
            (bindir / name).chmod(0o755)
        for folder in (FLOORS, Path("/usr/bin"), Path("/bin")):
            for tool in folder.iterdir():
                if tool.name not in missing and not os.path.lexists(bindir / tool.name):
                    (bindir / tool.name).symlink_to(tool)
        self.env["PATH"] = f"{ROOT / 'tests/offline-bin'}:{bindir}"

    def check(self, *extra):
        return subprocess.run([str(self.installer), "--prefix", str(self.prefix), "--check", *extra],
                              capture_output=True, text=True, env=self.env)

    def test_check_names_a_tool_missing_or_too_old_with_where_to_get_it(self):
        # spec/domains/install.spec.html#acceptance-check-floor
        self.with_floors(missing=("herdr", "claude", "codex", "agy"), found={"jq": "jq-1.5"})
        self.run_installer()
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(problems(r), [
            "herdr missing (need >= 0.9.0); fix: get it from https://github.com/herdrdev/herdr",
            "jq too old (1.5 < 1.6); fix: get it from https://jqlang.github.io/jq/download/",
            "agent CLI missing (need claude, codex, or agy); fix: get claude >= 1.0.0 from"
            " https://docs.anthropic.com/en/docs/claude-code or codex >= 0.1.0 from"
            " https://openai.com/index/introducing-codex/ or agy >= 1.0.0 from"
            " https://antigravity.google/docs/install",
        ])
        self.assertIn("  gh: ok (99.0.0)", r.stdout)

    def test_check_accepts_agy_alone_as_the_agent_cli(self):
        # spec/domains/install.spec.html#install-floors
        self.with_floors(missing=("claude", "codex"))
        self.run_installer()
        r = self.check()
        self.assertEqual(problems(r), [])
        self.assertIn("  agy: ok (99.0.0)", r.stdout)

    def test_check_answers_within_its_hosts_limit_when_every_call_hangs(self):
        """Project rule spec/domains/install.spec.html#acceptance-check-time: on
        a box where every service the check asks and every tool whose version
        it reads hangs, the check answers within the limit of annotateanything's
        box read, names each on standard output as not answering and none as a
        problem, and leaves none running. A change that makes the check call
        another service adds its hanging stand-in to services; each tool with a
        version floor hangs as the installer lists it. Herdr is both: its server
        answers its plugin list."""
        # The box user's shell, whose startup files hang, is a call of its own
        # (#install-shell-model-check), run as SHELL names it.
        hang, hung = self.prefix.parent / "hang", self.prefix.parent / "hung"
        services = {"aside": "Aside sign-in not proved, Aside did not answer",
                    "curl": f"X token not proved, X did not answer: {self.prefix / '.config/workbench/x.env'}",
                    "herdr": "octo-lite's Herdr plugin not checked, Herdr did not answer",
                    "shell": f"shell startup files not checked: {hang / 'shell'} did not reach its prompt"}
        floors = re.findall(r'^  "([^":]+):([0-9.]+):', INSTALLER.read_text(), re.M)
        self.assertIn(("python3", "3.12.0"), floors)
        self.run_installer()
        hang.mkdir()
        hung.mkdir()
        self.env["SHELL"] = str(hang / "shell")
        for name in {*services, *(tool for tool, _ in floors)}:
            # a tool runs as the box's own, or as its floor stub, for all but
            # its version, since the check runs git and python3 itself; each
            # call adds its pid to its stand-in's record
            own = shutil.which(name, path=OFFLINE) if name not in services else None
            (hang / name).write_text(
                "#!/bin/sh\n"
                + (f'[ "$*" = --version ] || exec {shlex.quote(own)} "$@"\n' if own else "")
                + f'echo $$ >>{shlex.quote(str(hung / name))}\nexec sleep 60\n')
            (hang / name).chmod(0o755)
        self.env["PATH"] = f"{hang}:{OFFLINE}"
        started = time.monotonic()
        # as the box read runs it: in its own session, with nothing on its input
        r = subprocess.run([str(self.installer), "--prefix", str(self.prefix), "--check"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, env=self.env, start_new_session=True, timeout=60)
        # annotateanything's box read stops a setup check READ_SPARE before its
        # READ_LIMIT: 15 - 3 seconds (box_repos.py)
        self.assertLess(time.monotonic() - started, 12, r.stdout)
        self.assertEqual(problems(r), [], r.stderr)
        for line in services.values():
            self.assertIn(line, r.stdout.splitlines())
        for tool, floor in floors:
            self.assertIn(f"  {tool}: installed (did not answer, version unknown, need >= {floor})",
                          r.stdout.splitlines())
        self.assertCountEqual([p.name for p in hung.iterdir()], {*services, *(tool for tool, _ in floors)})

        def running(record):
            """Whether a stand-in call that wrote to RECORD runs still: its
            process is there and has not ended."""
            def runs(pid):
                try:
                    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
                except FileNotFoundError:
                    return False
            return any(runs(pid) for pid in record.read_text().split())
        stopped = time.monotonic() + 5  # a stopped process may take a moment to end on a busy box
        while (left := [record.name for record in hung.iterdir() if running(record)]) and time.monotonic() < stopped:
            time.sleep(0.1)
        self.assertEqual(left, [], "left running")

    def test_every_line_of_the_check_error_output_is_one_problem_with_its_fix(self):
        """Project rule spec/domains/install.spec.html#acceptance-check-lines:
        a box holding a problem of each feature the check verifies, and another
        owner's dangling link, gets one error line per problem, each with its
        fix, that fix one command alone between backticks, needing no shell,
        wherever one command fixes it; the link it leaves untouched is reported
        on standard output. A change to a checked feature adds its problem
        here, to ONE_COMMAND when one command fixes it."""
        # A clone holding only what the problems below need: neither Stageshow
        # nor the recorder's dependencies are installed in it, on any box. Its
        # pin is linked from another clone of it too.
        root = (self.prefix.parent / "octo-lite").resolve()
        twin = (self.prefix.parent / "other-octo-lite").resolve()
        for path, text in (("agents/implementer.md", "role\n"), ("agents/skills/tdd/SKILL.md", "tdd\n"),
                           ("skills/commit/SKILL.md", "---\nname: commit\n---\n")):
            (root / path).parent.mkdir(parents=True)
            (root / path).write_text(text)
        (root / "scripts").mkdir()
        self.installer = shutil.copy2(INSTALLER, root / "scripts/install-octo-lite")
        shutil.copy2(ROOT / "scripts/x-search", root / "scripts/x-search")  # the X token's check
        shutil.copy2(ROOT / "scripts/octo-lite-state", root / "scripts/octo-lite-state")  # a repository's key
        shutil.copy2(ROOT / "scripts/octo-lite-aside-route", root / "scripts/octo-lite-aside-route")  # the route it links
        (twin / "agents/skills/tdd").mkdir(parents=True)
        for clone in (root, twin):
            subprocess.run(["git", "init", "-q", str(clone)], check=True)
            subprocess.run(["git", "-C", str(clone), "remote", "add", "origin", "https://example.com/o/octo-lite"],
                           check=True)
        checkout, other = (self.prefix.parent / name for name in ("project", "old-clone"))
        for clone in (checkout, other):
            (clone / "skills/ui-rules").mkdir(parents=True)
            (clone / "skills/ui-rules/SKILL.md").write_text("---\nname: ui-rules\n---\n")
            (clone / "AGENTS.md").write_text("- Repo skills: skills/ui-rules\n")
        self.with_floors(missing=("gh",))
        self.run_installer("--project", str(checkout))
        p = self.prefix
        for plugin in self.herdr_plugins():
            self.herdr("plugin", "unlink", plugin["plugin_id"])
        self.own_config(self.OWN_ON)
        (p / ".claude/skills/commit").unlink()
        (p / ".codex/agents/implementer.md").unlink()
        (p / ".codex/agents/implementer.md").write_text("mine\n")
        (p / ".agents/skills/commit").unlink()
        (p / ".agents/skills/commit").symlink_to(root / "skills/gone")
        (p / ".codex/hooks.json").unlink()
        (p / ".claude/settings.json").write_text("not json\n")
        (p / ".claude/skills/ui-rules").unlink()
        (p / ".claude/skills/ui-rules").symlink_to(other / "skills/ui-rules")
        (p / ".config/workbench/x.env").unlink()
        (checkout / "AGENTS.md").write_text("- Repo skills: skills/ui-rules, skills/gone, own/commit\n")
        (checkout / "own/commit").mkdir(parents=True)
        (p / ".claude/skills/tdd").unlink()
        (p / ".claude/skills/tdd").symlink_to(twin / "agents/skills/tdd")
        foreign = p / ".claude/skills/someone-elses"
        foreign.symlink_to(p.parent / "gone")
        (root / "AGENTS.md").write_text("# Default\n")
        self.onboarding.write_text(f'operating_model = "{root}/AGENTS.md"\n{self.onboarding.read_text()}')
        (self.onboarding.parent / "lanes").mkdir()
        (self.onboarding.parent / "lanes/ann1-project.toml").write_text('repository = "o/project"\n')
        # The box user's shell, bash, reads its startup file under the run's HOME.
        self.env.update(HOME=str(p), SHELL="/bin/bash")
        (p / ".bashrc").write_text(f"export OCTO_LITE_OPERATING_MODEL={root}/AGENTS.md\n")
        r = self.check("--project", str(checkout))
        self.assertEqual(r.returncode, 1, r.stderr)
        named = [re.fullmatch(r"((?:(?!; fix: ).)+?)(?::| \()(?:(?!; fix: ).)*; fix: ((?:(?!; fix: ).)+)",
                              line).groups()
                 for line in r.stderr.splitlines()]
        one_command = ["missing link", "bad link", "dangling legacy link",
                       "stale link", "pinned skill linked from two clones", "missing command-time hook",
                       "prototype-video not installed", "Stageshow not installed",
                       "octo-lite's Herdr plugin not linked and enabled", "Herdr's own resume of agents on restart on"]
        self.assertCountEqual([problem for problem, _ in named], [
            *one_command, "missing source", "project skill named as one of octo-lite's own, not linked", "hook settings not readable as settings, left untouched",
            "gh missing", "missing X token", "lanes left to another repository's default operating model",
            "shell startup file exports an operating model"],
            r.stderr)
        for problem, step in named:
            if problem not in one_command:
                continue
            with self.subTest(problem=problem):
                command = re.fullmatch(r"`([^`]+)`", step)[1]
                argv = shlex.split(command)
                # Quoted as shlex quotes it, so no operator, redirection,
                # variable, or ~ is left for a shell to expand.
                self.assertEqual(shlex.join(argv), command)
                self.assertEqual(argv[:5], [os.path.realpath(self.installer), "--prefix", str(p.resolve()),
                                            "--state-home", f"{p.resolve()}/.local/state"])
        self.assertIn(f"dangling link (not ours): {foreign}", r.stdout)

    def test_check_at_a_missing_prefix_creates_nothing(self):
        # spec/domains/install.spec.html#install-check: reads the box, changes nothing
        shutil.rmtree(self.prefix)
        r = self.check()
        self.assertIn(f"missing link: {self.prefix}/", r.stderr)
        self.assertFalse(os.path.lexists(self.prefix), "check created the prefix")

    def test_check_output_says_checked(self):
        """--check says 'checked', plain install says 'installed' (F-D7)."""
        r = subprocess.run([str(INSTALLER), "--prefix", str(self.prefix)],
                           capture_output=True, text=True, env=self.env)
        self.assertIn("installed", r.stdout)
        r = subprocess.run([str(INSTALLER), "--prefix", str(self.prefix), "--check"],
                           capture_output=True, text=True, env=self.env)
        self.assertIn("checked", r.stdout)


class AfterPullTest(unittest.TestCase):
    """A host fast-forwards an installed clone, then runs the published
    after_pull argv with no shell, or no host does and a lane owner spawns a
    worker (spec/domains/install.spec.html#install-after-pull)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.prefix = base / "prefix"
        self.onboarding = self.prefix / ".local/state/octo-lite/onboarding.toml"
        # skillfile fetches Stageshow's pin into the checkout it runs in, npm ci
        # installs the dependencies of the folder it runs in, and npm finds each
        # one's browser installed. Herdr is faked, its Claude started as
        # tests/test_herdr.py starts it; jq is the box's own, which herdr-spawn
        # and the fake parse with.
        self.bin = base / "bin"
        self.bin.mkdir()
        browser = base / "browser"
        browser.mkdir()
        (browser / "INSTALLATION_COMPLETE").touch()
        skillfile = "#!/bin/sh\nmkdir -p agents/skills/stageshow .skillfile/cache/skills/stageshow\n"
        npm = ('#!/bin/sh\n[ "$1" != ci ] || { mkdir -p node_modules && echo {} >node_modules/.package-lock.json; }\n'
               f"echo '  Install location:    {browser}'\n")
        # Herdr's plugin commands are its floor stand-in's.
        herdr = FAKE_HERDR.replace("set -eu\n", f'set -eu\n[[ "$1" != plugin ]] || exec {FLOORS / "herdr"} "$@"\n', 1)
        for name, body in (("skillfile", skillfile), ("npm", npm), ("herdr", herdr)):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        (self.bin / "jq").symlink_to(shutil.which("jq"))
        self.env = {**os.environ, **fake_herdr_env(self, base),
                    "PATH": f"{self.bin}:{FLOORS}:{os.environ['PATH']}", "HOME": str(self.prefix),
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                    # The box's git settings, such as commit signing, stay out.
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        # State and spawned scratch folders go in the test home, never the box's,
        # and a spawn takes no operating model but the test's.
        self.env.pop("XDG_STATE_HOME", None)
        self.env.pop("OCTO_LITE_OPERATING_MODEL", None)
        self.upstream = base / "upstream"
        (self.upstream / "scripts").mkdir(parents=True)
        (self.upstream / "agents").mkdir()
        (self.upstream / "agents/role.md").write_text("role\n")
        (self.upstream / "package-lock.json").write_text("{}")
        shutil.copy2(INSTALLER, self.upstream / "scripts/install-octo-lite")
        shutil.copy2(ROOT / "scripts/x-search", self.upstream / "scripts/x-search")  # the X token's check
        shutil.copy2(ROOT / "scripts/octo-lite-state", self.upstream / "scripts/octo-lite-state")  # a repository's key
        shutil.copy2(ROOT / "scripts/octo-lite-aside-route", self.upstream / "scripts/octo-lite-aside-route")  # the route it links
        shutil.copy2(ROOT / "scripts/octo-lite-lock", self.upstream / "scripts/octo-lite-lock")  # its doctor read
        self.git(self.upstream, "init", "-q", "-b", "main")
        self.commit("installer")
        self.clone = base / "clone"
        self.git(base, "clone", "-q", str(self.upstream), str(self.clone))
        give_keys(self.prefix)
        self.run_ok([str(self.clone / "scripts/install-octo-lite"), "--prefix", str(self.prefix)])
        # upstream ships a new helper; the host fast-forwards the clone
        helper = self.upstream / "scripts/new-helper"
        helper.write_text("#!/bin/sh\n")
        helper.chmod(0o755)
        self.commit("new helper")
        self.git(self.clone, "pull", "-q", "--ff-only")
        self.linked = self.prefix / ".local/bin/new-helper"

    def git(self, cwd, *args):
        subprocess.run(["git", "-C", str(cwd), *args], check=True, env=self.env)

    def commit(self, message):
        self.git(self.upstream, "add", "-A")
        self.git(self.upstream, "commit", "-q", "-m", message)

    def run_ok(self, argv):
        r = subprocess.run(argv, capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def after_pull(self):
        argv = tomllib.loads(self.onboarding.read_text())["after_pull"]
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, env=self.env)

    def check(self, onboarding=None):
        argv = tomllib.loads((onboarding or self.onboarding).read_text())["check"]
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, env=self.env)

    def test_published_check_passes_on_a_box_with_no_problem(self):
        # spec/domains/install.spec.html#acceptance-check-published
        project = (self.prefix.parent / "project").resolve()
        (project / "skills/house").mkdir(parents=True)
        (project / "skills/house/SKILL.md").write_text("---\nname: house\n---\n")
        (project / "AGENTS.md").write_text("Repo skills: skills/house\n")
        installer = str(self.clone / "scripts/install-octo-lite")
        self.run_ok([installer, "--prefix", str(self.prefix), "--project", str(project)])
        self.assertEqual(tomllib.loads(self.onboarding.read_text())["check"], [
            installer, "--check", "--prefix", str(self.prefix), "--state-home", str(self.onboarding.parents[1]),
            "--project", str(project)])
        r = self.check()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("octo-lite links checked", r.stdout)

    def test_published_check_passes_in_a_home_whose_path_holds_a_quote_and_a_backslash(self):
        # spec/domains/install.spec.html#acceptance-onboarding-any-path
        home = self.prefix.parent / 'ho"me\\x'
        give_keys(home)
        self.run_ok([str(self.clone / "scripts/install-octo-lite"), "--prefix", str(home)])
        onboarding = home / ".local/state/octo-lite/onboarding.toml"
        r = self.check(onboarding)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        wake = tomllib.loads((home / ".local/state/spec-chat/hosting/default/providers/wake.toml").read_text())
        self.assertEqual(wake["check"][0], str(home / ".local/bin/herdr-wake"))

    def test_published_doctor_read_names_a_job_in_a_home_whose_path_holds_a_quote_and_a_backslash(self):
        # spec/domains/install.spec.html#acceptance-doctor-published: the host
        # runs it as the doctor does, in the clone, with no shell, its own
        # HOME and no XDG_STATE_HOME naming that home
        home = self.prefix.parent / 'ho"me\\x'
        give_keys(home)
        self.run_ok([str(self.clone / "scripts/install-octo-lite"), "--prefix", str(home)])
        argv = tomllib.loads((home / ".local/state/octo-lite/onboarding.toml").read_text())["doctor"]
        mark = home / "job"
        command = ["sh", "-c", 'touch "$0.ran"; until [ -e "$0.end" ]; do sleep 0.02; done', str(mark)]
        env = {k: v for k, v in self.env.items() if k != "BOX_HEAVY_CORES"}  # never inside the suite's own job
        job = subprocess.Popen([str(self.clone / "scripts/octo-lite-lock"), *command], cwd=home,
                               env={**env, "XDG_STATE_HOME": str(home / ".local/state")},
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(job.wait, 30)
        self.addCleanup(Path(f"{mark}.end").touch)
        deadline = time.monotonic() + 30
        while not Path(f"{mark}.ran").exists():
            self.assertLess(time.monotonic(), deadline, "the heavy job never ran")
            time.sleep(0.02)
        r = subprocess.run(argv, cwd=self.clone, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        lines = r.stdout.splitlines()
        for line in lines:
            parts = DOCTOR.fullmatch(line)
            self.assertTrue(parts and (parts[1] == "ok" or parts[5]), f"not a doctor line: {line}")
        named = f"ok box lock job running: {shlex.join(command)} in {os.path.realpath(home)}, on "
        self.assertEqual([line for line in lines if line.startswith(named)], [lines[1]], lines)

    def test_a_project_checkout_gone_or_without_agents_md_is_one_problem_and_the_check_goes_on(self):
        # spec/domains/install.spec.html#acceptance-check-lines
        checkout = self.prefix.parent / "project"
        checkout.mkdir()
        (checkout / "AGENTS.md").write_text("# project\n")
        self.run_ok([str(self.clone / "scripts/install-octo-lite"), "--prefix", str(self.prefix),
                     "--project", str(checkout)])
        foreign = self.prefix / ".claude/skills/someone-elses"
        foreign.symlink_to(self.prefix.parent / "gone")
        reinstall = install_command(self.clone / "scripts/install-octo-lite", self.prefix)[1:-1]
        fix = f"run `{reinstall} --project <the project's live main checkout>`"
        for gone in (checkout / "AGENTS.md", checkout):
            with self.subTest(gone=gone.name):
                gone.unlink() if gone.is_file() else gone.rmdir()
                r = self.check()
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stderr.splitlines(), [
                    f"project AGENTS.md not readable: {checkout.resolve()}/AGENTS.md; fix: {fix}"])
                self.assertIn("octo-lite links checked", r.stdout)
                self.assertIn(f"dangling link (not ours): {foreign}", r.stdout)
                self.assertIn("version floors:", r.stdout)

    def test_published_check_names_what_the_after_pull_step_fixes_until_it_runs(self):
        # spec/domains/install.spec.html#install-setup-check: the pulled clone's
        # own script checks, before the step and after it.
        r = self.check()
        fix = install_command(self.clone / "scripts/install-octo-lite", self.prefix)
        self.assertEqual((r.returncode, r.stderr), (1, f"missing link: {self.linked}; fix: {fix}\n"))
        self.assertEqual(self.after_pull().returncode, 0)
        r = self.check()
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_after_pull_passes_once_the_lane_worktree_it_was_installed_from_is_gone(self):
        # spec/domains/install.spec.html#acceptance-after-pull-worktree: the
        # worktree's install links the pulled helper from the worktree, at a
        # commit of its own, so a spawn between runs the main checkout's step.
        worktree = self.prefix.parent / "lane"
        self.git(self.clone, "worktree", "add", "-q", "-b", "lane", str(worktree))
        self.git(worktree, "commit", "-q", "--allow-empty", "-m", "lane")
        subprocess.run([str(worktree / "scripts/install-octo-lite"), "--prefix", str(self.prefix)],
                       capture_output=True, env=self.env)
        self.assertEqual(self.linked.resolve(), (worktree / "scripts/new-helper").resolve())
        self.started(self.spawn("w1"))
        self.git(self.clone, "worktree", "remove", "--force", str(worktree))
        r = self.after_pull()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.linked.resolve(), (self.clone / "scripts/new-helper").resolve())

    def test_after_pull_keeps_another_owners_dangling_link_at_a_path_it_does_not_link(self):
        # spec/domains/install.spec.html#install-collision: a peer's link into
        # its clone, since removed, though this clone has a file of that name.
        (self.clone / "AGENTS.md").write_text("# octo-lite\n")
        target = self.prefix.parent / "peer/AGENTS.md"
        link = self.prefix / ".codex/AGENTS.md"
        link.symlink_to(target)
        r = self.after_pull()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(os.readlink(link), str(target))
        self.assertIn(f"dangling link (not ours): {link}", r.stdout)

    def test_after_pull_keeps_another_owners_dangling_link_at_a_path_it_links(self):
        # spec/domains/install.spec.html#install-collision: a user's role and a
        # peer's helper, each into a folder since removed.
        role = self.prefix / ".claude/agents/role.md"
        role.unlink()
        planted = {role: self.prefix.parent / "dotfiles/agents/role.md",
                   self.linked: self.prefix.parent / "peer/scripts/new-helper"}
        for link, target in planted.items():
            link.symlink_to(target)
        r = self.after_pull()
        self.assertEqual(r.returncode, 1)
        installer = self.clone / "scripts/install-octo-lite"
        self.assertEqual(r.stderr.splitlines(), [
            f"bad link: {link} (occupied by symlink -> {target}); fix: "
            + install_command(installer, self.prefix, "--move-aside", link) for link, target in planted.items()])
        for link, target in planted.items():
            self.assertEqual(os.readlink(link), str(target))
            self.assertIn(f"dangling link (not ours): {link} -> {target}", r.stdout)

    def test_a_lane_worktrees_check_names_the_install_that_clears_its_lines(self):
        # spec/domains/install.spec.html#install-check: the check reads the
        # recorder in the worktree it ran from, and Stageshow there, else
        # main's, the box's.
        worktree = self.prefix.parent / "lane"
        self.git(self.clone, "worktree", "add", "-q", str(worktree))
        check = [str(worktree / "scripts/install-octo-lite"), "--check", "--prefix", str(self.prefix)]
        r = subprocess.run(check, capture_output=True, text=True, env=self.env)
        fix = install_command(worktree / "scripts/install-octo-lite", self.prefix)
        self.assertEqual(r.stderr.splitlines()[-1],
                         f"prototype-video not installed: browser driver not installed; fix: {fix}")
        self.assertNotIn("Stageshow not installed", r.stderr)
        self.run_ok(shlex.split(fix[1:-1]))
        r = subprocess.run(check, capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_after_pull_run_with_another_home_and_state_home_comes_onto_the_installed_box(self):
        # spec/domains/install.spec.html#acceptance-after-pull-other-home
        state = self.prefix / "xdg-state"
        self.env["XDG_STATE_HOME"] = str(state)
        self.run_ok([str(self.clone / "scripts/install-octo-lite")])
        onboarding = state / "octo-lite/onboarding.toml"
        helper = self.upstream / "scripts/later-helper"
        helper.write_text("#!/bin/sh\n")
        helper.chmod(0o755)
        self.commit("later helper")
        self.git(self.clone, "pull", "-q", "--ff-only")
        other = self.prefix.parent / "other-home"
        argv = tomllib.loads(onboarding.read_text())["after_pull"]
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           env={**self.env, "HOME": str(other), "XDG_STATE_HOME": str(other / "state")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.prefix / ".local/bin/later-helper").resolve(),
                         (self.clone / "scripts/later-helper").resolve())
        head = subprocess.run(["git", "-C", str(self.clone), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(tomllib.loads(onboarding.read_text())["commit"], head)
        self.assertFalse(other.exists())

    def set_model(self, model, *extra):
        # The published setter, run as a host runs it (install.spec.html#install-operating-model).
        argv = tomllib.loads(self.onboarding.read_text())["set_operating_model"]
        return subprocess.run([*argv, str(model), *map(str, extra)], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, env=self.env)

    def other_repository(self, name):
        # A clone of o/NAME, its origin as GitHub writes it.
        clone = self.prefix.parent / name
        self.git(self.prefix.parent, "init", "-q", str(clone))
        self.git(clone, "config", "remote.origin.url", f"git@github.com:o/{name}.git")
        origin_of(self.prefix.parent, f"git@github.com:o/{name}.git")
        return clone

    def lane(self, path, repository):
        # A lane record (octo-lite.spec.html#lane-record) under the box's state.
        record = self.onboarding.parent / path
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(f'owner = "w1:p1"\nrepository = "{repository}"\nissue = "ANN-1"\n')

    def handed(self):
        # What the last spawned Claude read as its every-role part and model.
        return Path(self.env["FAKE_START_ARGV"] + ".prompt").read_text()

    def part(self, name="w1"):
        # What a spawn hands agent name ahead of any operating model.
        return part_handed(self.env, name)

    def test_set_operating_model_is_the_model_a_spawn_given_none_starts_with(self):
        # spec/domains/install.spec.html#acceptance-set-operating-model: the
        # file is in a worktree of the clone's repository, whose key is its
        # origin as configured, a local path; the onboarding file holds another
        # repository's entry, the box's default, and the Aside rails' table.
        worktree = self.prefix.parent / "lane"
        self.git(self.clone, "worktree", "add", "-q", "--detach", str(worktree))
        model = self.model_in(worktree, "# Model\n")
        self.onboarding.write_text(f'operating_model = "{self.prefix}/default.md"\n{self.onboarding.read_text()}\n'
                                   '[operating_models]\n"o/other" = "/other/AGENTS.md"\n')
        before = tomllib.loads(self.onboarding.read_text())
        r = self.set_model(model)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(tomllib.loads(self.onboarding.read_text()),
                         {**before, "operating_models": {"o/other": "/other/AGENTS.md", str(self.upstream): str(model)}})
        self.started(self.spawn("w1"))
        self.assertEqual(self.handed(), self.part() + "\n# Model\n")

    def test_set_operating_model_of_a_file_in_no_repository_records_nothing(self):
        # spec/domains/install.spec.html#install-operating-model
        loose = self.model_in(self.prefix, "# Loose\n")
        text = self.onboarding.read_text()
        r = self.set_model(loose)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(str(loose), r.stderr)
        self.assertEqual(self.onboarding.read_text(), text)

    def test_set_operating_model_in_another_repository_keeps_this_ones(self):
        # spec/domains/install.spec.html#acceptance-set-operating-model-other
        model = self.model_in(self.lane_worktree(), "# Model\n")
        self.started(self.spawn("w1", "--operating-model", str(model)))
        other = self.prefix.parent / "other"
        self.git(self.prefix.parent, "init", "-q", str(other))
        self.git(other, "config", "remote.origin.url", "git@github.com:o/other.git")
        others = self.model_in(other, "# Other\n")
        r = self.set_model(others)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.started(self.spawn("w2"))
        self.assertEqual(self.handed(), self.part("w2") + "\n# Model\n")
        self.assertEqual(tomllib.loads(self.onboarding.read_text())["operating_models"],
                         {str(self.upstream): str(model), "o/other": str(others)})

    def test_set_operating_model_with_a_clone_of_another_repository_is_its_model_too(self):
        # spec/domains/install.spec.html#acceptance-set-operating-model-shared:
        # the file is from a clone of o/other, whose lanes start with it.
        other = self.other_repository("other")
        shared = self.model_in(other, "# Shared\n")
        self.assertEqual(self.set_model(shared).returncode, 0)
        r = self.set_model(shared, "--project", self.clone)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.started(self.spawn("w1"))
        self.assertEqual(self.handed(), self.part() + "\n# Shared\n")
        self.assertEqual(tomllib.loads(self.onboarding.read_text())["operating_models"],
                         {"o/other": str(shared), str(self.upstream): str(shared)})

    def test_clearing_the_default_starts_a_repository_with_no_model_of_its_own_with_none(self):
        # spec/domains/install.spec.html#acceptance-clear-operating-model: the
        # box keeps a default and o/other's own; this repository keeps none.
        default = self.model_in(self.prefix.parent, "# Default\n")
        others = self.model_in(self.other_repository("other"), "# Other\n")
        kept = f'{self.onboarding.read_text()}\n[operating_models]\n"o/other" = "{others}"\n\n[consent]\npush = true\n'
        self.onboarding.write_text(f'operating_model = "{default}"\n{kept}')
        r = subprocess.run([str(self.clone / "scripts/install-octo-lite"), "--prefix", str(self.prefix),
                            "--clear-operating-model"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           env=self.env)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.onboarding.read_text(), kept)
        spawn = self.spawn("w1")
        out, err = spawn.communicate()
        self.assertEqual(spawn.returncode, 0, err)
        self.assertIn("operating_model=none", out)
        self.assertEqual(self.handed(), self.part())

    def test_check_names_an_open_lanes_repository_left_to_another_repositorys_default(self):
        # spec/domains/install.spec.html#acceptance-check-operating-model: lanes
        # of every Herdr session; o/kept keeps o/default's file as its own, an
        # archived lane is closed, and o/default's lanes take their own file.
        self.assertEqual(self.after_pull().returncode, 0)
        default = self.model_in(self.other_repository("default"), "# Default\n")
        text = self.onboarding.read_text()
        self.onboarding.write_text(f'operating_model = "{default}"\n{text}\n[operating_models]\n"o/kept" = "{default}"\n')
        self.lane("lanes/ann1-project.toml", "O/Project")
        self.lane("lanes/ann2-default.toml", "o/default")
        self.lane("lanes/archive/ann3-closed.toml", "o/closed")
        self.lane("sessions/two/lanes/ann4-second.toml", "o/second")
        self.lane("sessions/two/lanes/ann5-kept.toml", "o/kept")
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stderr)
        installer = self.clone / "scripts/install-octo-lite"
        set_model = install_command(installer, self.prefix, "--operating-model")[:-1]
        clear = install_command(installer, self.prefix, "--clear-operating-model")
        self.assertEqual(r.stderr.splitlines(), [
            f"lanes left to another repository's default operating model: {repo} ({default}); fix: record"
            f" {repo}'s own with {set_model} <its file> --project <a clone of {repo}>`, or clear the default"
            f" with {clear}" for repo in ("o/project", "o/second")])
        # project rule #acceptance-update-keeps-box: the after-pull step leaves it out
        r = self.after_pull()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.run_ok(shlex.split(clear[1:-1]))
        r = self.check()
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_check_names_a_recorded_model_whose_file_is_gone(self):
        # spec/domains/install.spec.html#acceptance-check-model-gone,
        # #install-operating-model-check: the box's default, then a
        # repository's entry; the default's fix clears it.
        self.assertEqual(self.after_pull().returncode, 0)
        text = self.onboarding.read_text()
        gone, kept = self.prefix / "gone.md", self.model_in(self.prefix, "# Kept\n")
        self.onboarding.write_text(f'operating_model = "{gone}"\n{text}\n[operating_models]\n'
                                   f'"o/gone" = "{gone}"\n"o/kept" = "{kept}"\n')
        self.lane("lanes/ann1-project.toml", "o/project")
        installer = self.clone / "scripts/install-octo-lite"
        set_model = install_command(installer, self.prefix, "--operating-model")[:-1]
        clear = install_command(installer, self.prefix, "--clear-operating-model")
        entry = (f"recorded operating model gone: {gone} (o/gone); fix: record o/gone's again with {set_model}"
                 " <its file> --project <a clone of o/gone>`")
        r = self.check()
        self.assertEqual((r.returncode, r.stderr.splitlines()), (1, [entry, f"default operating model gone: {gone}; fix: {clear}"]))
        # project rule #acceptance-update-keeps-box: the after-pull step leaves it out
        r = self.after_pull()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.run_ok(shlex.split(clear[1:-1]))
        r = self.check()
        self.assertEqual((r.returncode, r.stderr.splitlines()), (1, [entry]))

    def test_check_says_a_box_keeps_no_default_model(self):
        # spec/domains/install.spec.html#acceptance-check-no-default-model
        said = "no default operating model: an agent starts without one when its repository keeps none"
        self.assertNotIn(said, self.after_pull().stdout)
        r = self.check()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn(said, r.stdout)
        default = self.model_in(self.prefix, "# Default\n")
        self.onboarding.write_text(f'operating_model = "{default}"\n{self.onboarding.read_text()}')
        r = self.check()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertNotIn(said, r.stdout)

    def test_check_names_a_shell_startup_file_that_exports_an_operating_model(self):
        # spec/domains/install.spec.html#acceptance-check-shell-model: the box
        # user's shell is bash, started as a pane's shell starts, under the
        # run's HOME, whose .bashrc exports one repository's file into every
        # pane; the check's own environment carries a lane's hand-over, which
        # the shell never sees.
        self.assertEqual(self.after_pull().returncode, 0)
        model = self.model_in(self.other_repository("other"), "# Other\n")
        self.env.update(SHELL="/bin/bash", OCTO_LITE_OPERATING_MODEL=f"{self.prefix}/lane.md",
                        OCTO_LITE_OPERATING_MODEL_HANDED=f"o/lane:{self.prefix}/lane.md")
        rc = self.prefix / ".bashrc"
        rc.write_text(f"echo hello\nexport OCTO_LITE_OPERATING_MODEL={model}\n")
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines(), [
            f"shell startup file exports an operating model: OCTO_LITE_OPERATING_MODEL={model}; fix: remove the export"
            " from /etc/bash.bashrc or ~/.bashrc, or a file they source"])
        # project rule #acceptance-update-keeps-box: the after-pull step leaves it out
        r = self.after_pull()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        rc.unlink()
        r = self.check()
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_a_spawn_after_a_pull_starts_with_the_boxs_default_model(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-default,
        # install.spec.html#acceptance-update-keeps-box: an older install kept
        # one model for the box, now its default, and none of a repository's own.
        default = self.model_in(self.prefix, "# Default\n")
        self.onboarding.write_text(f'{self.onboarding.read_text()}operating_model = "{default}"\n')
        r = self.after_pull()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.started(self.spawn("w1"))
        self.assertEqual(self.handed(), self.part() + "\n# Default\n")
        state = tomllib.loads(self.onboarding.read_text())
        self.assertEqual((state["operating_model"], state.get("operating_models")), (str(default), None))

    def spawn(self, name, *extra):
        return subprocess.Popen(
            [str(SPAWN), "--workspace", "w1", "--name", name, "--label", name,
             "--cwd", str(self.clone), "--role", "implementer", *extra, "--", "claude"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=self.env)

    def started(self, spawn):
        out, err = spawn.communicate()
        self.assertEqual(spawn.returncode, 0, err)
        self.assertIn("name=", out)
        return err

    def plant_leftover(self):
        leftover = self.prefix / "elsewhere"
        leftover.write_text("")
        self.linked.symlink_to(leftover)

    def test_after_pull_links_the_new_helper(self):
        r = self.after_pull()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.linked.resolve(), (self.clone / "scripts/new-helper").resolve())

    def test_after_pull_passes_on_a_box_without_a_key(self):
        # spec/domains/install.spec.html#acceptance-x-token-after-pull
        (self.prefix / ".config/workbench/x.env").unlink()
        r = self.after_pull()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertNotIn("X token", r.stdout)

    def test_after_pull_fails_naming_the_failed_check_with_the_command_that_fixes_it(self):
        # spec/domains/install.spec.html#acceptance-after-pull-fail
        self.plant_leftover()
        r = self.after_pull()
        self.assertNotEqual(r.returncode, 0)
        fix = install_command(self.clone / "scripts/install-octo-lite", self.prefix, "--move-aside", self.linked)
        self.assertEqual(r.stderr.splitlines(), [
            f"bad link: {self.linked} (occupied by symlink -> {self.prefix / 'elsewhere'}); fix: {fix}"])
        self.run_ok(shlex.split(fix[1:-1]))
        self.assertEqual(self.after_pull().returncode, 0)

    def test_a_box_set_up_before_the_restart_in_herdr_gets_it_at_the_next_spawn(self):
        # spec/domains/install.spec.html#acceptance-herdr-restore-after-pull,
        # #acceptance-update-keeps-box: set up before, Herdr held neither
        shutil.rmtree(self.prefix / ".config/herdr")
        self.started(self.spawn("w1"))
        env = {**self.env, "XDG_CONFIG_HOME": str(self.prefix / ".config")}
        plugins = json.loads(subprocess.run([str(self.bin / "herdr"), "plugin", "list", "--json"], env=env,
                                            capture_output=True, text=True, check=True).stdout)["result"]["plugins"]
        self.assertEqual([(p["plugin_root"], p["enabled"]) for p in plugins],
                         [(os.path.realpath(self.clone / "herdr-plugin"), True)])
        config = tomllib.loads((self.prefix / ".config/herdr/config.toml").read_text())
        self.assertIs(config["session"]["resume_agents_on_restore"], False)

    def test_spawn_runs_the_after_pull_step_and_starts(self):
        # spec/domains/install.spec.html#acceptance-after-pull-spawn
        self.started(self.spawn("w1"))
        self.assertEqual(self.linked.resolve(), (self.clone / "scripts/new-helper").resolve())
        head = subprocess.run(["git", "-C", str(self.clone), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(tomllib.loads(self.onboarding.read_text())["commit"], head)

    def model_in(self, folder, text):
        model = folder / "AGENTS.md"
        model.write_text(text)
        return model.resolve()

    def lane_worktree(self):
        # A lane worktree of the clone, so a model in it is from a clone of the
        # spawn's repository, which a spawn given it keeps
        # (herdr-transport.spec.html#roles-operating-model).
        worktree = self.prefix.parent / "lane"
        self.git(self.clone, "worktree", "add", "-q", "--detach", str(worktree))
        return worktree

    def test_every_install_run_keeps_each_repositorys_operating_model_and_drops_consent(self):
        # spec/domains/install.spec.html#acceptance-install-no-consent-kept,
        # #install-onboarding: the box's default an older install kept, the
        # model a spawn was given, kept as its repository's, and consent
        # answers refusing push an older install kept beside them. The
        # after-pull step drops the answers and keeps both models, as a plain
        # run and an onboarding run after it do.
        installer = [str(self.clone / "scripts/install-octo-lite"), "--prefix", str(self.prefix)]
        default = self.model_in(self.prefix.parent, "# Default\n")
        self.onboarding.write_text(f'{self.onboarding.read_text()}operating_model = "{default}"\n')
        model = self.model_in(self.lane_worktree(), "# Model\n")
        self.started(self.spawn("w1", "--operating-model", str(model)))
        self.onboarding.write_text(self.onboarding.read_text().replace(
            "[operating_models]", "[consent]\npush = false\npull_request = false\nissues = false\n\n[operating_models]"))
        state = tomllib.loads(self.onboarding.read_text())
        self.assertEqual(state["consent"]["push"], False)
        kept = {"operating_model": str(default), "operating_models": {str(self.upstream): str(model)}}
        for argv in (state["after_pull"], installer, [*installer, "--onboard"]):
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 0, r.stderr)
            state = tomllib.loads(self.onboarding.read_text())
            self.assertEqual({key: state.get(key) for key in kept}, kept)
            self.assertEqual((state.get("consent"), state["status"]), (None, "done"))

    def test_a_spawn_keeps_its_model_on_a_box_installed_before_set_operating_model(self):
        # spec/domains/install.spec.html#install-operating-model: the step the
        # moved clone runs publishes the writer the older install did not; the
        # model, from a lane worktree of the spawn's repository, is kept as its.
        text = self.onboarding.read_text()
        self.onboarding.write_text(re.sub(r"(?m)^set_operating_model = .*\n", "", text))
        model = self.model_in(self.lane_worktree(), "# Model\n")
        self.started(self.spawn("w1", "--operating-model", str(model)))
        self.assertEqual(tomllib.loads(self.onboarding.read_text())["operating_models"], {str(self.upstream): str(model)})

    def test_a_failing_step_is_printed_by_the_first_spawn_only(self):
        # spec/domains/install.spec.html#acceptance-after-pull-spawn-fail
        self.plant_leftover()
        first = self.started(self.spawn("w1"))
        second = self.started(self.spawn("w2"))
        self.assertRegex(first, f"bad link: {self.linked} .*; fix: ")
        self.assertNotIn("bad link", second)

    def test_a_failed_stageshow_fetch_fails_the_step_and_the_spawn_prints_it(self):
        # The pulled pin cannot be fetched; the last install's Stageshow stays.
        (self.bin / "skillfile").write_text("#!/bin/sh\nexit 1\n")
        named = "Stageshow not installed: skillfile install failed; fix: "
        self.assertIn(named, self.started(self.spawn("w1")))
        r = self.after_pull()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn(named, r.stderr.splitlines()[-1])

    def with_a_declared_skill_gone(self):
        project = self.prefix.parent / "project"
        project.mkdir()
        (project / "AGENTS.md").write_text("Repo skills: skills/gone\n")
        text = self.onboarding.read_text()
        self.onboarding.write_text(text.replace("]\ncheck", f', "--project", "{project}"]\ncheck', 1))
        return f"missing source: {project}/skills/gone; fix: "

    def test_a_declared_skill_gone_fails_the_step_only_once_it_is_done(self):
        named = self.with_a_declared_skill_gone()
        r = self.after_pull()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn(named, r.stderr)
        self.assertIn("version floors", r.stdout)

    def test_after_pull_names_each_problem_once(self):
        """Install and verify are one pass: a problem both would name, a
        declared skill gone or Stageshow neither fetched nor installed, and a
        link not ours, is one line of the step's error output."""
        named = self.with_a_declared_skill_gone()
        (self.bin / "skillfile").write_text("#!/bin/sh\nexit 1\n")
        shutil.rmtree(self.clone / "agents/skills/stageshow/node_modules")
        (self.prefix / ".claude/skills/not-ours").symlink_to(self.prefix.parent / "gone")
        r = self.after_pull()
        self.assertEqual(r.returncode, 1, r.stderr)
        lines = r.stderr.splitlines()
        for start in (named, "Stageshow not installed"):
            self.assertEqual(1, sum(line.startswith(start) for line in lines), r.stderr)
        self.assertEqual(len(lines), len(set(lines)), r.stderr)
        self.assertEqual(1, r.stdout.count("dangling link (not ours)"), r.stdout)

    def with_a_default_model(self):
        # So a spawn given none has nothing to say of its model.
        default = self.model_in(self.prefix, "# Default\n")
        self.onboarding.write_text(f'operating_model = "{default}"\n{self.onboarding.read_text()}')

    def test_a_declared_skill_gone_is_printed_by_the_first_spawn_only(self):
        named = self.with_a_declared_skill_gone()
        self.with_a_default_model()
        self.assertIn(named, self.started(self.spawn("w1")))
        self.assertEqual(self.started(self.spawn("w2")), "")

    def stand_in(self, name, body):
        """A stand-in for command NAME that runs BODY, then the real one."""
        real = shutil.which(name, path=self.env["PATH"])
        (self.bin / name).write_text(f'#!/bin/bash\n{body}\nexec {real} "$@"\n')
        (self.bin / name).chmod(0o755)

    def test_a_model_set_while_an_install_runs_is_kept(self):
        # spec/domains/install.spec.html#install-onboarding,
        # ANN-2053: the install is held between its read of the onboarding file
        # and its rewrite, as it asks git for the clone's commit.
        at, gate = self.prefix / "at", self.prefix / "gate"
        self.addCleanup(gate.touch)
        self.stand_in("git", f'[[ "$*" != *" rev-parse HEAD" ]] || {{ touch "{at}"; until [[ -e "{gate}" ]]; do sleep 0.05; done; }}')
        model = self.model_in(self.prefix, "# Lane\n")
        project = self.other_repository("lane")
        run = lambda *argv: subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, env=self.env)
        def until(check, what):
            for _ in range(2400):
                if check():
                    return
                time.sleep(0.05)
            self.fail(f"never {what}")
        state = tomllib.loads(self.onboarding.read_text())
        install = run(str(self.clone / "scripts/install-octo-lite"), "--prefix", str(self.prefix))
        until(at.exists, "read the onboarding file")
        setter = run(*state["set_operating_model"], str(model), "--project", str(project))
        def waits():
            children = Path(f"/proc/{setter.pid}/task/{setter.pid}/children").read_text().split()
            return any(Path(f"/proc/{c}/cmdline").read_bytes().startswith(b"flock\0") for c in children)
        until(lambda: setter.poll() is not None or waits(), "set the model or waited for the install")
        gate.touch()
        self.assertEqual((install.wait(), setter.wait()), (0, 0))
        self.assertEqual(list(tomllib.loads(self.onboarding.read_text())["operating_models"].values()), [str(model)])

    def test_a_spawns_step_writes_under_the_lock_the_spawn_holds(self):
        # ANN-2053: the installer, which the spawn runs holding the file's
        # lock, never waits for it, and no process either leaves holds it.
        refused = self.prefix / "refused"
        self.stand_in("flock", f'/usr/bin/flock "$@" || {{ rc=$?; echo "$*" >>"{refused}"; exit $rc; }}; exit 0')
        self.started(self.spawn("w1"))
        self.assertTrue(self.linked.exists(), "the step never ran")
        self.assertFalse(refused.exists(), "the step waited for its own spawn's lock")
        self.assertEqual(subprocess.run(["/usr/bin/flock", "-n", str(self.onboarding), "true"]).returncode, 0)

    def test_parallel_spawns_run_the_step_once(self):
        # An owner spawns several workers at once: one runs the step, the
        # others wait for it and find the clone current.
        log, wrapper = self.prefix / "steps.log", self.prefix / "step"
        wrapper.write_text(f'#!/bin/sh\necho run >>"{log}"\nsleep 1\nexec "$@"\n')
        wrapper.chmod(0o755)
        self.with_a_default_model()
        text = self.onboarding.read_text()
        self.onboarding.write_text(text.replace("after_pull = [", f'after_pull = ["{wrapper}", ', 1))
        for spawn in [self.spawn(f"w{i}") for i in range(3)]:
            self.assertEqual(self.started(spawn), "")
        self.assertEqual(log.read_text(), "run\n")
        self.assertEqual(self.linked.resolve(), (self.clone / "scripts/new-helper").resolve())


if __name__ == "__main__":
    unittest.main()
