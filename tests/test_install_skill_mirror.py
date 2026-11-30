"""scripts/install-octo-lite links each pin of agents/skills into
.claude/skills and .codex/skills, and --check verifies each resolves to one
folder from both, naming one linked from two clones with the one command that
moves both aside; that command, the fix for any path someone else occupies,
keeps what it moves whole. Spec: spec/domains/install.spec.html
#install-peers and #install-collision; criteria #acceptance-check-mirror and
#acceptance-move-aside."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_install_keys import give_keys, install_command
from tests.test_install_stageshow import CloneCase, run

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
# Only genuinely third-party skills stay skillfile-managed. spec-chat is a
# peer repository linked from a clone, so it is not part of this invariant.
MANAGED_SKILLS = ("tdd",)


class InstallSkillMirrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.prefix = Path(self._tmp.name) / "prefix"
        give_keys(self.prefix)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _install(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(INSTALLER), "--prefix", str(self.prefix), *extra],
            capture_output=True,
            text=True,
            env={**os.environ, "PATH": OFFLINE},
        )

    def test_install_mirrors_managed_skill_into_both_platforms(self) -> None:
        result = self._install()
        self.assertEqual([], problems(result), result.stderr)
        for managed_skill in MANAGED_SKILLS:
            with self.subTest(managed_skill=managed_skill):
                claude = self.prefix / ".claude" / "skills" / managed_skill
                codex = self.prefix / ".codex" / "skills" / managed_skill
                self.assertTrue(claude.exists(), f"missing {claude}")
                self.assertTrue(codex.exists(), f"missing {codex}")
                self.assertEqual(
                    os.path.realpath(claude),
                    os.path.realpath(codex),
                    "managed skill must resolve identically from .claude/skills and .codex/skills",
                )
                self.assertEqual(
                    os.path.realpath(claude),
                    str((ROOT / "agents" / "skills" / managed_skill).resolve()),
                    "mirror source must be the agents/skills managed tree",
                )

    def test_check_passes_after_clean_install(self) -> None:
        self.assertEqual([], problems(self._install()))
        check = self._install("--check")
        self.assertEqual([], problems(check), check.stderr)

    def test_run_through_path_symlink_resolves_root_to_clone(self) -> None:
        self.assertEqual([], problems(self._install()))
        link = self.prefix / ".local" / "bin" / "install-octo-lite"
        if not link.is_symlink():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(INSTALLER)
        check = subprocess.run(
            [str(link), "--prefix", str(self.prefix), "--check"],
            capture_output=True,
            text=True,
            env={**os.environ, "PATH": OFFLINE},
        )
        self.assertEqual([], problems(check), check.stdout + check.stderr)

    def test_check_names_a_missing_or_dangling_managed_link_once(self) -> None:
        """Installing fixes a missing or dangling managed link, so the check
        names it once, with no hand step."""
        self.assertEqual([], problems(self._install()))
        claude = self.prefix / ".claude" / "skills" / MANAGED_SKILLS[0]
        for name, plant in (("missing", lambda: None),
                            ("dangling", lambda: claude.symlink_to(ROOT / "agents" / "skills" / "gone"))):
            with self.subTest(name):
                claude.unlink(missing_ok=True)
                plant()
                check = self._install("--check")
                self.assertEqual(1, len(problems(check)), check.stderr)
                self.assertNotIn("mirror", check.stderr)
                self.assertEqual([], problems(self._install()))
                self.assertEqual([], problems(self._install("--check")))

    def test_check_names_an_occupied_managed_path_once(self) -> None:
        """Someone else's directory there is to move aside, never to remove."""
        self.assertEqual([], problems(self._install()))
        claude = self.prefix / ".claude" / "skills" / MANAGED_SKILLS[0]
        claude.unlink()
        claude.mkdir()
        check = self._install("--check")
        self.assertEqual([f"bad link: {claude} (occupied by directory);"
                          f" fix: {install_command(INSTALLER, self.prefix, '--move-aside', claude)}"],
                         problems(check))

    def test_real_file_collision_skips_without_overwrite(self) -> None:
        target = self.prefix / ".claude" / "skills" / "commit"
        target.parent.mkdir(parents=True)
        target.write_text("operator-owned\n", encoding="utf-8")

        result = self._install()

        self.assertEqual([], problems(result))
        self.assertIn("skipped:", result.stdout)
        self.assertEqual("operator-owned\n", target.read_text(encoding="utf-8"))

    def test_role_contracts_are_symlinked_for_both_clis(self) -> None:
        result = self._install()
        self.assertEqual([], problems(result), result.stderr)
        for platform in (".claude", ".codex"):
            target = self.prefix / platform / "agents" / "implementer.md"
            self.assertTrue(target.is_symlink(), target)
            self.assertEqual(
                (ROOT / "agents" / "implementer.md").resolve(),
                target.resolve(),
            )


