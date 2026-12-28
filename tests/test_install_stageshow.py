"""The installer fetches the pinned Stageshow skill, never committing it, and a
failed fetch installs everything else, then fails naming it with its fix; the
check names every problem with its fix. Spec: spec/domains/install.spec.html
#install-peers and #install-check; criteria #acceptance-pinned-install,
#acceptance-pinned-install-fail, #acceptance-pinned-no-skillfile, and
#acceptance-check-all; a fetch rides out a short server error and fails at once
on any other: #acceptance-pinned-server-error, #acceptance-pinned-server-down,
and #acceptance-pinned-wrong-pin; and every install run passes as the first, each skill
folder holding only its tracked files: #install-recorder,
#acceptance-install-again, and #acceptance-after-pull-recorder-deps. Stageshow
gets octo-lite's patch, after a pull too, and its driver's Chromium, which
--check names when missing, and no browser install removes another lane's
browser: #install-stageshow-browser, #acceptance-check-no-browser, and
#acceptance-browser-install-keeps. A lane worktree that linked main's packages
passes the check, reading main's Stageshow: spec/domains/disk.spec.html
#share-link. skillfile, npm, and sleep are stubbed: nothing fetches or waits."""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_install_keys import give_keys, install_command

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install-octo-lite"
OFFLINE = f"{ROOT / 'tests' / 'offline-bin'}"
# Runtime tools stubbed at their floors: a verifying run finds them on any box.
FLOORS = ROOT / "tests" / "floor-bin"
SKILL_DIRS = (".claude/skills", ".codex/skills", ".agents/skills")
PIN = re.search(r"^github\s+skill\s+stageshow\s+benjitaylor/skills@(\w+)\s+stageshow$",
                (ROOT / "Skillfile").read_text(), re.M).group(1)

# skillfile's observable contract, as skillfile 1.9.2 behaves: `skillfile
# install` fetches each pin of Skillfile.lock into .skillfile/cache, here from
# the stand-in GitHub's tree at that sha, again whenever the lock's sha differs
# from the cached one, and deploys each file of it missing from agents/skills,
# applying its patch in .skillfile/patches as git apply does, leaving files it
# already deployed unchanged, across pin changes too. A patch that no longer
# applies records .skillfile/conflict and fails it, leaving the file missing, or
# on a fresh deploy no Stageshow folder; while that conflict stands, it fails
# at once. Each ask of the stand-in GitHub for a pin is logged in its asked file;
# each line of its answers file is the error it gives one ask, in turn, and a
# commit it lacks gets skillfile's own words for one.
SKILLFILE = """#!/usr/bin/env python3
import json, shutil, subprocess, sys
from pathlib import Path
assert sys.argv[1:] == ["install", "-q"], sys.argv
if Path(".skillfile/conflict").exists():
    sys.exit("error: pending conflict")
pin = json.loads(Path("Skillfile.lock").read_text())["github/skill/stageshow"]
cache, skill = Path(".skillfile/cache/skills/stageshow"), Path("agents/skills/stageshow")
meta = cache / ".meta"
if not meta.exists() or json.loads(meta.read_text())["sha"] != pin["sha"]:
    github = Path(__file__).parents[1] / "github"
    with (github / "asked").open("a") as asked:
        asked.write(pin["sha"] + "\\n")
    answers = github / "answers"
    error, _, rest = (answers.read_text() if answers.exists() else "").partition("\\n")
    if error:
        answers.write_text(rest)
        sys.exit(error)
    if not (github / pin["sha"]).exists():
        sys.exit("error: failed to list directory benjitaylor/skills/stageshow: 4xx error")
    shutil.rmtree(cache, ignore_errors=True)
    shutil.copytree(github / pin["sha"], cache)
    meta.write_text(json.dumps(pin))
fresh = not skill.exists()
for upstream in cache.rglob("*"):
    rel = upstream.relative_to(cache)
    if upstream.is_dir() or (skill / rel).exists():
        continue
    (skill / rel).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(upstream, skill / rel)
    patch = Path(".skillfile/patches/skills/stageshow", f"{rel}.patch").resolve()
    if patch.exists() and subprocess.run(["git", "apply", patch], cwd=skill).returncode:
        (skill / rel).unlink()
        if fresh:
            shutil.rmtree(skill)
        Path(".skillfile/conflict").write_text(str(rel))
        sys.exit(f"error: patch for {rel} does not apply")
"""
# npm ci installs the lockfile's packages and records them in node_modules;
# npm exec runs a driver's browser install, a Chromium named for the folder it
# runs in, or with --dry-run lists where that goes. Unless told to skip it, the
# install removes each browser no driver it installed for names, as
# Playwright's does.
NPM = """#!/bin/sh
echo "$PWD $*" >>"{log}"
browser="$PLAYWRIGHT_BROWSERS_PATH/chromium-${{PWD##*/}}"
case "$*" in
  ci\\ *) mkdir -p node_modules/playwright-core && echo '{{}}' >node_modules/.package-lock.json ;;
  "exec -- playwright-core install --dry-run chromium") echo "  Install location:    $browser" ;;
  "exec -- playwright-core install chromium")
    mkdir -p "$browser" "$PLAYWRIGHT_BROWSERS_PATH/.links"
    touch "$browser/INSTALLATION_COMPLETE" "$PLAYWRIGHT_BROWSERS_PATH/.links/${{browser##*/}}"
    [ -n "$PLAYWRIGHT_SKIP_BROWSER_GC" ] || for b in "$PLAYWRIGHT_BROWSERS_PATH"/*; do
      [ -e "$PLAYWRIGHT_BROWSERS_PATH/.links/${{b##*/}}" ] || rm -rf "$b"
    done ;;
esac
exit 0
"""

