"""Lockfile-SHA256 content-addressed worktree provisioning via scripts/fast-worktree
(spec/domains/octo-lite.spec.html#roles-burst-offload,
#acceptance-burst-offload-fast-worktree)."""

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


if __name__ == "__main__":
    unittest.main()
