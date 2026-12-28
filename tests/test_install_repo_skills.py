"""install-octo-lite --project links the skills a target declares on its
AGENTS.md `Repo skills:` line from the given checkout, and warns on a stale
link without touching it, which a verifying run names as a problem. Spec:
spec/domains/install.spec.html #install-repo-skills; criteria
#acceptance-repo-skills-link, #acceptance-repo-skills-stale, and
#acceptance-repo-skills-stale-check."""

from __future__ import annotations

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
SKILL_DIRS = (".claude/skills", ".codex/skills", ".agents/skills")


def make_checkout(path: Path, line: str, skills: tuple[str, ...]) -> Path:
    for rel in skills:
        (path / rel).mkdir(parents=True)
        (path / rel / "SKILL.md").write_text(f"---\nname: {Path(rel).name}\n---\n")
    (path / "AGENTS.md").write_text(f"# Agent Instructions\n\n{line}\n- Spec format: markdown\n")
    return path


class InstallRepoSkillsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name).resolve()
        self.prefix = tmp / "prefix"
        give_keys(self.prefix)
        skills = ("skills/ui-rules", "tools/lint/house-style")
        self.checkout = make_checkout(
            tmp / "main", "- Repo skills: skills/ui-rules, tools/lint/house-style", skills
        )
        self.other_clone = make_checkout(
            tmp / "old-clone", "- Repo skills: skills/ui-rules, tools/lint/house-style", skills
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _install(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(INSTALLER), "--prefix", str(self.prefix), *extra],
            capture_output=True,
            text=True,
            env={**os.environ, "PATH": OFFLINE},
        )

    def test_links_each_declared_skill_from_checkout(self) -> None:
        result = self._install("--project", str(self.checkout))
        self.assertEqual([], problems(result), result.stderr)
        for rel in ("skills/ui-rules", "tools/lint/house-style"):
            for skill_dir in SKILL_DIRS:
                link = self.prefix / skill_dir / Path(rel).name
                with self.subTest(link=str(link)):
                    self.assertTrue(link.is_symlink(), f"missing {link}")
                    self.assertEqual(str(self.checkout / rel), os.path.realpath(link))
        check = self._install("--check", "--project", str(self.checkout))
        self.assertEqual([], problems(check), check.stderr)

    def test_check_fails_when_declared_skill_is_not_linked(self) -> None:
        self.assertEqual([], problems(self._install()))
        check = self._install("--check", "--project", str(self.checkout))
        self.assertNotEqual([], problems(check), "--check must flag a declared skill left unlinked")

    def test_a_declared_skill_gone_from_its_project_is_one_problem_and_the_run_finishes(self) -> None:
        (self.checkout / "AGENTS.md").write_text("- Repo skills: skills/gone, tools/lint/house-style\n")
        named = [f"missing source: {self.checkout}/skills/gone; fix: correct its path on the"
                 f" Repo skills line of {self.checkout}/AGENTS.md, then run"
                 f" {install_command(INSTALLER, self.prefix, '--project', self.checkout)}"]
        install = self._install("--project", str(self.checkout))
        self.assertEqual(named, problems(install))
        self.assertIn("octo-lite links installed", install.stdout)
        house = self.prefix / ".claude" / "skills" / "house-style"
        self.assertEqual(str(self.checkout / "tools/lint/house-style"), os.path.realpath(house))
        check = self._install("--check", "--project", str(self.checkout))
        self.assertEqual(named, problems(check))
        self.assertIn("version floors", check.stdout)

    def test_a_declared_skill_named_as_octo_lites_own_is_one_problem_never_linked(self) -> None:
        # spec/domains/install.spec.html#acceptance-repo-skills-named-alike:
        # one of its own and one it pins, each fixed in words, never by moving
        # octo-lite's aside.
        line = "- Repo skills: skills/{}, tools/lint/house-style"
        for name, own in (("commit", ROOT / "skills/commit"), ("tdd", ROOT / "agents/skills/tdd")):
            with self.subTest(name=name):
                source = self.checkout / "skills" / name
                source.mkdir()
                agents = self.checkout / "AGENTS.md"
                agents.write_text(line.format(name) + "\n")
                named = [f"project skill named as one of octo-lite's own, not linked: {source}; fix: rename it in the"
                         f" project or take it off the Repo skills line of {agents}, then run"
                         f" {install_command(INSTALLER, self.prefix, '--project', self.checkout)}"]
                for mode in ((), ("--check",), ("--after-pull",)):
                    self.assertEqual(named, problems(self._install(*mode, "--project", str(self.checkout))), mode)
                for skill_dir in SKILL_DIRS:
                    self.assertEqual(str(own), os.path.realpath(self.prefix / skill_dir / name))
                agents.write_text("- Repo skills: tools/lint/house-style\n")
                check = self._install("--check", "--project", str(self.checkout))
                self.assertEqual([], problems(check), check.stderr)

    def _plant_stale(self) -> Path:
        stale = self.prefix / ".claude" / "skills" / "ui-rules"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.symlink_to(self.other_clone / "skills" / "ui-rules")
        return stale

    def _assert_stale_warned(self, result: subprocess.CompletedProcess, stale: Path) -> None:
        self.assertEqual([], problems(result), result.stdout + result.stderr)
        warning = [l for l in result.stderr.splitlines() if "stale" in l and str(stale) in l]
        self.assertTrue(warning, f"no stale warning naming {stale}: {result.stderr}")
        self.assertIn(str(self.other_clone), warning[0])
        self.assertEqual(str(self.other_clone / "skills" / "ui-rules"), os.readlink(stale))

    def test_install_warns_on_stale_link_leaves_it_and_continues(self) -> None:
        stale = self._plant_stale()
        result = self._install("--project", str(self.checkout))
        self._assert_stale_warned(result, stale)
        # The rest of the declared skills still link from the checkout.
        codex = self.prefix / ".codex" / "skills" / "ui-rules"
        self.assertEqual(str(self.checkout / "skills" / "ui-rules"), os.path.realpath(codex))
        house = self.prefix / ".claude" / "skills" / "house-style"
        self.assertEqual(str(self.checkout / "tools" / "lint" / "house-style"), os.path.realpath(house))

    def test_a_verifying_run_names_a_stale_link_with_its_fix(self) -> None:
        # spec/domains/install.spec.html#acceptance-repo-skills-stale-check
        for mode in ("--check", "--after-pull"):
            with self.subTest(mode=mode):
                self.assertEqual([], problems(self._install("--project", str(self.checkout))))
                stale = self.prefix / ".claude" / "skills" / "ui-rules"
                stale.unlink()
                stale.symlink_to(self.other_clone / "skills" / "ui-rules")
                result = self._install(mode, "--project", str(self.checkout))
                self.assertEqual(1, result.returncode, result.stderr)
                fix = install_command(INSTALLER, self.prefix, "--project", self.checkout, "--move-aside", stale)
                self.assertEqual([f"stale link: {stale} -> {self.other_clone}/skills/ui-rules"
                                  f" (not from {self.checkout}); fix: {fix}"],
                                 problems(result))
                self.assertEqual(str(self.other_clone / "skills" / "ui-rules"), os.readlink(stale))
                stale.unlink()

    def test_dangling_link_into_removed_clone_is_stale(self) -> None:
        stale = self._plant_stale()
        (self.other_clone / "skills" / "ui-rules" / "SKILL.md").unlink()
        (self.other_clone / "skills" / "ui-rules").rmdir()
        self._assert_stale_warned(self._install("--project", str(self.checkout)), stale)


if __name__ == "__main__":
    unittest.main()
