"""The reviewer's scratch clone, by the one line agents/code-reviewer.md gives,
run here as written with its placeholders filled, has the repository's own
origin and that origin's current main, whatever checkout it is cloned from
(spec/domains/octo-lite.spec.html#delivery-review)."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROLE = Path(__file__).resolve().parents[1] / "agents/code-reviewer.md"


class ReviewerCloneTest(unittest.TestCase):
    """A main checkout behind its origin, a bare repository, with a worktree
    of it holding a commit no one pushed."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.origin, self.repo, self.lane = (self.tmp / name for name in ("origin.git", "repo", "lane"))
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.repo))
        old = self.commit(self.repo, "old")
        self.git(self.repo, "remote", "add", "origin", str(self.origin))
        self.git(self.repo, "push", "-q", "origin", "main")
        self.main = self.commit(self.repo, "new")
        self.git(self.repo, "push", "-q", str(self.origin), "main")
        self.git(self.repo, "reset", "-q", "--hard", old)
        self.git(self.repo, "worktree", "add", "-q", "-b", "lane", str(self.lane))
        self.unpushed = self.commit(self.lane, "unpushed")

    def git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, cwd: Path, name: str) -> str:
        self.git(cwd, "commit", "-q", "--allow-empty", "-m", name)
        return self.git(cwd, "rev-parse", "HEAD")

    def clone(self, checkout: Path) -> Path:
        """The scratch clone the role's line makes of checkout, at the unpushed commit."""
        rule = next(line for line in ROLE.read_text(encoding="utf-8").splitlines() if "**Throwaway clone**" in line)
        line = next(code for code in re.findall(r"`([^`]+)`", rule) if "git clone" in code)
        for placeholder, value in (("<any checkout of the repo>", str(checkout)), ("<name>", checkout.name),
                                   ("<commit>", self.unpushed)):
            self.assertIn(placeholder, line)
            line = line.replace(placeholder, value)
        scratch = self.tmp / "scratch"
        scratch.mkdir(exist_ok=True)
        r = subprocess.run(["bash", "-c", line], cwd=self.tmp, env={**os.environ, "TMPDIR": str(scratch)},
                           capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        clone = scratch / checkout.name
        self.assertEqual(self.git(clone, "rev-parse", "HEAD"), self.unpushed)
        return clone

    def test_the_clone_has_the_repositorys_origin_and_its_current_main(self) -> None:
        for checkout in (self.repo, self.lane):
            with self.subTest(checkout=checkout.name):
                clone = self.clone(checkout)
                self.assertEqual(self.git(clone, "remote", "get-url", "origin"), str(self.origin))
                self.assertEqual(self.git(clone, "rev-parse", "origin/main"), self.main)

    def test_a_repository_with_no_origin_still_clones(self) -> None:
        self.git(self.repo, "remote", "remove", "origin")
        for checkout in (self.repo, self.lane):
            with self.subTest(checkout=checkout.name):
                self.clone(checkout)


if __name__ == "__main__":
    unittest.main()