PATCH = ".skillfile/patches/skills/stageshow/scripts/browser.mjs.patch"

# The one file in scripts/ that is no command: the scripts beside it import it.
# Any other must be linked, so one that loses its executable bit fails here.
NO_COMMAND = {"octo_handoffs.py"}


def browser_patch(line):
    """A real diff adding LINE to the stub's upstream browser.mjs."""
    return "".join(difflib.unified_diff(["upstream\n"], ["upstream\n", line],
                                        "a/scripts/browser.mjs", "b/scripts/browser.mjs"))


def run(argv, env, cwd=None):
    return subprocess.run(argv, capture_output=True, text=True, env=env, cwd=cwd)


class CloneCase(unittest.TestCase):
    """A fresh clone carrying this clone's installer, Skillfile, lock, and
    ignores, and the round video recorder's stand-in folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.prefix = base / "prefix"
        give_keys(self.prefix)
        self.npm_log = base / "npm.log"
        self.bindir = bindir = base / "bin"
        bindir.mkdir()
        self.sleep_log = base / "sleep.log"
        for name, body in (("skillfile", SKILLFILE), ("npm", NPM.format(log=self.npm_log)),
                           ("sleep", f'#!/bin/sh\necho "$1" >>"{self.sleep_log}"\n')):
            (bindir / name).write_text(body)
            (bindir / name).chmod(0o755)
        self.github = base / "github"
        self.upstream_at(PIN)
        self.browsers = base / "browsers"
        self.env = {**os.environ, "PATH": f"{bindir}:{FLOORS}:{os.environ['PATH']}",
                    "PLAYWRIGHT_BROWSERS_PATH": str(self.browsers),
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        upstream = base / "upstream"
        scripts = [str(path.relative_to(ROOT)) for path in (ROOT / "scripts").iterdir() if path.is_file()]
        patches = [str(path.relative_to(ROOT)) for path in (ROOT / ".skillfile/patches").rglob("*.patch")]
        for rel in (*scripts, *patches, ".gitignore", "Skillfile", "Skillfile.lock"):
            (upstream / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, upstream / rel, follow_symlinks=False)
        (upstream / PATCH).write_text(browser_patch("patched\n"))
        (upstream / "agents").mkdir()
        (upstream / "agents/role.md").write_text("role\n")
        for name in ("package.json", "package-lock.json"):
            (upstream / name).write_text("{}")
        recorder = upstream / "skills/implement-spec/assets/prototype-video"
        recorder.mkdir(parents=True)
        (recorder / "prototype-video").write_text("#!/bin/sh\n")
        (recorder / "prototype-video").chmod(0o755)
        for argv in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "octo-lite"]):
            subprocess.run(["git", "-C", str(upstream), *argv], check=True, env=self.env)
        self.clone = base / "clone"
        subprocess.run(["git", "clone", "-q", str(upstream), str(self.clone)], check=True, env=self.env)
        self.recorder = self.clone / recorder.relative_to(upstream)
        self.installer = str(self.clone / "scripts/install-octo-lite")
        self.fix = install_command(self.installer, self.prefix)
        self.stageshow = self.clone / "agents/skills/stageshow"

    def upstream_at(self, sha, browser="upstream\n", text="upstream\n"):
        """Stageshow's tree at SHA on the stand-in GitHub the skillfile stub
        fetches from: its SKILL.md and package files reading TEXT, and its
        browser lookup reading BROWSER, or none for None."""
        tree = self.github / sha
        tree.mkdir(parents=True)
        for name in ("SKILL.md", "package.json", "package-lock.json"):
            (tree / name).write_text(text)
        if browser is not None:
            (tree / "scripts").mkdir()
            (tree / "scripts/browser.mjs").write_text(browser)

    def bump_pin(self, sha):
        """Pulls a Skillfile.lock pinning Stageshow at SHA."""
        lock = json.loads((self.clone / "Skillfile.lock").read_text())
        lock["github/skill/stageshow"]["sha"] = sha
        (self.clone / "Skillfile.lock").write_text(json.dumps(lock, indent=2) + "\n")

    def run_installer(self, *extra):
        return run([self.installer, "--prefix", str(self.prefix), *extra], self.env)

    def assert_linked_the_rest(self):
        for rel, source in ((".claude/agents/role.md", "agents/role.md"),
                            (".local/bin/install-octo-lite", "scripts/install-octo-lite")):
            self.assertEqual(os.path.realpath(self.prefix / rel), str(self.clone / source))


class PinnedInstallTest(CloneCase):
    def install(self, *extra):
        r = run([self.installer, "--prefix", str(self.prefix), *extra], self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Stageshow not installed", r.stderr)

    def test_fresh_clone_links_stageshow_at_its_pin_and_stays_clean(self):
        lock = json.loads((self.clone / "Skillfile.lock").read_text())
        self.assertEqual(lock["github/skill/stageshow"]["sha"], PIN)
        self.install()
        skill = self.clone / "agents/skills/stageshow"
        for skill_dir in SKILL_DIRS:
            link = self.prefix / skill_dir / "stageshow"
            with self.subTest(link=str(link)):
                self.assertEqual(os.path.realpath(link), str(skill))
                self.assertEqual(json.loads((link / ".meta").read_text())["sha"], PIN)
                self.assertTrue((link / "node_modules/playwright-core").is_dir(), "no filming deps")
        status = run(["git", "-C", str(self.clone), "status", "--porcelain"], self.env)
        self.assertEqual(status.stdout, "", "the clone must hold no changed or untracked file")
        ran = self.npm_log.read_text()
        self.install("--check")
        self.assertEqual(self.npm_log.read_text(), ran, "the check must start no npm")

    def assert_skills_hold_only_tracked_files(self):
        status = run(["git", "-C", str(self.clone), "status", "--porcelain", "--ignored", "--", "skills"], self.env)
        self.assertEqual(status.stdout, "", "a skill folder must hold only its tracked files")

    def test_second_install_passes_as_the_first(self):
        # spec/domains/install.spec.html#acceptance-install-again: each command
        # linked (#install-symlink), and nothing else in scripts/, such as the
        # cache Python leaves there once a command imports the module.
        self.install()
        self.maxDiff = None  # a failure names the file
        scripts = self.clone / "scripts"
        env = {k: v for k, v in self.env.items() if not k.startswith("PYTHON")}
        subprocess.run(["python3", "-c", "import octo_handoffs"], cwd=scripts, env=env, check=True)
        self.assertTrue((scripts / "__pycache__").is_dir(), "the import left no cache")
        commands = {path.name for path in scripts.iterdir() if path.is_file()} - NO_COMMAND
        for again in ((), ("--check",), ("--after-pull",)):
            with self.subTest(run=again):
                self.install(*again)
                self.assert_skills_hold_only_tracked_files()
                links = {link.name: os.path.realpath(link) for link in (self.prefix / ".local/bin").iterdir()}
                self.assertEqual({name: to for name, to in links.items() if Path(to).parent == scripts},
                                 {name: os.path.realpath(scripts / name) for name in commands})
                status = run(["git", "-C", str(self.clone), "status", "--porcelain"], self.env)
                self.assertEqual(status.stdout, "", "the clone must hold no changed or untracked file")

    def test_after_pull_removes_recorder_deps_left_in_its_folder(self):
        # spec/domains/install.spec.html#acceptance-after-pull-recorder-deps
        stray = self.recorder / "node_modules/playwright-core"
        stray.mkdir(parents=True)
        (stray / "package.json").write_text("{}")
        self.install("--after-pull")
        self.assert_skills_hold_only_tracked_files()

    def test_reinstall_keeps_the_filming_dependencies(self):
        self.install()
        self.install()
        self.assertEqual([line for line in self.npm_log.read_text().splitlines()
                          if line.startswith(f"{self.stageshow} ci ")],
                         [f"{self.stageshow} ci --no-audit --no-fund --loglevel=error"])


class StageshowBrowserTest(CloneCase):
    """Stageshow's browser: octo-lite's patch to its lookup and the Chromium
    its driver installs."""

    def install(self, *extra):
        r = self.run_installer(*extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def browser_lookup(self):
        return (self.stageshow / "scripts/browser.mjs").read_text()

    def npm_ci_runs(self):
        return [line for line in self.npm_log.read_text().splitlines()
                if line.startswith(f"{self.stageshow} ci ")]

    def patch_line(self):
        return ("Stageshow not installed: octo-lite's patch no longer applies to its pin; fix: pull a fixed"
                f" octo-lite, run `skillfile resolve --abort` in {self.clone}, then run {self.fix}")

    def assert_after_pull_deploys_the_pulled_patch(self, older):
        """Installs under a patch adding the line OLDER, or none for "", then
        pulls the current one: --after-pull deploys it, once, keeping the
        filming dependencies."""
        patch = self.clone / PATCH
        text = patch.read_text()
        if older:
            patch.write_text(browser_patch(older))
        else:
            patch.unlink()
        self.install()
        self.assertEqual(self.browser_lookup(), "upstream\n" + older)
        patch.write_text(text)
        self.install("--after-pull")
        self.assertEqual(self.browser_lookup(), "upstream\npatched\n", "the pulled patch must apply")
        self.assertEqual(self.npm_ci_runs(), [f"{self.stageshow} ci --no-audit --no-fund --loglevel=error"],
                         "the filming dependencies must be kept")
        self.install("--after-pull")
        self.assertEqual(self.browser_lookup(), "upstream\npatched\n", "the patch applies once")

    def test_after_pull_patches_a_stageshow_fetched_without_the_patch(self):
        # spec/domains/install.spec.html#install-stageshow-browser: pulling and
        # installing are safe in any order
        self.assert_after_pull_deploys_the_pulled_patch("")

    def test_after_pull_deploys_the_patch_over_an_older_one(self):
        # spec/domains/install.spec.html#install-after-pull: the after-pull step
        # brings the box onto the pulled code, its patch too
        self.assert_after_pull_deploys_the_pulled_patch("older patch\n")

    def test_check_names_stageshow_without_its_browser(self):
        # spec/domains/install.spec.html#acceptance-check-no-browser
        self.install()
        shutil.rmtree(self.browsers / "chromium-stageshow")
        r = self.run_installer("--check")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines(), [
            f"Stageshow not installed: no browser, its Chromium not installed; fix: {self.fix}"])

    def test_browser_installs_keep_another_lanes_browser(self):
        # spec/domains/install.spec.html#acceptance-browser-install-keeps
        other = self.browsers / "chromium-other-lane"
        other.mkdir(parents=True)
        (other / "INSTALLATION_COMPLETE").touch()
        self.install()
        self.assertTrue((self.browsers / "chromium-stageshow/INSTALLATION_COMPLETE").exists())
        self.assertTrue((self.browsers / "chromium-clone/INSTALLATION_COMPLETE").exists())
        self.assertTrue(other.is_dir(), "another lane's browser must stay on the box")

    def test_a_pin_the_patch_no_longer_applies_to_fails_naming_the_fix(self):
        # spec/domains/install.spec.html#install-stageshow-browser and
        # #acceptance-check-lines: a pin change the patch no longer applies to,
        # after an install that left the filming dependencies and Chromium
        self.install()
        self.upstream_at("d" * 40, browser="drifted upstream\n")
        self.bump_pin("d" * 40)
        line = self.patch_line()
        r = self.run_installer()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines()[-1], line)
        self.assert_linked_the_rest()
        r = self.run_installer("--check")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines(), [line])

    def test_a_fresh_deploy_the_patch_no_longer_applies_to_fails_naming_the_fix(self):
        # spec/domains/install.spec.html#install-stageshow-browser and
        # #acceptance-check-lines: a new clone, or a removed Stageshow, whose pin
        # the patch no longer applies to, skillfile deploying no Stageshow
        self.upstream_at("d" * 40, browser="drifted upstream\n")
        self.bump_pin("d" * 40)
        for mode in ((), ("--after-pull",), ("--check",)):
            with self.subTest(mode=mode):
                r = self.run_installer(*mode)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stderr.splitlines()[-1], self.patch_line())
        self.assertFalse(self.stageshow.exists(), "the stub must deploy no Stageshow")

    def test_no_stageshow_patch_held_writes_no_error(self):
        # spec/domains/install.spec.html#acceptance-check-lines
        shutil.rmtree(self.clone / ".skillfile/patches/skills/stageshow")
        for mode in ((), ("--check",)):
            with self.subTest(mode=mode):
                self.assertEqual(self.install(*mode).stderr, "")

    def test_a_pin_bump_deploys_the_new_pin_plus_the_patch(self):
        # spec/domains/install.spec.html#install-peers: a pin change reaches the
        # box through the after-pull step, with the filming dependencies its
        # lockfile at that commit names, and keeps the patch while it applies
        self.install()
        self.upstream_at("a" * 40, text="bumped\n")
        self.bump_pin("a" * 40)
        self.install("--after-pull")
        self.assertEqual(json.loads((self.stageshow / ".meta").read_text())["sha"], "a" * 40)
        for name in ("SKILL.md", "package-lock.json"):
            self.assertEqual((self.stageshow / name).read_text(), "bumped\n", name)
        self.assertEqual(self.browser_lookup(), "upstream\npatched\n")
        self.assertEqual(len(self.npm_ci_runs()), 2, "the new lockfile's dependencies must install")

    def test_a_pin_without_the_patched_file_fails_naming_the_fix(self):
        # spec/domains/install.spec.html#install-stageshow-browser and
        # #acceptance-check-lines: skillfile ignores a patch naming no file of
        # its pin, and the old pin's patched file stays deployed
        self.install()
        self.upstream_at("b" * 40, browser=None)
        self.bump_pin("b" * 40)
        for mode in ((), ("--after-pull",), ("--check",)):
            with self.subTest(mode=mode):
                r = self.run_installer(*mode)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stderr.splitlines(), [self.patch_line()])


class FetchFailsTest(CloneCase):
    """The box cannot reach Stageshow's upstream repository."""

    def test_reports_stageshow_not_installed_with_its_fix_and_links_the_rest(self):
        self.env["PATH"] = f"{OFFLINE}:{os.environ['PATH']}"
        r = self.run_installer()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines()[-1], "Stageshow not installed: skillfile install failed;"
                         f" fix: resolve its error above, then run {self.fix}")
        self.assert_linked_the_rest()

    def test_leaves_an_earlier_stageshow_as_it_found_it(self):
        # spec/domains/install.spec.html#install-stageshow-browser: pulling and
        # installing are safe in any order, a failed fetch over an earlier
        # install's current Stageshow too
        r = self.run_installer()
        self.assertEqual(r.returncode, 0, r.stderr)
        browser = self.stageshow / "scripts/browser.mjs"
        found = browser.read_text()
        self.env["PATH"] = f"{OFFLINE}:{os.environ['PATH']}"
        r = self.run_installer()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertTrue(browser.is_file(), "a failed fetch must leave the deployed patched file")
        self.assertEqual(browser.read_text(), found)


