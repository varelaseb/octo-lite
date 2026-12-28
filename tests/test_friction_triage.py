"""Unit and CLI tests for scripts/octo-friction-triage."""

from __future__ import annotations

from datetime import datetime, timezone
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

SCRIPT = Path(os.environ.get("OCTO_FRICTION_SCRIPT") or Path(__file__).resolve().parents[1] / "scripts/octo-friction-triage")


def load_triage():
    loader = importlib.machinery.SourceFileLoader("octo_friction_triage", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class FrictionTriageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = load_triage()
        self.now = datetime(2026, 12, 19, 20, 0, 0, tzinfo=timezone.utc)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "octo-lite"
        (self.state / "lanes/archive/research-agent-complaints-notes").mkdir(parents=True)

    def test_biases_are_crisp_one_line_and_dash_free(self) -> None:
        self.assertEqual(len(self.mod.BIASES), 3)
        joined = "\n".join(self.mod.BIASES)
        self.assertIn("lightweight", joined)
        self.assertIn("lean and non-constraining", joined)
        self.assertIn("real time or quota", joined)
        for line in self.mod.BIASES:
            self.assertNotIn("\n", line)
            self.assertNotIn("\u2014", line)
            self.assertNotIn("\u2013", line)

    def test_collect_and_cluster_dedupes_handoffs_and_research_notes_and_gates_on_waste(self) -> None:
        # 3 recurring time-wasting complaints across 3 lanes -> actionable
        (self.state / "lanes/archive/lane-a.handoffs.jsonl").write_text(
            json.dumps({
                "at": "2026-12-19T10:00:00Z",
                "kind": "complaint",
                "name": "implementer-tur-1",
                "text": "Annoyed: test:affected ran 25 minutes on a 1-file change.",
            }) + "\n",
            encoding="utf-8",
        )
        (self.state / "lanes/lane-b.handoffs.jsonl").write_text(
            json.dumps({
                "at": "2026-12-18T15:00:00Z",
                "kind": "complaint",
                "name": "integrator-tur-2",
                "text": "bare node --test skipped DB tests and cost 10 min rerun.",
            }) + "\n",
            encoding="utf-8",
        )
        # Duplicate of lane-a complaint + one third lane complaint in research-agent-complaints
        (self.state / "lanes/archive/research-agent-complaints-notes/complaints-all.jsonl").write_text(
            "\n".join([
                json.dumps({
                    "at": "2026-12-19T09:00:00Z",
                    "lane": "lane-a",
                    "name": "implementer-tur-1",
                    "text": "test:affected ran 25 minutes on a 1-file change.",
                }),
                json.dumps({
                    "at": "2026-12-17T12:00:00Z",
                    "lane": "lane-c",
                    "name": "implementer-tur-3",
                    "text": "affected-tests selected 80 files and took 15m.",
                }),
                # Recurring cluster with 0 wasted time and 0 quota hits -> not actionable (Bias #3)
                json.dumps({"at": "2026-12-19T01:00:00Z", "lane": "l1", "name": "w1", "text": "eslint printed a warning."}),
                json.dumps({"at": "2026-12-19T02:00:00Z", "lane": "l2", "name": "w2", "text": "prettier lint output was verbose."}),
                json.dumps({"at": "2026-12-19T03:00:00Z", "lane": "l3", "name": "w3", "text": "commit hook lint message wrapped."}),
            ]) + "\n",
            encoding="utf-8",
        )

        report, md = self.mod.run_triage(state_dir=self.state, dry_run=True, file_tickets=True, now=self.now)
        self.assertEqual(report["total_complaints"], 6)
        by_key = {c["key"]: c for c in report["clusters"]}
        self.assertTrue(by_key["affected_nodetest"]["actionable"])
        self.assertEqual(by_key["affected_nodetest"]["count"], 3)
        self.assertEqual(by_key["affected_nodetest"]["lanes"], 3)
        self.assertEqual(by_key["affected_nodetest"]["minutes_wasted"], 50.0)
        self.assertFalse(by_key["lint_hooks"]["actionable"])
        self.assertEqual(report["ticket_actions"], [{
            "key": "affected_nodetest",
            "status": "would_file",
            "title": "fix(friction): Over-wide affected test selection and node --test preload skips (3 hits across 3 lanes)",
        }])
        self.assertFalse((self.state / "friction-triage-filed.json").exists())
        self.assertTrue((self.state / "friction-triage-latest.md").is_file())
        self.assertNotIn("\u2014", md)
        self.assertNotIn("\u2013", md)

    def test_a_missing_subagent_tool_is_no_herdr_spawn_wiring_fault(self) -> None:
        # spec/domains/octo-lite.spec.html#roles-one-reader: workers have no
        # subagent tool by design, unlike a file tool a session lacks.
        for name, text in (("a", "This session has no agent tool."), ("b", "This session has no write tool.")):
            (self.state / f"lanes/lane-{name}.handoffs.jsonl").write_text(json.dumps(
                {"at": "2026-12-19T10:00:00Z", "kind": "complaint", "name": name, "text": text}) + "\n")
        report, _ = self.mod.run_triage(state_dir=self.state, dry_run=True, file_tickets=False, now=self.now)
        [wiring] = [c for c in report["clusters"] if c["key"] == "nowrite_tools"]
        self.assertEqual(wiring["count"], 1)

    def test_a_complaint_appended_after_a_cut_off_line_is_collected(self) -> None:
        # spec/domains/octo-lite.spec.html#handoff-lines-json, run as the
        # command the installer links.
        row = {"at": "2026-12-19T10:00:00Z", "kind": "complaint", "name": "n", "text": "npm ci ran twice."}
        (self.state / "lanes/lane-a.handoffs.jsonl").write_text('{"at": "2026-12-19T09' + json.dumps(row) + "\n")
        command = Path(self.tmp.name) / "bin/octo-friction-triage"
        command.parent.mkdir()
        command.symlink_to(SCRIPT)
        r = subprocess.run([command, "--state-dir", self.state, "--dry-run"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads((self.state / "friction-triage-latest.json").read_text())["total_complaints"], 1)

    def test_cli_dry_run_and_ticket_filing_ledger(self) -> None:
        for idx, lane in enumerate(("lane-1", "lane-2", "lane-3"), 1):
            (self.state / f"lanes/{lane}.handoffs.jsonl").write_text(
                json.dumps({
                    "at": f"2026-12-19T0{idx}:00:00Z",
                    "kind": "complaint",
                    "name": f"worker-{idx}",
                    "text": f"box load hit 429 rate limit cooldown on turn {idx}.",
                }) + "\n",
                encoding="utf-8",
            )
        fake_bin = Path(self.tmp.name) / "bin"
        fake_bin.mkdir()
        gh_log = Path(self.tmp.name) / "gh.log"
        fake_gh = fake_bin / "gh"
        fake_gh.write_text(
            f'#!/bin/sh\necho "GH_USE_USER=$GH_USE_USER $*" >> "{gh_log}"\necho "https://github.com/o/r/issues/99"\n',
            encoding="utf-8",
        )
        fake_gh.chmod(fake_gh.stat().st_mode | stat.S_IEXEC)
        env = {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"}

        # --dry-run must never invoke gh
        dry = subprocess.run(
            ["python3", str(SCRIPT), "--state-dir", str(self.state), "--file-tickets", "--repo", "o/r", "--dry-run"],
            capture_output=True, text=True, env=env, check=True,
        )
        self.assertIn("1 actionable clusters", dry.stdout)
        self.assertFalse(gh_log.exists())

        # Live --file-tickets invokes gh with GH_USE_USER=1 once, then dedupes on second run
        subprocess.run(
            ["python3", str(SCRIPT), "--state-dir", str(self.state), "--file-tickets", "--repo", "o/r"],
            capture_output=True, text=True, env=env, check=True,
        )
        self.assertIn("GH_USE_USER=1 issue create --repo o/r", gh_log.read_text(encoding="utf-8"))
        lines_after_first = len(gh_log.read_text(encoding="utf-8").splitlines())
        subprocess.run(
            ["python3", str(SCRIPT), "--state-dir", str(self.state), "--file-tickets", "--repo", "o/r"],
            capture_output=True, text=True, env=env, check=True,
        )
        self.assertEqual(len(gh_log.read_text(encoding="utf-8").splitlines()), lines_after_first)


if __name__ == "__main__":
    unittest.main()
