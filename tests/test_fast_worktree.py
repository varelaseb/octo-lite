"""Lockfile-SHA256 content-addressed worktree provisioning via scripts/fast-worktree
(spec/domains/octo-lite.spec.html#roles-burst-offload,
#acceptance-burst-offload-fast-worktree), based on the origin's current main
(#acceptance-fast-worktree-current-main), or on any other base as the checkout it
runs in reads it (#acceptance-fast-worktree-own-head)."""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAST_WT = ROOT / "scripts/fast-worktree"


class FastWorktreeTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = self.tmp / "repo"
        self.cache = self.tmp / "cache"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.npm_log = self.tmp / "npm.log"

        # Fake npm records every invocation and writes a package + mutable .vite cache.
        npm = self.bin / "npm"
        npm.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f'printf "%s %s\\n" "$PWD" "$*" >> "{self.npm_log}"\n'
            'mkdir -p node_modules/pkg node_modules/.bin node_modules/.vite\n'
            'cp package-lock.json node_modules/pkg/installed.json\n'
            'cp package-lock.json node_modules/.package-lock.json\n'
            'printf "bin\\n" > node_modules/.bin/tool\n'
            'printf "cache\\n" > node_modules/.vite/dep.js\n'
        )
        npm.chmod(0o755)

        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        for sub in ("app", "app/client"):
            d = self.repo / sub
            d.mkdir(parents=True, exist_ok=True)
            (d / "package.json").write_text('{"name":"t"}\n')
            (d / "package-lock.json").write_text(f'{{"sub":"{sub}","v":1}}\n')
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
            check=True,
        )
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "XDG_CACHE_HOME": str(self.cache),
            "FAST_WT_REPO": str(self.repo),
            "FAST_WT_NO_FETCH": "1",
        }

    def sha256(self, path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def npm_calls(self) -> list[str]:
        return self.npm_log.read_text().splitlines() if self.npm_log.exists() else []

    def test_matching_lockfile_hard_links_via_cas_without_npm_ci_and_changed_lockfile_seeds_cas(self) -> None:
        # First worktree with no donor yet runs clean npm ci once per package-lock.json
        # and seeds ~/.cache/octo-lite/nm-cas/<rel>/<sha256>.
        wt1 = self.tmp / "wt1"
        r1 = subprocess.run([str(FAST_WT), str(wt1), "octo-lite/wt1", "main"], env=self.env,
                            capture_output=True, text=True, check=True)
        self.assertIn("[fast-worktree] Ready:", r1.stdout)
        self.assertEqual(len(self.npm_calls()), 2)

        app_hash = self.sha256(wt1 / "app/package-lock.json")
        cas_pkg = self.cache / "octo-lite/nm-cas/app" / app_hash / "node_modules/pkg/installed.json"
        self.assertTrue(cas_pkg.is_file())
        # Mutable dot-caches (.vite) are dropped while .bin stays.
        self.assertFalse((wt1 / "app/node_modules/.vite").exists())
        self.assertTrue((wt1 / "app/node_modules/.bin/tool").is_file())

        # Second worktree with identical lockfiles hard-links from CAS with ZERO npm ci calls.
        wt2 = self.tmp / "wt2"
        r2 = subprocess.run([str(FAST_WT), str(wt2), "octo-lite/wt2", "main"], env=self.env,
                            capture_output=True, text=True, check=True)
        self.assertEqual(len(self.npm_calls()), 2, "matching lockfiles must not invoke npm ci")
        self.assertIn("Linked app/node_modules in <0.5s", r2.stdout)
        self.assertEqual(
            os.stat(wt2 / "app/node_modules/pkg/installed.json").st_ino,
            os.stat(cas_pkg).st_ino,
            "cp -al hard-links share the same inode",
        )

        # Changing one package-lock.json triggers npm ci ONLY for that changed package,
        # seeding its new SHA256 in nm-cas while keeping the unchanged package hard-linked.
        (wt2 / "app/package-lock.json").write_text('{"sub":"app","v":2}\n')
        subprocess.run(["git", "-C", str(wt2), "add", "app/package-lock.json"], check=True)
        subprocess.run(
            ["git", "-C", str(wt2), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "bump"],
            check=True,
        )
        wt3 = self.tmp / "wt3"
        subprocess.run([str(FAST_WT), str(wt3), "octo-lite/wt3", "octo-lite/wt2"], env=self.env,
                       capture_output=True, text=True, check=True)
        self.assertEqual(len(self.npm_calls()), 3, "only the changed lockfile runs npm ci")
        new_hash = self.sha256(wt3 / "app/package-lock.json")
        self.assertNotEqual(new_hash, app_hash)
        self.assertTrue((self.cache / "octo-lite/nm-cas/app" / new_hash / "node_modules/pkg/installed.json").is_file())

    def test_stale_donor_checkout_is_skipped_in_favor_of_clean_install(self) -> None:
        # Simulate a stale main checkout whose package-lock.json is newer than node_modules/.package-lock.json.
        nm = self.repo / "app/node_modules/pkg"
        nm.mkdir(parents=True)
        (nm / "installed.json").write_text("stale\n")
        rec = self.repo / "app/node_modules/.package-lock.json"
        rec.write_text("stale\n")
        os.utime(rec, (1000, 1000))
        os.utime(self.repo / "app/package-lock.json", (2000, 2000))

        wt = self.tmp / "wt-stale"
        subprocess.run([str(FAST_WT), str(wt), "octo-lite/wt-stale", "main"], env=self.env,
                       capture_output=True, text=True, check=True)
        self.assertNotEqual((wt / "app/node_modules/pkg/installed.json").read_text(), "stale\n")
        self.assertEqual(len(self.npm_calls()), 2)


class FastWorktreeBaseTest(unittest.TestCase):
    """A main checkout one commit behind its origin, a bare repository beside it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.origin, self.repo, self.wt = (self.tmp / name for name in ("origin.git", "repo", "wt"))
        self.env = {**{k: v for k, v in os.environ.items() if k != "FAST_WT_NO_FETCH"},
                    "XDG_CACHE_HOME": str(self.tmp / "cache"), "FAST_WT_REPO": str(self.repo)}
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.repo))
        self.old = self.commit("old")
        self.git(self.repo, "remote", "add", "origin", str(self.origin))
        self.git(self.repo, "push", "-q", "origin", "main")
        self.new = self.commit("new")
        self.git(self.repo, "push", "-q", str(self.origin), "main")
        self.git(self.repo, "reset", "-q", "--hard", self.old)

    def git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, name: str) -> str:
        self.git(self.repo, "commit", "-q", "--allow-empty", "-m", name)
        return self.git(self.repo, "rev-parse", "HEAD")

    def provision(self, *base: str, cwd: Path | None = None, path: str = "",
                  **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(FAST_WT), path or str(self.wt), "lane", *base], env={**self.env, **env},
                              cwd=cwd or self.tmp, capture_output=True, text=True)

    def lane_ahead_of_main(self) -> tuple[Path, str, str]:
        """A lane's worktree two commits past the main checkout, and those commits."""
        lane = self.tmp / "ahead"
        self.git(self.repo, "worktree", "add", "-q", "-b", "ahead", str(lane))
        commits = []
        for name in ("lane one", "lane two"):
            self.git(lane, "commit", "-q", "--allow-empty", "-m", name)
            commits.append(self.git(lane, "rev-parse", "HEAD"))
        return lane, commits[0], commits[1]

    def drop_worktree(self) -> None:
        self.git(self.repo, "worktree", "remove", "--force", str(self.wt))
        self.git(self.repo, "branch", "-D", "lane")

    def assert_based_on(self, commit: str, r: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.git(self.wt, "rev-parse", "HEAD"), commit)
        self.assertIn(commit, r.stdout.splitlines()[-1])

    def assert_nothing_created(self, r: subprocess.CompletedProcess[str]) -> None:
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("never fetched", r.stderr)
        self.assertFalse(self.wt.exists())
        self.assertEqual(self.git(self.repo, "branch", "--list", "lane"), "")

    def test_main_as_the_base_is_the_origins_as_just_fetched(self) -> None:
        self.assert_based_on(self.new, self.provision("main"))

    def test_no_base_is_the_origins_main_as_just_fetched(self) -> None:
        self.assert_based_on(self.new, self.provision())

    def test_a_clone_whose_refspec_leaves_main_out_gets_it_too(self) -> None:
        self.git(self.repo, "config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")
        self.git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        self.assert_based_on(self.new, self.provision("main"))

    def test_a_local_main_holding_commits_the_origin_lacks_is_the_base(self) -> None:
        self.git(self.repo, "reset", "-q", "--hard", self.new)
        self.assert_based_on(self.commit("unpushed"), self.provision("main"))

    def test_another_base_is_kept(self) -> None:
        self.assert_based_on(self.old, self.provision(self.old))

    def test_a_failed_fetch_is_named_and_the_last_fetched_main_used(self) -> None:
        self.git(self.repo, "fetch", "-q", "origin")
        self.origin.rename(self.tmp / "gone.git")
        r = self.provision("main")
        self.assert_based_on(self.new, r)
        self.assertIn("could not fetch origin's main; using it as last fetched", r.stderr)

    def test_an_origin_whose_main_was_never_fetched_creates_nothing(self) -> None:
        self.git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        self.origin.rename(self.tmp / "gone.git")
        for base in ((), ("main",)):
            with self.subTest(base=base):
                self.assert_nothing_created(self.provision(*base))
        with self.subTest("no fetch asked"):
            self.assert_nothing_created(self.provision("main", FAST_WT_NO_FETCH="1"))

    def test_no_origin_uses_its_own_main(self) -> None:
        self.git(self.repo, "remote", "remove", "origin")
        r = self.provision("main")
        self.assert_based_on(self.old, r)
        self.assertEqual(r.stderr.count("fast-worktree:"), 0, r.stderr)

    def test_a_base_is_read_in_the_checkout_it_runs_in(self) -> None:
        lane, first, second = self.lane_ahead_of_main()
        for base, commit in (("HEAD", second), ("@", second), ("HEAD~1", first)):
            for repo in (str(self.repo), ""):
                with self.subTest(base=base, FAST_WT_REPO=repo):
                    r = self.provision(base, cwd=lane, FAST_WT_REPO=repo)
                    self.assert_based_on(commit, r)
                self.drop_worktree()

    def test_a_base_is_the_main_checkouts_when_run_outside_the_repository(self) -> None:
        self.lane_ahead_of_main()
        other = self.tmp / "other"
        self.git(self.tmp, "init", "-q", str(other))
        self.git(other, "commit", "-q", "--allow-empty", "-m", "other")
        for cwd in (self.tmp, other):
            with self.subTest(cwd=cwd.name):
                self.assert_based_on(self.old, self.provision("HEAD", cwd=cwd))
            self.drop_worktree()

    def test_no_base_is_the_origins_main_from_a_lanes_worktree_too(self) -> None:
        lane, _, _ = self.lane_ahead_of_main()
        self.assert_based_on(self.new, self.provision(cwd=lane))

    def test_a_relative_path_is_read_where_it_runs(self) -> None:
        lane, _, second = self.lane_ahead_of_main()
        sub = self.tmp / "sub"
        sub.mkdir()
        for cwd, commit in ((lane, second), (sub, self.old)):
            with self.subTest(cwd=cwd.name):
                self.wt = cwd / "nested"
                self.assert_based_on(commit, self.provision("HEAD", cwd=cwd, path="nested"))
            self.drop_worktree()

    def test_help_or_an_unknown_option_prints_the_usage_and_makes_nothing(self) -> None:
        def state() -> tuple[list[Path], str, str]:
            # The refs hold origin's main as last fetched, one commit behind, so a fetch shows too.
            return (sorted(self.tmp.iterdir()), self.git(self.repo, "for-each-ref"),
                    self.git(self.repo, "worktree", "list"))

        wt = str(self.wt)
        for args, code in ((("--help",), 0), (("-h",), 0), (("--help", "lane", "main"), 0),
                           (("--bogus",), 64), (("-x", "lane"), 64), ((wt, "--help"), 64),
                           ((wt, "lane", "--bogus"), 64), ((wt, "lane", "main", "--bogus"), 64)):
            with self.subTest(args=args):
                before = state()
                r = subprocess.run([str(FAST_WT), *args], env=self.env, cwd=self.tmp, capture_output=True, text=True)
                self.assertEqual(state(), before)
                self.assertEqual(r.returncode, code)
                usage, other = (r.stderr, r.stdout) if code else (r.stdout, r.stderr)
                self.assertTrue(usage.startswith("Usage: fast-worktree <worktree-path> [branch-name] [base-ref]\n"), usage)
                self.assertEqual(other, "")

    def test_an_existing_branch_or_folder_names_its_commit(self) -> None:
        self.git(self.repo, "branch", "lane", self.new)
        for state in ("branch", "folder"):
            with self.subTest(state):
                self.assert_based_on(self.new, self.provision("HEAD"))


if __name__ == "__main__":
    unittest.main()
