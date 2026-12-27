"""The report skill's self-check passes a report folder that keeps the folder and
page rules and names each fault of one that does not, and its capture writes a
screen whole into the folder, or nothing when the page cannot be reached. Spec:
spec/domains/octo-lite.spec.html#roles-report-folder, #roles-report-visual,
#roles-report-gallery; criteria #acceptance-report-folder,
#acceptance-research-visual-source, #acceptance-research-gallery,
#acceptance-research-gallery-screen, #acceptance-report-self-check-driver, and
spec/domains/install.spec.html#install-recorder. It runs the skill's own self-check.mjs and
capture.mjs by the commands its SKILL.md gives, through the installed skill
link, in a browser: run `npm ci && npx playwright-core install chromium` at the
clone root once per clone. Only the GitHub fixture links outside the folder,
into repos no one can fetch anonymously, which a stand-in `gh` on PATH answers
as the box's authenticated gh would."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/report/SKILL.md"
COMMAND = "node ~/.claude/skills/report/self-check.mjs <report folder>"
CAPTURE = "node ~/.claude/skills/report/capture.mjs <url> <report folder>/screens/<name>.png [--width 1280] [--dark]"
STYLE = "body{font:16px system-ui;margin:1rem}@media (prefers-color-scheme: dark){body{background:#111;color:#eee}}"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
SUMMARY = """<header data-anchor="top" id="top"><h1>Teams ship weekly</h1><p>62% of teams, against 30% a year ago.</p></header>
<figure data-anchor="chart" id="chart"><a href="findings.html#f1"><svg viewBox="0 0 358 40"><rect width="222" height="16"/>
<text x="4" y="32" fill="currentColor">62% of teams</text></svg></a><figcaption>Teams shipping weekly.</figcaption></figure>
<figure data-anchor="screen-docs" id="screen-docs"><a href="findings.html#f2"><img src="screens/docs-ship.png" alt="Docs: ships weekly"></a>
<figcaption>Docs: ships weekly.</figcaption></figure>
<figure class="idea pick" data-anchor="idea-margin" id="idea-margin"><a href="findings.html#f3"><img src="ideas/margin.png" alt="Ours: margin"></a>
<figcaption><strong>Idea, the pick: margin.</strong> From <a href="findings.html#f2">Docs</a>.</figcaption></figure>
<section data-anchor="pick" id="pick" data-answers="Weekly, Monthly">
<h2 data-anchor="pick-q" id="pick-q">Ship weekly?</h2>
<p data-anchor="pick-why" id="pick-why">Weekly: <a href="findings.html#f1">most teams do</a>.</p>
</section>
<footer data-anchor="how" id="how"><p>Read public posts without changing anything.</p></footer>"""
FINDING = """<article class="finding" data-anchor="{id}" id="{id}"><p>Most teams ship weekly.</p>
<a href="query-a.txt">query</a> <time datetime="2026-11-20">2026-11-20</time> <span class="trust">{trust}</span></article>"""
SCREEN = """<article class="finding" data-anchor="f2" id="f2"><p>Docs ships weekly.</p><img src="screens/docs-ship.png" alt="Docs, whole">
<a href="query-a.txt">Docs</a> <time datetime="2026-11-20">2026-11-20</time> <span class="trust">primary</span></article>"""
IDEA = """<article class="finding" data-anchor="f3" id="f3"><p>Margin, from <a href="#f2">Docs</a>.</p><img src="ideas/margin.png" alt="Ours: margin, whole">
<time datetime="2026-11-21">2026-11-21</time> <span class="trust">primary</span></article>"""
FINDINGS = '<h1 data-anchor="title" id="title">Findings</h1>\n' + "\n".join([FINDING.format(id="f1", trust="primary"), SCREEN, IDEA])
FILES = {"query-a.txt": "query=ship weekly\n", "screens/docs-ship.png": PNG, "ideas/margin.png": PNG}


def page(body: str, title: str = "Teams ship weekly") -> str:
    return ('<!doctype html>\n<html lang="en">\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"<title>{title}</title>\n<style>{STYLE}</style>\n<body>\n{body}\n</body>\n</html>\n")


def write(folder: Path, files: dict[str, str | bytes]) -> Path:
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(text if isinstance(text, bytes) else text.encode())
    return folder


class ReportSelfCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        text = SKILL.read_text(encoding="utf-8")
        self.assertIn(f"```sh\n{COMMAND}\n```", text.split("\n## Self-check\n", 1)[1])
        self.assertIn(f"```sh\n  {CAPTURE}\n  ```", text.split("\n## Pictures\n", 1)[1].split("\n## ", 1)[0])
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        # The command runs the file through the installed skill link.
        home = self.tmp / "home"
        (home / ".claude/skills").mkdir(parents=True)
        (home / ".claude/skills/report").symlink_to(ROOT / "skills/report")
        (self.tmp / "scratch").mkdir()
        chrome = os.environ.get("CHROME_PATH") or subprocess.run(
            ["node", "-e", "console.log(require('playwright-core').chromium.executablePath())"],
            cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        self.env = {**os.environ, "HOME": str(home), "TMPDIR": str(self.tmp / "scratch"), "CHROME_PATH": chrome}

    def self_check(self, folder: Path) -> list[str]:
        r = subprocess.run(["bash", "-c", COMMAND.replace("<report folder>", '"$1"'), "bash", str(folder)],
                           env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.splitlines()

    def test_a_folder_keeping_the_rules_is_ok(self) -> None:
        folder = write(self.tmp / "good", {"summary.html": page(SUMMARY), "findings.html": page(FINDINGS), **FILES})
        self.assertEqual(self.self_check(folder), ["ok"])
        for shot in ("summary-390-light.png", "summary-390-dark.png", "summary-1280-light.png"):
            self.assertTrue((self.tmp / "scratch" / shot).is_file(), shot)

    def test_each_fault_planted_in_a_folder_is_named(self) -> None:
        folder = self.tmp / "bad"
        write(folder, {
            "summary.html": page(SUMMARY + '\n<div data-anchor="wide" id="wide" style="width:1000px">wide</div>'
                                 '\n<p data-anchor="more" id="more"><a href="gone.html">gone</a>'
                                 ' <a href="findings.html#nowhere">nowhere</a></p>'
                                 '\n<figure data-anchor="loose-chart" id="loose-chart"><svg viewBox="0 0 10 10"></svg></figure>'
                                 '\n<figure class="idea" data-anchor="loose-idea" id="loose-idea"><img src="ideas/margin.png" alt="Ours: pins"></figure>'
                                 '\n<figure data-anchor="lost" id="lost"><a href="findings.html#f2"><img src="screens/gone.png" alt="gone"></a></figure>'),
            "findings.html": page(FINDINGS + "\n<script></script>\n" + FINDING.format(id="f1", trust="primary")
                                  + "\n<p>loose</p>\n" + FINDING.format(id="f4", trust="blog")),
            "round-1/summary.html": page('<p data-anchor="r" id="s" data-comment-thread="1">old</p>', title=""),
            "Notes.txt": "mine\n",
            **FILES,
        })
        rules = "needs a title and a dark scheme, no script, form, frame, plugin, or data-comment-*"
        self.assertEqual(set(self.self_check(folder)), {
            "summary.html scrolls sideways at 390px",
            "Notes.txt: name not [a-z0-9-]+",
            f"summary.html: {(folder / 'gone.html').as_uri()} not found",
            f"summary.html: {(folder / 'findings.html').as_uri()}#nowhere has no such anchor",
            "summary.html: picture in loose-chart links no finding",
            "summary.html: picture in loose-idea links no finding",
            f"summary.html: {(folder / 'screens/gone.png').as_uri()} not found",
            f"findings.html: {rules}",
            "findings.html: anchor f1 not unique or not its id",
            "findings.html: 1 blocks without data-anchor",
            "findings.html: finding f4 lacks a source link, a date read, or a trust label",
            f"round-1/summary.html: {rules}",
            "round-1/summary.html: anchor !r not unique or not its id",
        })

    def capture(self, url: str, name: str, options: str = "") -> subprocess.CompletedProcess[str]:
        folder = self.tmp / "report"
        (folder / "screens").mkdir(parents=True, exist_ok=True)
        command = CAPTURE.replace("<url>", '"$1"').replace("<report folder>", '"$2"').replace("<name>", name)
        return subprocess.run(["bash", "-c", command.replace(" [--width 1280] [--dark]", options), "bash", url, str(folder)],
                              env=self.env, capture_output=True, text=True, timeout=120)

    def test_capture_writes_a_screen_whole_into_the_folder(self) -> None:
        # spec #roles-report-visual: a screen is captured whole, top to bottom.
        site = write(self.tmp / "site", {"index.html": page('<p data-anchor="p" id="p" style="height:3000px">tall</p>')})
        r = self.capture((site / "index.html").as_uri(), "site-tall", " --width 800")
        self.assertEqual(r.returncode, 0, r.stderr)
        shot = (self.tmp / "report/screens/site-tall.png").read_bytes()
        self.assertEqual(shot[:8], b"\x89PNG\r\n\x1a\n")
        # A PNG's IHDR holds its width and height after the 16-byte header; the full page is taller than a viewport.
        self.assertEqual(int.from_bytes(shot[16:20], "big"), 800)
        self.assertGreater(int.from_bytes(shot[20:24], "big"), 3000)

    def test_capture_writes_nothing_for_a_page_it_cannot_reach(self) -> None:
        # A page that never loads is no screen: the capture fails, naming the error, and leaves no file for a summary to show.
        r = self.capture((self.tmp / "site/gone.html").as_uri(), "site-gone")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ERR_FILE_NOT_FOUND", r.stderr)
        self.assertEqual(sorted((self.tmp / "report/screens").iterdir()), [])

    def test_a_link_into_a_private_github_repo_reads_through_gh(self) -> None:
        repo, sha = "varelaseb/report-fixture-private", "0123456789abcdef0123456789abcdef01234567"
        at = f"repos/{repo}"
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "reads").write_text("\n".join([at, f"{at}/contents/docs/a.md?ref={sha}",
                                                  f"{at}/contents/docs?ref=feature/x", f"{at}/pulls/7"]) + "\n")
        (bin_dir / "gh").write_text('#!/bin/sh\nfor a; do last=$a; done\n'
                                    'grep -qxF -- "$last" "$(dirname "$0")/reads" && exit 0\n'
                                    "echo 'gh: Not Found (HTTP 404)' >&2; exit 1\n")
        (bin_dir / "gh").chmod(0o755)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        reads = [f"https://github.com/{repo}", f"https://github.com/{repo}/blob/{sha}/docs/a.md#L3",
                 f"https://raw.githubusercontent.com/{repo}/{sha}/docs/a.md",
                 f"https://github.com/{repo}/tree/feature/x/docs", f"https://github.com/{repo}/pull/7"]
        unread = [f"https://github.com/{repo}/blob/{sha}/docs/gone.md", f"https://github.com/{repo}/blob/main/docs/a.md",
                  f"https://github.com/{repo}/pull/8", "https://github.com/varelaseb/report-fixture-unread"]
        links = " ".join(f'<a href="{u}">{i}</a>' for i, u in enumerate(reads + unread))
        folder = write(self.tmp / "gh", {"summary.html": page(SUMMARY), **FILES,
                                         "findings.html": page(FINDINGS + f'\n<p data-anchor="gh" id="gh">{links}</p>')})
        self.assertEqual(set(self.self_check(folder)), {f"findings.html: {u} answers gh: Not Found (HTTP 404)" for u in unread})

    def use_a_clone_without_packages(self, *, box: bool) -> Path:
        """Install the skill from a clone with no installed packages, nothing set by hand, on a box where
        octo-lite is installed, as its onboarding file says, or not; returns that clone."""
        clone, home = self.tmp / "clone", Path(self.env["HOME"])
        shutil.copytree(ROOT / "skills", clone / "skills", symlinks=True, ignore=shutil.ignore_patterns("node_modules"))
        (home / ".claude/skills/report").unlink()
        (home / ".claude/skills/report").symlink_to(clone / "skills/report")
        for name in ("CHROME_PATH", "NODE_PATH", "XDG_STATE_HOME"):
            self.env.pop(name, None)
        # The box's home holds the driver's Chromium; this fake home does not.
        self.env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
        if box:
            step = [str(ROOT / "scripts/install-octo-lite"), "--after-pull", "--prefix", "/box"]
            onboarding = home / ".local/state/octo-lite/onboarding.toml"
            onboarding.parent.mkdir(parents=True)
            onboarding.write_text(f'status = "done"\nafter_pull = {json.dumps(step)}\n')
        return clone

    def test_a_clone_without_packages_uses_the_boxs_driver_and_browser(self) -> None:
        # #acceptance-report-self-check-driver
        self.use_a_clone_without_packages(box=True)
        folder = write(self.tmp / "good", {"summary.html": page(SUMMARY), "findings.html": page(FINDINGS), **FILES})
        self.assertEqual(self.self_check(folder), ["ok"])
        r = self.capture((folder / "summary.html").as_uri(), "summary")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.tmp / "report/screens/summary.png").is_file())

    def test_a_driver_without_its_chromium_uses_the_boxs_chrome(self) -> None:
        # The clone's own driver comes first; a stand-in for one whose Chromium is not installed, beside a Chrome.
        driver = self.use_a_clone_without_packages(box=False) / "node_modules/playwright-core"
        driver.mkdir(parents=True)
        (driver / "index.js").write_text(
            f"const real = require({json.dumps(str(ROOT / 'node_modules/playwright-core'))})\n"
            "module.exports = { errors: real.errors, chromium: { launch: async options => {\n"
            "  if (options.channel !== 'chrome') throw new Error(\"Executable doesn't exist\")\n"
            "  return real.chromium.launch()\n} } }\n")
        folder = write(self.tmp / "good", {"summary.html": page(SUMMARY), "findings.html": page(FINDINGS), **FILES})
        self.assertEqual(self.self_check(folder), ["ok"])

    def test_no_driver_names_it_and_the_installer(self) -> None:
        self.use_a_clone_without_packages(box=False)
        r = self.capture("about:blank", "blank")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("playwright-core is not installed: run install-octo-lite", r.stderr)


if __name__ == "__main__":
    unittest.main()
