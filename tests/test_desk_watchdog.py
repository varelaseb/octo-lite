"""Tests for scripts/octo-desk-watchdog (herdr-transport.spec.html#transport-desk-watchdog)."""

from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/octo-desk-watchdog"
MST = timezone(timedelta(hours=-7))

# A real agy pane tail (2026-12-20), wrapped as the pane shows it, a digit split by the wrap.
AGY_COOLDOWN = """
\u26a0 agent executor error: generating and executing:
Error 429, Message:
{"error":{"code":"model_cooldown","message":"All
credentials for model gemini-4-carbon-high are
cooling down via provider
antigravity","model":"gemini-4-carbon-
high","provider":"antigravity","reset_seconds":51347
0,"reset_time":"142h37m49s"}}, Status: 429 Too Many
Requests, Details: []
"""
CODEX_LIMIT = """
\u25a0 You\u2019ve hit your usage limit. Upgrade to Pro
(https://chatgpt.com/explore/pro), visit https://
chatgpt.com/settings/usage to purchase more credits or
try again at 12:35 PM.
\u203a Ask Codex to do anything
"""
CLAUDE_TRANSIENT = "  \u23bf  API Error: 529 Overloaded\n  \u23bf  rate_limit_error: Exceeded retry limit\n> "


def load():
    loader = importlib.machinery.SourceFileLoader("octo_desk_watchdog", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class FakeBox:
    def __init__(self, agents=None, tails=None, up=None):
        self.agents_by_pane = agents or {}
        self.tails = tails or {}
        self.up = up
        self.said, self.closed, self.started, self.probes = [], [], [], 0
        self.next_pane = "w200:p2"

    def agents(self):
        return dict(self.agents_by_pane)

    def tail(self, pane):
        return self.tails.get(pane, "")

    def providers(self, now):
        self.probes += 1
        return self.up

    def pane(self, pane):
        return {"tab_id": pane.split(":")[0] + ":t2", "cwd": "/srv/desk"}

    def say(self, target, text):
        self.said.append((target, text))
        return True

    def close(self, tab):
        self.closed.append(tab)

    def start(self, cwd, name, runtime, model):
        self.started.append((cwd, name, runtime, model))
        return self.next_pane


class DeskWatchdogTest(unittest.TestCase):
    def setUp(self):
        self.mod = load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        (self.state / "lanes").mkdir()
        (self.state / "running").mkdir()
        (self.state / "operator.toml").write_text('pane = "wD:p1M4"\n')
        self.now = datetime(2026, 12, 20, 12, 20, tzinfo=MST)

    def desk(self, lane="sentry-triage-desk", pane="w126:p2", runtime="agy", running=True, **extra):
        body = f'owner = "{pane}"\ngoal = "Triage every ticket"\nrepository = "o/r"\nruntime = "{runtime}"\nstanding = true\n'
        for k, v in extra.items():
            body += f"{k} = {json.dumps(v)}\n"
        (self.state / "lanes" / f"{lane}.toml").write_text(body)
        if running:
            (self.state / "running" / pane).write_text(json.dumps(
                {"pane": pane, "name": lane, "kind": runtime, "cwd": "/srv/desk", "operating_model": "/m.md"}))

    def agent(self, pane="w126:p2", kind="agy", status="idle", seq=10, name="sentry-triage-desk"):
        return {pane: {"pane_id": pane, "agent": kind, "agent_status": status, "state_change_seq": seq,
                       "name": name, "cwd": "/srv/desk"}}

    def run_pass(self, box, at=None, *flags):
        out = io.StringIO()
        with redirect_stdout(out):
            self.mod.main(["--state", str(self.state), *flags], box=box, now=at or self.now)
        return out.getvalue()

    def record(self, lane="sentry-triage-desk"):
        return tomllib.loads((self.state / "lanes" / f"{lane}.toml").read_text())

    def events(self):
        log = self.state / "operator.handoffs.jsonl"
        return [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []

    def memory(self):
        return json.loads((self.state / "desk-watchdog-state.json").read_text())

    def test_healthy_desk_is_left_alone(self):
        self.desk(runtime="claude")
        box = FakeBox(self.agent(kind="claude", status="working"))
        out = self.run_pass(box)
        self.assertIn("sentry-triage-desk w126:p2 claude HEALTHY (working)", out)
        self.assertEqual((box.said, box.started, box.probes), ([], [], 0))

    def test_only_standing_lanes_are_watched(self):
        (self.state / "lanes/feature.toml").write_text('owner = "w9:p2"\ngoal = "x"\n')
        self.assertEqual(self.run_pass(FakeBox()), "")

    def test_parked_desk_is_not_dead(self):
        self.desk(running=False, runtime="claude")
        out = self.run_pass(FakeBox(), self.now + timedelta(hours=1))
        self.assertIn("PARKED", out)

    def test_crashed_desk_fails_over_after_the_stall_window(self):
        self.desk()
        box = FakeBox(up={"claude": True, "codex": True, "agy": False})
        self.assertIn("COOLING (process exited)", self.run_pass(box))
        self.assertEqual(box.started, [])
        out = self.run_pass(box, self.now + timedelta(minutes=6))
        self.assertIn("DEAD (process exited) -> failover to claude", out)
        self.assertEqual(box.closed, ["w126:t2"])
        self.assertEqual(box.started, [("/srv/desk", "sentry-triage-desk", "claude", "/m.md")])
        rec = self.record()
        self.assertEqual((rec["owner"], rec["runtime"], rec["standing"], rec["goal"]),
                         ("w200:p2", "claude", True, "Triage every ticket"))
        (event,) = self.events()
        self.assertEqual((event["kind"], event["from"], event["to"]),
                         ("failover", {"runtime": "agy", "pane": "w126:p2"}, {"runtime": "claude", "pane": "w200:p2"}))
        brief, goal = box.said
        self.assertEqual(brief[0], "w200:p2")
        self.assertIn("standing desk sentry-triage-desk", brief[1])
        self.assertEqual(goal, ("w200:p2", "/goal Triage every ticket"))

    def test_model_cooldown_fails_over_to_healthiest_runtime(self):
        self.desk(fallback_runtimes=["claude", "codex", "agy"])
        (self.state / "lanes/sentry-triage-desk.brief.md").write_text("brief")
        box = FakeBox(self.agent(), {"w126:p2": AGY_COOLDOWN}, up={"claude": False, "codex": True, "agy": False})
        self.run_pass(box)
        out = self.run_pass(box, self.now + timedelta(minutes=5))
        self.assertIn("STALLED (model_cooldown) -> failover to codex", out)
        self.assertIn("providers: claude down, codex up, agy down", out)
        self.assertEqual(self.record()["runtime"], "codex")
        self.assertEqual(len(box.said), 1, "no /goal to a Codex agent")
        self.assertIn("sentry-triage-desk.brief.md first", box.said[0][1])

    def test_working_agent_resets_the_stall_clock(self):
        self.desk()
        box = FakeBox(self.agent(), {"w126:p2": AGY_COOLDOWN}, up={"claude": True})
        self.run_pass(box)
        box.agents_by_pane = self.agent(seq=11)
        self.assertIn("COOLING", self.run_pass(box, self.now + timedelta(minutes=6)))
        self.assertEqual(box.started, [])

    def test_short_window_waits_then_continues_then_fails_over(self):
        self.desk(runtime="codex")
        box = FakeBox(self.agent(kind="codex", status="done"), {"w126:p2": CODEX_LIMIT}, up={"claude": True})
        self.run_pass(box, self.now - timedelta(minutes=5))
        self.assertIn("-> wait (reset at 2026-12-20T19:35:00Z)", self.run_pass(box))
        out = self.run_pass(box, self.now + timedelta(minutes=16))
        self.assertIn("-> continue (retry 1 of 2)", out)
        self.assertEqual(box.said, [("w126:p2", "continue")])
        box.agents_by_pane = self.agent(kind="codex", status="done", seq=11)  # it tried, and stopped again
        self.run_pass(box, self.now + timedelta(minutes=20))
        self.assertIn("retry 2 of 2", self.run_pass(box, self.now + timedelta(minutes=26)))
        box.agents_by_pane = self.agent(kind="codex", status="done", seq=12)
        self.run_pass(box, self.now + timedelta(minutes=30))
        self.assertIn("-> failover to claude", self.run_pass(box, self.now + timedelta(minutes=36)))

    def test_transient_error_without_reset_continues_first(self):
        self.desk(runtime="claude")
        box = FakeBox(self.agent(kind="claude"), {"w126:p2": CLAUDE_TRANSIENT})
        self.run_pass(box)
        self.assertIn("continue (retry 1 of 2)", self.run_pass(box, self.now + timedelta(minutes=5)))

    def test_anti_flap_holds_a_second_failover_within_30_minutes(self):
        self.desk()
        box = FakeBox(up={"claude": True, "codex": True})
        self.run_pass(box)
        self.run_pass(box, self.now + timedelta(minutes=6))
        self.assertEqual(len(box.started), 1)
        box.agents_by_pane = {}
        (self.state / "running/w200:p2").write_text(json.dumps({"pane": "w200:p2", "name": "sentry-triage-desk"}))
        self.run_pass(box, self.now + timedelta(minutes=12))
        out = self.run_pass(box, self.now + timedelta(minutes=18))
        self.assertIn("-> hold: failed over at 2026-12-20T19:26:00Z", out)
        self.assertEqual(len(box.started), 1)
        self.assertIn("-> failover to codex", self.run_pass(box, self.now + timedelta(minutes=37)))

    def test_all_providers_down_tells_the_operator_once(self):
        self.desk()
        box = FakeBox(self.agent(), {"w126:p2": AGY_COOLDOWN}, up={"claude": False, "codex": False, "agy": False})
        self.run_pass(box)
        for minutes in (5, 10, 15):
            self.assertIn("every fallback runtime down", self.run_pass(box, self.now + timedelta(minutes=minutes)))
        self.assertEqual(len(box.said), 1)
        self.assertEqual(box.said[0][0], "wD:p1M4")
        self.assertEqual(box.started, [])
        box.up = {"claude": True}
        self.assertIn("failover to claude", self.run_pass(box, self.now + timedelta(minutes=20)))
        self.assertNotIn("all_down", self.memory())

    def test_dry_run_changes_nothing(self):
        self.desk()
        before = (self.state / "lanes/sentry-triage-desk.toml").read_text()
        box = FakeBox(up={"claude": True})
        out = self.run_pass(box, None, "--dry-run", "--stall-minutes", "0")
        self.assertIn("-> failover to claude (process exited) [dry run]", out)
        self.assertEqual((box.said, box.closed, box.started), ([], [], []))
        self.assertEqual((self.state / "lanes/sentry-triage-desk.toml").read_text(), before)
        self.assertFalse((self.state / "desk-watchdog-state.json").exists())

    def test_record_named_apart_from_its_agent_keeps_one_record(self):
        self.desk(lane="tur9335-ticket-triage", pane="w127:p2", runtime="agy")
        (self.state / "running/w127:p2").write_text(json.dumps({"pane": "w127:p2", "name": "notes-triage-desk",
                                                                "cwd": "/srv/desk"}))
        box = FakeBox(up={"claude": True})
        orig = box.start

        def start(cwd, name, runtime, model):  # octo-lite-start writes lanes/<name>.toml
            (self.state / "lanes" / f"{name}.toml").write_text('owner = "w200:p2"\n')
            return orig(cwd, name, runtime, model)
        box.start = start
        self.run_pass(box, None, "--stall-minutes", "0")
        self.assertEqual(box.started[0][1], "notes-triage-desk")
        self.assertEqual(sorted(p.name for p in (self.state / "lanes").glob("*.toml")), ["tur9335-ticket-triage.toml"])
        self.assertEqual(self.record("tur9335-ticket-triage")["owner"], "w200:p2")


class ProviderHealthTest(unittest.TestCase):
    def test_account_up_only_when_on_and_resting_under_no_cooldown(self):
        mod = load()
        now = datetime(2026, 12, 20, 19, 0, tzinfo=timezone.utc)
        ok = {"provider": "codex", "status": "active"}
        self.assertTrue(mod.usable(ok, "codex", now))
        self.assertFalse(mod.usable(ok, "claude", now))
        self.assertFalse(mod.usable(dict(ok, status="error", unavailable=True), "codex", now))
        cool = dict(ok, cooldowns=[{"scope": "credential", "retry_at": "2026-12-20T19:35:30.000505156Z"}])
        self.assertFalse(mod.usable(cool, "codex", now))
        self.assertTrue(mod.usable(cool, "codex", now + timedelta(hours=1)))


class WiringTest(unittest.TestCase):
    """The real script and its real Box, against fake Herdr and octo-lite helpers on PATH."""

    def test_crashed_desk_restarts_through_the_installed_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, bin_, home = root / "state", root / "bin", root / "home"
            for d in (state / "lanes", state / "running", bin_, home):
                d.mkdir(parents=True)
            calls = root / "calls"
            (state / "operator.toml").write_text('pane = "wD:p1M4"\n')
            (state / "lanes/desk.toml").write_text('owner = "w5:p2"\ngoal = "g"\nruntime = "agy"\nstanding = true\n')
            (state / "running/w5:p2").write_text(json.dumps({"pane": "w5:p2", "name": "desk", "cwd": tmp}))
            fakes = {
                "herdr": 'case "$1 $2" in "agent list") echo \'{"result":{"agents":[]}}\';;'
                         ' "pane get") echo \'{"result":{"pane":{"tab_id":"w5:t2","cwd":"/x"}}}\';; esac',
                "herdr-close": "",
                "herdr-say": "",
                "octo-lite-start": 'echo "workspace=w9 name=desk role=orchestrator tab=w9:t1 pane=w9:p1 cwd=/x"',
            }
            for name, body in fakes.items():
                path = bin_ / name
                path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{calls}"\n{body}\n')
                path.chmod(0o755)
            env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", HOME=str(home))
            done = subprocess.run([str(SCRIPT), "--once", "--state", str(state), "--stall-minutes", "0"],
                                  env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("desk w5:p2 agy DEAD (process exited) -> failover to claude", done.stdout)
            said = calls.read_text().splitlines()
            self.assertIn("herdr-close w5:t2", said)
            self.assertIn(f"octo-lite-start --cwd {tmp} --name desk --runtime claude", said)
            self.assertTrue(any(l.startswith("herdr-say w9:p1 Desk watchdog failover") for l in said))
            self.assertIn("herdr-say w9:p1 /goal g", said)
            rec = tomllib.loads((state / "lanes/desk.toml").read_text())
            self.assertEqual((rec["owner"], rec["runtime"]), ("w9:p1", "claude"))


class InstallTimerTest(unittest.TestCase):
    """install-octo-lite links the units and enables the timer, only on the user manager whose home is the prefix
    (install.spec.html#install-desk-watchdog)."""

    def run_installer(self, manager_home: str | None, *extra: str, enabled: bool = False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        prefix, bin_ = root / "prefix", root / "bin"
        bin_.mkdir()
        self.calls = root / "systemctl.calls"
        home = manager_home if manager_home is not None else str(prefix)
        (bin_ / "systemctl").write_text(
            f'#!/bin/sh\necho "$*" >> "{self.calls}"\n'
            f'case "$*" in "--user show-environment") echo HOME={home};;'
            f' "--user is-enabled --quiet octo-desk-watchdog.timer") exit {0 if enabled else 1};; esac\n')
        (bin_ / "systemctl").chmod(0o755)
        repo = SCRIPT.parents[1]
        path = f"{bin_}:{repo / 'tests/offline-bin'}:{repo / 'tests/floor-bin'}:{os.environ['PATH']}"
        run = subprocess.run([str(repo / "scripts/install-octo-lite"), "--prefix", str(prefix), *extra],
                             capture_output=True, text=True, env={**os.environ, "PATH": path}, timeout=300)
        return prefix, run

    def said(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_install_links_units_and_enables_the_timer(self):
        prefix, run = self.run_installer(None)
        for unit in ("octo-desk-watchdog.service", "octo-desk-watchdog.timer"):
            self.assertTrue((prefix / ".config/systemd/user" / unit).resolve().samefile(SCRIPT.parents[1] / "systemd" / unit))
        self.assertIn("--user enable --now octo-desk-watchdog.timer", self.said())
        self.assertIn("standing-desk watchdog timer enabled", run.stdout)

    def test_another_prefix_leaves_the_box_systemd_alone(self):
        self.run_installer("/root")
        self.assertEqual(self.said(), ["--user show-environment"])

    def test_check_names_a_timer_not_enabled(self):
        _, run = self.run_installer(None, "--check")
        self.assertIn("standing-desk watchdog timer not enabled: octo-desk-watchdog.timer; fix: ", run.stderr)
        self.assertNotIn("--user enable --now octo-desk-watchdog.timer", self.said())


class ResetParseTest(unittest.TestCase):
    def test_reset_read_through_line_wraps_and_clock_times(self):
        mod = load()
        now = datetime(2026, 12, 20, 12, 20, tzinfo=MST)
        self.assertEqual(mod.reset_at(AGY_COOLDOWN, now) - now, timedelta(seconds=513470))
        self.assertEqual(mod.reset_at(CODEX_LIMIT, now), datetime(2026, 12, 20, 12, 35, tzinfo=MST))
        late = datetime(2026, 12, 20, 12, 50, tzinfo=MST)
        self.assertLess(mod.reset_at(CODEX_LIMIT, late), late, "a passed time reads as passed, never tomorrow")
        self.assertIsNone(mod.reset_at(CLAUDE_TRANSIENT, now))


if __name__ == "__main__":
    unittest.main()
