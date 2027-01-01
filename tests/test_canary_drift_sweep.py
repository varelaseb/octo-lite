"""Unit and end-to-end CLI tests for scripts/octo-canary-drift-sweep."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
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
        findings, _ = self.mod.evaluate_cloud_run_services(clean_svcs, self.now, self.fail)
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
        app, worker = ("app-1", "us-east4"), ("worker-2", "us-east4")
        both = ["cloud_run_split_traffic", "cloud_run_split_revision"]
        for name, ages, expected in (
            ("release under way", {app: 5000, worker: 29}, []),
            ("other service of the group releasing", {app: 5, worker: 5000}, ["cloud_run_split_traffic"]),
            ("split outlasts the release", {app: 5000, worker: 30}, both),
            ("ages unread", {}, both),
        ):
            with self.subTest(name):
                asked = []

                def read_created(revs):
                    asked.append(revs)
                    return {rev: self.now - timedelta(minutes=age) for rev, age in ages.items()}

                findings, _ = self.mod.evaluate_cloud_run_services(split_svcs, self.now, read_created)
                self.assertEqual([f["category"] for f in findings], expected)
                self.assertEqual(asked, [{app, worker}])

    def test_cloud_run_unpromoted_revision_waits_out_a_release_by_newest_created(self) -> None:
        svc = {
            "metadata": {"name": "api", "labels": {"cloud.googleapis.com/location": "us-east4"}},
            "status": {
                "latestReadyRevisionName": "api-2",
                "latestCreatedRevisionName": "api-3",
                "traffic": [{"revisionName": "api-1", "percent": 100}],
            },
        }
        for age, expected in ((10, []), (45, ["cloud_run_unpromoted_revision"])):
            created = {("api-3", "us-east4"): self.now - timedelta(minutes=age)}
            findings, _ = self.mod.evaluate_cloud_run_services([svc], self.now, lambda revs: created)
            self.assertEqual([f["category"] for f in findings], expected)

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
                    "key": key,
                    "updated_at": "2026-12-18T04:14:26+00",
                    "value_jsonb": {
                        "first_seen_at": "2026-12-18T04:14:24Z",
                        "report": {"settled_payload_trim": {"rows": 2507443, "needed": True}},
                    },
                }
                for key in ("stuck_payload_trim", "ai_pipeline_backfill_subject_trim")
            ] + [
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
        findings, _ = self.mod.evaluate_prod_db(payload, self.now, lambda: None, lambda keys: {})
        cats = [f["category"] for f in findings]
        self.assertIn("rollout_graduated_no_winner", cats)
        self.assertIn("rollout_stuck", cats)
        self.assertIn("trim_drain_stuck_zero", cats)
        self.assertIn("canary_pipeline_zero_calls", cats)
        self.assertEqual(len(findings), 4)
        # Off for good, so never listed.
        self.assertNotIn("ai_pipeline_backfill_subject_trim", json.dumps(findings))


REPO = "acme/app"
SERVICES = ("run", "services", "list", "--format=json")
CLEAN_DB = {"rollouts": [], "trim_drain": [], "move_settings": [], "active_pipelines": [], "vertex_usage": []}
PIPELINES_TOML = """
[[pipelines]]
key = "vertex-judge"
paused_at_zero = "matching.daily_stop_usd"
[[pipelines]]
key = "vertex-plain"
[[pipelines]]
key = "vertex-switched"
paused_at_off = "ACME_LOOK"
"""
# A rollout registry over several files, as the repo's is: folder, then file by file.
REGISTRY = {
    "config": {
        "accountSwitches.js": (
            "const { ENDED_ROLLOUT_DEFS } = require('./ended');\n"
            "const ROLLOUTS = { ...require('./filed'), [require('../../shared/cards.cjs').KEY]: {} };\n"
            "module.exports = { rollouts: () => ROLLOUTS, ENDED_ROLLOUT_DEFS };\n"
        ),
        "filed.js": "module.exports = { blue_door: { versions: ['a', 'b'] }, slow_door: {} };\n",
        "ended.js": (
            "module.exports = { ENDED_ROLLOUT_DEFS: {\n"
            "  red_door: { versions: ['a', 'b'], winner: 'b' }, old_door: {}, tied_door: { versions: ['a', 'b'] },\n"
            "} };\n"
        ),
    },
    "shared": {"cards.cjs": "module.exports = { KEY: 'card_door' };\n"},
}


def registry(files: dict[str, dict[str, str]] = REGISTRY) -> dict[tuple[str, ...], str]:
    """GitHub's answer holding these files, by the sweep's call for it."""
    folders = {"config": "tools/prospect-report/src/config", "shared": "tools/prospect-report/shared"}
    repository = {
        name: {
            "entries": [
                {"path": f"{folder}/{file}", "object": {"text": text}} for file, text in files[name].items()
            ] + [{"path": f"{folder}/a-folder", "object": {}}]
        }
        for name, folder in folders.items()
    }
    owner, name = REPO.split("/")
    query = load_sweeper().REGISTRY_QUERY
    call = ("gh", "api", "graphql", "-f", f"owner={owner}", "-f", f"name={name}", "-f", f"query={query}")
    return {call: json.dumps({"data": {"repository": repository}})}


def gcloud(project: str, *args: str) -> tuple[str, ...]:
    return ("gcloud", "--account=sweeper", f"--project={project}", "--quiet", *args)


def describe(revision: str) -> tuple[str, ...]:
    return gcloud(
        "prod", "run", "revisions", "describe", revision, "--region", "us-east4",
        "--format=value(metadata.creationTimestamp)",
    )


def config(name: str) -> tuple[str, ...]:
    path = f"repos/{REPO}/contents/tools/prospect-report/config/{name}"
    return ("gh", "api", path, "-H", "Accept: application/vnd.github.raw")


def ago(minutes: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class CanaryDriftSweepCLITest(unittest.TestCase):
    def _run_cli(
        self,
        gh_json: str,
        db_json: str,
        extra_args: list[str],
        answers: dict[tuple[str, ...], str] | None = None,
    ) -> tuple[int, str, Path, Path]:
        """Run the sweep on fakes that answer only the exact command lines listed, and fail any other."""
        tmp = Path(tempfile.mkdtemp(prefix="sweep-test-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)], check=False))
        fake_bin = tmp / "bin"
        fake_bin.mkdir()
        state_dir = tmp / "state"
        state_dir.mkdir()
        (state_dir / "operator.toml").write_text('pane = "wD:p1M4"\n', encoding="utf-8")
        say_log = tmp / "herdr-say.log"

        vm_format = (
            "--format=json(name,zone,status,creationTimestamp,"
            "scheduling.provisioningModel,scheduling.preemptible)"
        )
        known = {
            ("gh", "variable", "list", "-R", REPO, "--json", "name,value,updatedAt"): gh_json,
            gcloud("prod", *SERVICES): "[]",
            gcloud("ci", "compute", "instances", "list", vm_format): "[]",
            ("prod-psql", "--ro", "-At", "-v", "ON_ERROR_STOP=1", "-c", load_sweeper().PROD_DB_SQL): db_json,
            **(answers or {}),
        }
        for tool in ("gh", "gcloud", "prod-psql"):
            make_exe(
                fake_bin / tool,
                f"#!{sys.executable}\nimport sys\n"
                f"out = {known!r}.get(({tool!r}, *sys.argv[1:]))\n"
                "sys.exit('unexpected call') if out is None else print(out)\n",
            )
        make_exe(
            fake_bin / "herdr-say",
            f'#!/usr/bin/env sh\nprintf "%s|%s\\n" "$1" "$2" >> "{say_log}"\n',
        )

        env = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        }
        proc = subprocess.run(
            [
                str(SWEEPER), "--state-dir", str(state_dir), "--repo", REPO, "--gcp-account", "sweeper",
                "--gcp-project", "prod", "--ci-project", "ci", *extra_args,
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode, proc.stdout, state_dir, say_log

    def _report(self, db: dict, answers: dict[tuple[str, ...], str]) -> tuple[dict, str, bool]:
        rc, _, state_dir, say_log = self._run_cli("[]", json.dumps(db), [], answers)
        self.assertEqual(rc, 0)
        report = json.loads((state_dir / "canary-drift-latest.json").read_text(encoding="utf-8"))
        markdown = (state_dir / "canary-drift-latest.md").read_text(encoding="utf-8")
        return report, markdown, say_log.exists()

    def test_split_raises_only_once_it_outlasts_the_release(self) -> None:
        services = json.dumps([
            {
                "metadata": {"name": "api", "labels": {"cloud.googleapis.com/location": "us-east4"}},
                "status": {
                    "latestCreatedRevisionName": "api-2",
                    "latestReadyRevisionName": "api-2",
                    "traffic": [{"revisionName": "api-1", "percent": 90}, {"revisionName": "api-2", "percent": 10}],
                },
            }
        ])
        for name, age, raised, errors in (
            ("release under way", {describe("api-2"): ago(5)}, False, 0),
            ("outlasts the release", {describe("api-2"): ago(45)}, True, 0),
            ("age unreadable", {}, True, 1),
        ):
            with self.subTest(name):
                report, _, pinged = self._report(CLEAN_DB, {gcloud("prod", *SERVICES): services, **age})
                cats = [f["category"] for f in report["findings"]]
                self.assertEqual(cats, ["cloud_run_split_traffic"] if raised else [])
                self.assertEqual(len(report["probe_errors"]), errors, report["probe_errors"])
                self.assertEqual(pinged, raised)

    def test_idle_pipeline_raises_unless_its_limit_is_zero(self) -> None:
        def files(limit: str) -> dict[tuple[str, ...], str]:
            return {
                config("pipeline-paid-operations.toml"): PIPELINES_TOML,
                config("app.toml"): f"[matching]\ndaily_stop_usd = {limit}\n",
            }

        for name, key, answers, raised, errors in (
            ("limit 0", "vertex-judge", files("0"), False, 0),
            ("limit above 0", "vertex-judge", files("25"), True, 0),
            ("no limit named", "vertex-plain", files("0"), True, 0),
            ("limit unreadable", "vertex-judge", {}, True, 1),
            ("limit file broken", "vertex-judge", files("= 0"), True, 1),
        ):
            with self.subTest(name):
                pipe = {"pipeline_key": key, "model": "gemini", "activated_at": ago(600), "calls_24h": 0}
                report, markdown, pinged = self._report({**CLEAN_DB, "active_pipelines": [pipe]}, answers)
                cats = [f["category"] for f in report["findings"]]
                self.assertEqual(cats, ["canary_pipeline_zero_calls"] if raised else [])
                self.assertEqual(len(report["probe_errors"]), errors, report["probe_errors"])
                self.assertEqual(pinged, raised)
                off = [] if raised else ["vertex-judge (gemini): matching.daily_stop_usd is 0"]
                self.assertEqual(report["checks"]["prod_db"]["off_on_purpose"], off)
                self.assertEqual("## Off on Purpose" in markdown, not raised)

    def test_idle_pipeline_raises_unless_its_own_switch_is_off(self) -> None:
        files = {config("pipeline-paid-operations.toml"): PIPELINES_TOML, config("app.toml"): ""}

        def env(service: list[dict], job: list[dict] | None) -> dict[tuple[str, ...], str]:
            pod = {"containers": [{"image": "app"}, {"env": [{"name": "OTHER", "value": "on"}, *service]}]}
            inner = {"template": {"spec": {"containers": [{"env": job}]}}}
            return {
                gcloud("prod", *SERVICES): json.dumps([{"spec": {"template": {"spec": pod}}}]),
                gcloud("prod", "run", "jobs", "list", "--format=json"): json.dumps(
                    [{"spec": {"template": {"spec": inner}}}]
                ),
            }

        def setting(value: str) -> list[dict]:
            return [{"name": "ACME_LOOK", "value": value}]

        unset = env([], [])
        for name, stored, answers, raised, errors in (
            ("stored off", {"ACME_LOOK": "off"}, {}, False, 0),
            ("stored undo", {"ACME_LOOK": "undo"}, {}, False, 0),
            ("stored on", {"ACME_LOOK": "40"}, unset, True, 0),
            ("stored on, environment off", {"ACME_LOOK": "40"}, env(setting("off"), []), True, 0),
            ("set nowhere", {"OTHER": "on"}, unset, False, 0),
            ("no stored switch at all", None, unset, False, 0),
            ("a service turns it off", {}, env(setting("off"), []), False, 0),
            ("a service turns it on", {}, env(setting("40"), []), True, 0),
            ("a job turns it on", {}, env(setting("off"), setting("40")), True, 0),
            ("its value is not shown", {}, env([{"name": "ACME_LOOK", "valueFrom": {}}], []), True, 0),
            ("environment unreadable", {}, {}, True, 1),
            ("a container's environment is null", {}, env([], None), True, 1),
        ):
            with self.subTest(name):
                pipe = {"pipeline_key": "vertex-switched", "model": "gemini", "activated_at": ago(600), "calls_24h": 0}
                db = {**CLEAN_DB, "active_pipelines": [pipe], "switches": stored}
                report, markdown, pinged = self._report(db, {**files, **answers})
                cats = [f["category"] for f in report["findings"]]
                self.assertEqual(cats, ["canary_pipeline_zero_calls"] if raised else [])
                self.assertEqual(len(report["probe_errors"]), errors, report["probe_errors"])
                self.assertEqual(pinged, raised)
                off = [] if raised else ["vertex-switched (gemini): ACME_LOOK is off"]
                self.assertEqual(report["checks"]["prod_db"]["off_on_purpose"], off)
                self.assertEqual("## Off on Purpose" in markdown, not raised)

    def test_rollout_row_raises_only_while_the_code_holds_it_open(self) -> None:
        full = {"stage": "full", "winner": None}
        stuck = {"stage": "early_testers", "auto": True, "since": ago(4 * 24 * 60)}
        held = {"stage": "early_testers", "hold": ago(4 * 24 * 60)}

        def without(folder: str, file: str) -> dict[str, dict[str, str]]:
            return {**REGISTRY, folder: {name: text for name, text in REGISTRY[folder].items() if name != file}}

        def with_file(file: str, text: str) -> dict[str, dict[str, str]]:
            return {**REGISTRY, "config": {**REGISTRY["config"], file: text}}

        no_winner, is_stuck = "rollout_graduated_no_winner", "rollout_stuck"
        for name, door, value, answers, expected, errors in (
            ("ended, its winner in the code", "red_door", full, registry(), None, 0),
            ("ended, never a comparison", "old_door", full, registry(), None, 0),
            ("ended, its row left at a stage", "old_door", stuck, registry(), None, 0),
            ("ended, no winner in the code either", "tied_door", full, registry(), no_winner, 0),
            ("current, at Full with no winner", "blue_door", full, registry(), no_winner, 0),
            ("current, stuck", "slow_door", stuck, registry(), is_stuck, 0),
            ("current, past its hold", "slow_door", held, registry(), "rollout_past_hold", 0),
            ("current, from the shared folder", "card_door", stuck, registry(), is_stuck, 0),
            ("no longer in the code, stuck", "gone_door", stuck, registry(), "leftover", 0),
            ("no longer in the code, at Full", "gone_door", full, registry(), "leftover", 0),
            ("registry unreadable", "red_door", full, {}, no_winner, 1),
            ("repository null", "red_door", full,
             {call: '{"data": {"repository": null}}' for call in registry()}, no_winner, 1),
            ("registry reads outside its folders", "red_door", full,
             registry(with_file("filed.js", f"require('fs').readFileSync({str(SWEEPER)!r});\n"
                                "module.exports = { blue_door: {} };\n")), no_winner, 1),
            ("a registry file gone", "red_door", full, registry(without("config", "filed.js")), no_winner, 1),
            ("a shared file gone", "gone_door", stuck, registry(without("shared", "cards.cjs")), is_stuck, 1),
            ("no current rollout", "gone_door", stuck,
             registry(with_file("accountSwitches.js", "exports.rollouts = () => ({});\n"
                                "exports.ENDED_ROLLOUT_DEFS = { red_door: {} };\n")), is_stuck, 1),
            ("no ended rollout", "red_door", full,
             registry(with_file("ended.js", "exports.ENDED_ROLLOUT_DEFS = {};\n")), no_winner, 1),
            ("ended list renamed", "red_door", full, registry(with_file("ended.js", "exports.ENDED = {};\n")),
             no_winner, 1),
        ):
            with self.subTest(name):
                row = {"key": f"rollout_stage:{door}", "updated_at": ago(5), "value_jsonb": value}
                report, markdown, pinged = self._report({**CLEAN_DB, "rollouts": [row]}, answers)
                leftover = expected == "leftover"
                raised = expected is not None and not leftover
                self.assertEqual([f["category"] for f in report["findings"]], [expected] if raised else [])
                self.assertEqual(pinged, raised)
                self.assertEqual(len(report["probe_errors"]), errors, report["probe_errors"])
                self.assertEqual("rollout registry unread" in markdown, bool(errors))
                self.assertEqual(report["checks"]["prod_db"]["leftover_rollouts"], [row["key"]] if leftover else [])
                self.assertEqual("## Leftover Rows" in markdown, leftover)

    def test_clean_sweep_exits_zero_and_stays_quiet(self) -> None:
        gh_json = json.dumps([{"name": "RELEASES_PAUSED", "value": "false", "updatedAt": "2026-12-19T18:00:00Z"}])
        db_json = json.dumps(CLEAN_DB)
        rc, _, state_dir, say_log = self._run_cli(gh_json, db_json, [])
        self.assertEqual(rc, 0)
        self.assertTrue((state_dir / "canary-drift-latest.md").is_file())
        report = json.loads((state_dir / "canary-drift-latest.json").read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "clean")
        self.assertFalse(say_log.exists())

    def test_drift_pings_operator_unless_dry_run(self) -> None:
        gh_json = json.dumps([{"name": "RELEASES_PAUSED", "value": "true", "updatedAt": "2026-12-18T00:00:00Z"}])
        db_json = json.dumps(CLEAN_DB)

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