class MoveAsideTest(CloneCase):
    """A path the installer links that the check names, fixed by the one
    command its line names, run as written with no shell."""

    def setUp(self):
        super().setUp()
        self.assertEqual(self.run_installer().returncode, 0)
        self.aside = self.prefix / ".local/state/octo-lite/aside"

    def check_fix(self, problem):
        """The one problem the check names, PROBLEM, and its fix part, the
        one command between backticks, as a host splits it."""
        r = self.run_installer("--check")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)
        line = re.fullmatch(r"(.*); fix: `([^`]*)`", r.stderr.rstrip("\n"))
        self.assertIsNotNone(line, r.stderr)
        self.assertEqual(line[1], problem)
        return shlex.split(line[2])

    def run_fix(self, argv):
        r = run(argv, self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_installer("--check")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r

    def test_moving_someone_elses_file_aside_keeps_it_whole(self):
        # spec/domains/install.spec.html#acceptance-move-aside, and project
        # rule spec/domains/disk.spec.html#acceptance-disk-own-only-rule
        theirs = self.prefix / ".claude/agents/role.md"
        theirs.unlink()
        (theirs / "notes").mkdir(parents=True)
        (theirs / "notes/mine.md").write_text("mine\n")
        argv = self.check_fix(f"bad link: {theirs} (occupied by directory)")
        self.assertEqual(argv, shlex.split(install_command(self.installer, self.prefix, "--move-aside", theirs)[1:-1]))
        self.run_fix(argv)
        [kept] = self.aside.glob("*/.claude/agents/role.md")
        self.assertEqual((kept / "notes/mine.md").read_text(), "mine\n")
        self.assertEqual(os.path.realpath(theirs), str(self.clone / "agents/role.md"))

    def test_check_names_a_pin_linked_from_two_clones_with_the_command_that_fixes_it(self):
        # spec/domains/install.spec.html#acceptance-check-mirror: both links
        # resolve, into two clones of this repository, so each alone is adopted.
        other = self.clone.parent / "other-clone"
        subprocess.run(["git", "clone", "-q", str(self.clone.parent / "upstream"), str(other)],
                       check=True, env=self.env)
        (other / "agents/skills/stageshow").mkdir(parents=True)
        claude, codex = (self.prefix / d / "skills/stageshow" for d in (".claude", ".codex"))
        claude.unlink()
        claude.symlink_to(other / "agents/skills/stageshow")
        argv = self.check_fix(f"pinned skill linked from two clones: stageshow"
                              f" ({other}/agents/skills/stageshow, {self.stageshow})")
        self.assertEqual(argv[-4:], ["--move-aside", str(claude), "--move-aside", str(codex)])
        self.run_fix(argv)
        for link in (claude, codex):
            self.assertEqual(os.path.realpath(link), str(self.stageshow))

    def test_a_path_the_installer_does_not_link_is_named_and_left(self):
        # spec/domains/install.spec.html#install-collision
        mine = self.prefix / ".claude/skills/mine"
        mine.mkdir()
        r = self.run_installer("--move-aside", str(mine))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines(), [f"not a path octo-lite links, nothing moved: {mine};"
                                                 " fix: move aside only a path the check names"])
        self.assertTrue(mine.is_dir())
        self.assertFalse(self.aside.exists())