RAW = f"https://raw.githubusercontent.com/benjitaylor/skills/{PIN}/stageshow/SKILL.md"
SERVER_ERROR = f"error: HTTP 503 fetching {RAW}"


class ServerErrorTest(CloneCase):
    """Stageshow's upstream server answers a fetch with an error."""

    def answer(self, *errors):
        (self.github / "answers").write_text("".join(f"{error}\n" for error in errors))

    def asked(self):
        return (self.github / "asked").read_text().split()

    def waits(self):
        """The seconds the installer asked to sleep, each time."""
        return [int(line) for line in self.sleep_log.read_text().split()] if self.sleep_log.exists() else []

    def assert_not_installed(self, r):
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines()[-1], "Stageshow not installed: skillfile install failed;"
                         f" fix: resolve its error above, then run {self.fix}")
        self.assert_linked_the_rest()

    def test_a_server_that_recovers_within_the_minute_installs(self):
        # spec/domains/install.spec.html#acceptance-pinned-server-error
        self.answer(SERVER_ERROR, SERVER_ERROR)
        r = self.run_installer()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Stageshow not installed", r.stderr)
        for skill_dir in SKILL_DIRS:
            self.assertEqual(os.path.realpath(self.prefix / skill_dir / "stageshow"), str(self.stageshow))
        self.assertEqual(self.asked(), [PIN] * 3)

    def test_a_server_that_stays_down_fails_naming_address_and_status(self):
        # spec/domains/install.spec.html#acceptance-pinned-server-down
        self.answer(*[SERVER_ERROR] * 50)
        r = self.run_installer()
        self.assert_not_installed(r)
        self.assertIn(SERVER_ERROR, r.stderr.splitlines())
        self.assertEqual(len(self.asked()), len(self.waits()) + 1, "a wait only between two tries")
        self.assertTrue(45 <= sum(self.waits()) <= 75, f"about a minute, not {self.waits()}")

    def test_a_clone_holding_the_pins_cache_asks_a_down_server_for_nothing(self):
        # spec/domains/install.spec.html#install-peers: ci.yml restores the pins'
        # cache into a clone with no Stageshow deployed
        self.assertEqual(self.run_installer().returncode, 0)
        shutil.rmtree(self.stageshow)
        (self.github / "asked").unlink()
        self.answer(*[SERVER_ERROR] * 50)
        r = self.run_installer()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.stageshow / "scripts/browser.mjs").read_text(), "upstream\npatched\n")
        self.assertFalse((self.github / "asked").exists(), "the cache holds the pin")

    def test_a_pin_upstream_lacks_is_asked_for_once(self):
        # spec/domains/install.spec.html#acceptance-pinned-wrong-pin
        self.bump_pin("c" * 40)
        self.assert_not_installed(self.run_installer())
        self.assertEqual(self.asked(), ["c" * 40])
        self.assertEqual(self.waits(), [])

    def test_a_missing_file_or_no_connection_fails_at_once(self):
        # spec/domains/install.spec.html#install-peers
        for error in (f"error: HTTP 404: {RAW} not found", f"error: io: Connection refused fetching {RAW}"):
            with self.subTest(error=error):
                (self.github / "asked").unlink(missing_ok=True)
                self.answer(error)
                r = self.run_installer()
                self.assert_not_installed(r)
                self.assertIn(error, r.stderr.splitlines())
                self.assertEqual(self.asked(), [PIN])
                self.assertEqual(self.waits(), [])


