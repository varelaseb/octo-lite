"""Unit and end-to-end CLI tests for scripts/octo-canary-drift-sweep."""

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

ROOT = Path(__file__).resolve().parents[1]
SWEEPER = ROOT / "scripts/octo-canary-drift-sweep"


def load_sweeper():
    loader = importlib.machinery.SourceFileLoader("octo_canary_drift_sweep", str(SWEEPER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def make_exe(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class CanaryDriftSweepUnitTest(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = load_sweeper()
        self.now = datetime(2026, 12, 19, 19, 0, 0, tzinfo=timezone.utc)

    def test_releases_paused_flags_over_1h_and_ignores_false_or_recent(self) -> None:
        findings, _ = self.mod.evaluate_releases_paused(
            [{"name": "RELEASES_PAUSED", "value": "false", "updatedAt": "2026-12-18T00:00:00Z"}],
            "Turbo-Video/Turbo-Outreach",
            self.now,
        )
        self.assertEqual(findings, [])

        findings, _ = self.mod.evaluate_releases_paused(
            [{"name": "RELEASES_PAUSED", "value": "true", "updatedAt": "2026-12-19T18:30:00Z"}],
            "Turbo-Video/Turbo-Outreach",
            self.now,
        )
        self.assertEqual(findings, [])

        findings, _ = self.mod.evaluate_releases_paused(
            [{"name": "RELEASES_PAUSED", "value": "true", "updatedAt": "2026-12-19T16:30:00Z"}],
            "Turbo-Video/Turbo-Outreach",
            self.now,
        )
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["category"], "releases_paused")

    def test_cloud_run_detects_split_digest_and_split_traffic(self) -> None:
        clean_svcs = [
            {
                "metadata": {"name": "prospect-report", "labels": {"cloud.googleapis.com/location": "us-east4"}},
                "spec": {"template": {"spec": {"containers": [{"image": "us-central1-docker.pkg.dev/p/r/app@sha256:aaaa111122223333"}]}}},
                "status": {"latestReadyRevisionName": "app-1", "traffic": [{"revisionName": "app-1", "percent": 100}]},
            },
            {
                "metadata": {"name": "prospect-report-worker", "labels": {"cloud.googleapis.com/location": "us-east4"}},
                "spec": {"template": {"spec": {"containers": [{"image": "us-central1-docker.pkg.dev/p/r/app@sha256:aaaa111122223333"}]}}},
                "status": {"latestReadyRevisionName": "worker-1", "traffic": [{"revisionName": "worker-1", "percent": 100}]},
            },
        ]
        findings, _ = self.mod.evaluate_cloud_run_services(clean_svcs)
        self.assertEqual(findings, [])

        split_svcs = [
            clean_svcs[0],
            {
                "metadata": {"name": "prospect-report-worker", "labels": {"cloud.googleapis.com/location": "us-east4"}},
                "spec": {"template": {"spec": {"containers": [{"image": "us-central1-docker.pkg.dev/p/r/app@sha256:bbbb999988887777"}]}}},
                "status": {
                    "latestReadyRevisionName": "worker-2",
                    "traffic": [
                        {"revisionName": "worker-1", "percent": 90},
                        {"revisionName": "worker-2", "percent": 10},
                    ],
                },
            },
        ]
        findings, _ = self.mod.evaluate_cloud_run_services(split_svcs)
        cats = {f["category"] for f in findings}
        self.assertIn("cloud_run_split_revision", cats)
        self.assertIn("cloud_run_split_traffic", cats)

    def test_ci_vms_flags_non_spot_qa_vm_over_12h_only(self) -> None:
        instances = [
            {
                "name": "qa-spot-old",
                "zone": "projects/topicfinder-ci/zones/us-east4-a",
                "status": "RUNNING",
                "creationTimestamp": "2026-12-18T00:00:00Z",
                "scheduling": {"provisioningModel": "SPOT", "preemptible": True},
            },
            {
                "name": "qa-standard-fresh",
                "zone": "projects/topicfinder-ci/zones/us-east4-a",
                "status": "RUNNING",
                "creationTimestamp": "2026-12-19T12:00:00Z",
                "scheduling": {"provisioningModel": "STANDARD", "preemptible": False},
            },
            {
                "name": "qa-standard-stale",
                "zone": "projects/topicfinder-ci/zones/us-east4-a",
                "status": "RUNNING",
                "creationTimestamp": "2026-12-19T01:00:00Z",
                "scheduling": {"provisioningModel": "STANDARD", "preemptible": False},
            },
        ]
        findings, _ = self.mod.evaluate_ci_vms(instances, self.now)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["category"], "stale_non_spot_qa_vm")
        self.assertIn("qa-standard-stale", findings[0]["summary"])

    def test_prod_db_detects_rollouts_trim_zero_and_zero_call_vertex(self) -> None:
        payload = {
            "rollouts": [
                {
                    "key": "rollout_stage:grad_null",
                    "updated_at": "2026-12-18T00:00:00+00",
                    "value_jsonb": {"stage": "full", "winner": None},
                },
                {
                    "key": "rollout_stage:stuck_canary",
                    "updated_at": "2026-12-15T00:00:00+00",
                    "value_jsonb": {"auto": True, "stage": "early_testers", "since": "2026-12-15T00:00:00Z", "hold": None},
                },
                {
                    "key": "rollout_stage:fresh_canary",
                    "updated_at": "2026-12-19T05:00:00+00",
                    "value_jsonb": {"auto": True, "stage": "early_testers", "since": "2026-12-19T05:00:00Z", "hold": None},
                },
            ],
            "trim_drain": [
                {
                    "key": "ai_pipeline_backfill_subject_trim",
                    "updated_at": "2026-12-18T04:14:26+00",
                    "value_jsonb": {
                        "first_seen_at": "2026-12-18T04:14:24Z",
                        "report": {"settled_backfill_subject_payload_trim": {"rows": 2507443, "needed": True}},
                    },
                },
                {
                    "key": "ingestion_history_payload_trim_1206",
                    "updated_at": "2026-12-19T18:59:00+00",
                    "value_jsonb": {
                        "go": {"actor": "auto"},
                        "trimmed_rows": 665445,
                        "report": {"settled_history_payload_trim": {"rows": 13247308, "needed": True}},
                    },
                },
            ],
            "active_pipelines": [
                {
                    "pipeline_key": "vertex-canary-reader",
                    "model": "gemini-2.5-flash-vertex",
                    "activated_at": "2026-12-18T10:00:00+00",
                    "calls_24h": 0,
                }
            ],
            "move_settings": [],
            "vertex_usage": [],
        }
        findings, _ = self.mod.evaluate_prod_db(payload, self.now)
        cats = [f["category"] for f in findings]
        self.assertIn("rollout_graduated_no_winner", cats)
        self.assertIn("rollout_stuck", cats)
        self.assertIn("trim_drain_stuck_zero", cats)
        self.assertIn("canary_pipeline_zero_calls", cats)
        self.assertEqual(len(findings), 4)


class CanaryDriftSweepCLITest(unittest.TestCase):
    def _run_cli(self, gh_json: str, db_json: str, extra_args: list[str]) -> tuple[int, str, Path, Path]:
        tmp = Path(tempfile.mkdtemp(prefix="sweep-test-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)], check=False))
        fake_bin = tmp / "bin"
        fake_bin.mkdir()
        state_dir = tmp / "state"
        state_dir.mkdir()
        (state_dir / "operator.toml").write_text('pane = "wD:p1M4"\n', encoding="utf-8")
        say_log = tmp / "herdr-say.log"

        make_exe(fake_bin / "gh", f"#!/usr/bin/env sh\nprintf '%s' '{gh_json}'\n")
        make_exe(
            fake_bin / "gcloud",
            '#!/usr/bin/env sh\nprintf "[]"\n',
        )
        make_exe(fake_bin / "prod-psql", f"#!/usr/bin/env sh\nprintf '%s' '{db_json}'\n")
        make_exe(
            fake_bin / "herdr-say",
            f'#!/usr/bin/env sh\nprintf "%s|%s\\n" "$1" "$2" >> "{say_log}"\n',
        )

        env = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        }
        proc = subprocess.run(
            [str(SWEEPER), "--state-dir", str(state_dir), *extra_args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode, proc.stdout, state_dir, say_log

    def test_clean_sweep_exits_zero_and_stays_quiet(self) -> None:
        gh_json = json.dumps([{"name": "RELEASES_PAUSED", "value": "false", "updatedAt": "2026-12-19T18:00:00Z"}])
        db_json = json.dumps({"rollouts": [], "trim_drain": [], "move_settings": [], "active_pipelines": [], "vertex_usage": []})
        rc, _, state_dir, say_log = self._run_cli(gh_json, db_json, [])
        self.assertEqual(rc, 0)
        self.assertTrue((state_dir / "canary-drift-latest.md").is_file())
        self.assertTrue((state_dir / "canary-drift-latest.json").is_file())
        self.assertFalse(say_log.exists())

    def test_drift_pings_operator_unless_dry_run(self) -> None:
        gh_json = json.dumps([{"name": "RELEASES_PAUSED", "value": "true", "updatedAt": "2026-12-18T00:00:00Z"}])
        db_json = json.dumps({"rollouts": [], "trim_drain": [], "move_settings": [], "active_pipelines": [], "vertex_usage": []})

        rc, out, _, say_log = self._run_cli(gh_json, db_json, ["--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("RELEASES_PAUSED=true", out)
        self.assertFalse(say_log.exists())

        rc, _, state_dir, say_log = self._run_cli(gh_json, db_json, [])
        self.assertEqual(rc, 0)
        self.assertTrue(say_log.is_file())
        logged = say_log.read_text(encoding="utf-8")
        self.assertIn("wD:p1M4|", logged)
        self.assertIn("RELEASES_PAUSED=true", logged)
        self.assertIn(str(state_dir / "canary-drift-latest.md"), logged)


if __name__ == "__main__":
    unittest.main()