class VendoredSkillLocationTest(unittest.TestCase):
    """The vendored tdd skill is materialized into agents/skills, not skills/
    (spec/domains/install.spec.html#install-peers)."""

    def test_vendored_tdd_lives_only_in_agents_skills(self) -> None:
        self.assertFalse(
            (ROOT / "skills" / MANAGED_SKILLS[0] / "SKILL.md").exists(),
            "tdd must no longer live under skills/",
        )
        self.assertTrue((ROOT / "agents" / "skills" / MANAGED_SKILLS[0] / "SKILL.md").is_file())


class OwnSkillCopyTest(CloneCase):
    """A copy of one of octo-lite's own skills an earlier install's skillfile
    left in agents/skills, beside the pins (install.spec.html#install-peers)."""

    def setUp(self):
        super().setUp()
        self.copy = self.clone / "agents/skills/implement-spec"
        self.pins = [self.clone / "agents/skills/tdd", self.clone / "agents/skills/stageshow"]

    def plant_copy(self):
        (self.copy / "assets").mkdir(parents=True)
        (self.copy / "SKILL.md").write_text("stale\n")
        (self.copy / "assets/prototype-video").write_text("#!/bin/sh\n")

    def tree(self, root):
        return {str(f.relative_to(root)): f.read_bytes() for f in sorted(root.rglob("*")) if f.is_file()}

    def test_install_keeps_an_own_skill_only_in_skills_and_keeps_the_rest(self):
        # spec/domains/install.spec.html#acceptance-own-skills-once, and project
        # rule spec/domains/disk.spec.html#acceptance-disk-own-only-rule: another
        # lane's worktree of this clone has its own copy and work in use.
        self.assertEqual(self.run_installer().returncode, 0)
        self.pins[0].mkdir()
        (self.pins[0] / "SKILL.md").write_text("tdd\n")
        self.plant_copy()
        pins = [self.tree(pin) for pin in self.pins]
        theirs = self.clone.parent / "other-lane"
        subprocess.run(["git", "-C", str(self.clone), "worktree", "add", "-q", str(theirs)],
                       check=True, env=self.env)
        for folder in ("agents/skills/implement-spec", "skills/implement-spec/work"):
            (theirs / folder).mkdir(parents=True)
            (theirs / folder / "SKILL.md").write_text("theirs\n")
        busy = subprocess.Popen(["sleep", "600"], cwd=theirs / "skills/implement-spec/work",
                                start_new_session=True)
        self.addCleanup(lambda: (busy.kill(), busy.wait()))
        before = self.tree(theirs)

        r = self.run_installer()

        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"pruned: {self.copy}", r.stdout.splitlines())
        self.assertFalse(self.copy.exists(), "the copy must be gone from agents/skills")
        for skill_dir in (".claude/skills", ".codex/skills", ".agents/skills"):
            with self.subTest(skill_dir=skill_dir):
                self.assertEqual(os.path.realpath(self.prefix / skill_dir / "implement-spec"),
                                 str(self.clone / "skills/implement-spec"))
        self.assertEqual([self.tree(pin) for pin in self.pins], pins)
        self.assertEqual(self.tree(theirs), before)
        self.assertIsNone(busy.poll())
        self.assertEqual(self.run_installer("--check").returncode, 0)

    def test_check_names_the_copy_with_its_fix_and_keeps_it(self):
        # spec/domains/install.spec.html#acceptance-check-lines: installing fixes it.
        self.assertEqual(self.run_installer().returncode, 0)
        self.plant_copy()
        r = self.run_installer("--check")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines(), [f"leftover copy of an own skill: {self.copy}; fix: {self.fix}"])
        self.assertTrue((self.copy / "SKILL.md").is_file(), "--check changes nothing")


if __name__ == "__main__":
    unittest.main()