class NoSkillfileTest(CloneCase):
    """The box has no skillfile."""

    def setUp(self):
        super().setUp()
        (self.bindir / "skillfile").unlink()
        self.env["PATH"] = ":".join(d for d in self.env["PATH"].split(":")
                                    if not os.path.exists(os.path.join(d, "skillfile")))
        self.skillfile_fix = ("install skillfile with `curl -fsSL https://github.com/eljulians/skillfile/"
                              f"releases/latest/download/install.sh | sh`, then run {self.fix}")

    def test_names_the_command_that_installs_skillfile_and_links_the_rest(self):
        r = self.run_installer()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines()[-1],
                         f"Stageshow not installed: skillfile not found; fix: {self.skillfile_fix}")
        self.assert_linked_the_rest()

    def test_every_mode_names_it_over_an_earlier_stageshow(self):
        """An earlier install's Stageshow stays with its filming dependencies
        current, but no pin change can arrive: check, install, and after-pull
        give one verdict, named last."""
        deps = self.clone / "agents/skills/stageshow/node_modules"
        deps.mkdir(parents=True)
        (deps / ".package-lock.json").write_text("{}")
        named = f"Stageshow not installed: skillfile not found; fix: {self.skillfile_fix}"
        for mode in ((), ("--check",), ("--after-pull",)):
            with self.subTest(mode=mode):
                r = self.run_installer(*mode)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stderr.splitlines()[-1], named)

    def test_check_names_every_problem_with_its_fix(self):
        self.run_installer()
        missing = self.prefix / ".claude/agents/role.md"
        missing.unlink()
        r = self.run_installer("--check")
        self.assertEqual(r.returncode, 1, r.stderr)
        problems = [line for line in r.stderr.splitlines() if "; fix: " in line]
        self.assertEqual(problems, [
            f"missing link: {missing}; fix: {self.fix}",
            f"Stageshow not installed: skillfile not found; fix: {self.skillfile_fix}",
        ])


def newer(path, than):
    """Dates PATH after THAN, as a later write does: two writes may share a clock tick."""
    t = os.stat(than).st_mtime + 10
    os.utime(path, (t, t))


class LaneWorktreeTest(CloneCase):
    """A lane worktree of the installed clone, main, set up by the link rule:
    main's packages hard-linked, its lockfile dated at its checkout, after main's
    install, and no Stageshow of its own. Spec: disk.spec.html#share-link,
    #share-own, #share-main; install.spec.html#install-check."""

    def setUp(self):
        super().setUp()
        r = self.run_installer()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.lane = self.clone.parent / "lane"
        subprocess.run(["git", "-C", str(self.clone), "worktree", "add", "-q", "--detach", str(self.lane)],
                       check=True, env=self.env)
        self.link()
        self.lane_fix = install_command(self.lane / "scripts/install-octo-lite", self.prefix)

    def link(self):
        shutil.rmtree(self.lane / "node_modules", ignore_errors=True)
        subprocess.run(["cp", "-al", str(self.clone / "node_modules"), str(self.lane)], check=True)
        newer(self.lane / "package-lock.json", self.lane / "node_modules/.package-lock.json")

    def lane_run(self, *extra):
        return run([str(self.lane / "scripts/install-octo-lite"), "--prefix", str(self.prefix), *extra], self.env)

    def check(self):
        """The problems the lane's check names, failing it when any."""
        r = self.lane_run("--check")
        problems = [line for line in r.stderr.splitlines() if "; fix: " in line]
        self.assertEqual(r.returncode, int(bool(problems)), r.stderr)
        return problems

    def test_check_passes_and_install_runs_no_npm_ci_there(self):
        self.assertEqual(self.check(), [])
        r = self.lane_run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(f"{self.lane} ci --no-audit --no-fund --loglevel=error", self.npm_log.read_text())

    def test_check_names_a_lockfile_main_has_not_installed(self):
        recorder = [f"prototype-video not installed: browser driver not installed; fix: {self.lane_fix}"]
        lock, record = "package-lock.json", "node_modules/.package-lock.json"
        (self.lane / lock).write_text('{"v": 2}')
        newer(self.lane / lock, self.lane / record)
        self.assertEqual(self.check(), recorder, "a merge brought a lockfile main lacks")
        (self.clone / lock).write_text('{"v": 2}')
        newer(self.clone / lock, self.clone / record)
        self.assertEqual(self.check(), recorder, "main pulled it, not installed")
        (self.clone / record).unlink()
        (self.clone / record).write_text('{"v": 2}')
        newer(self.clone / record, self.clone / lock)
        self.assertEqual(self.check(), recorder, "main installed it, the lane links its older install")
        self.link()
        self.assertEqual(self.check(), [])

    def test_check_names_main_stageshow_missing_or_stale(self):
        stageshow = [f"Stageshow not installed: filming dependencies not installed; fix: {self.lane_fix}"]
        newer(self.stageshow / "package-lock.json", self.stageshow / "node_modules/.package-lock.json")
        self.assertEqual(self.check(), stageshow, "main's Stageshow stale")
        shutil.rmtree(self.stageshow)
        # Its links dangle too, each named before it.
        self.assertEqual(self.check()[-1:], stageshow, "main's Stageshow missing")


if __name__ == "__main__":
    unittest.main()
