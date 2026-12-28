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
import shutil
import subprocess
import tempfile
import tomllib
import unittest
import uuid

from tests import progress
from tests.test_herdr import CLOSE, FAKE_HERDR, STATE, fake_herdr_env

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
    def __init__(self, agents=None, tails=None, up=None, panes=("w9:p2", "w126:p2", "w127:p2")):
        self.pane_ids = panes and set(panes)
        self.agents_by_pane = agents or {}
        self.tails = tails or {}
        self.up = up
        self.said, self.replaced, self.started, self.probes = [], [], [], 0
        self.next_pane = "w200:p2"
        self.say_exit = 0  # herdr-say's: 75 held, 124 timed out

    def agents(self):
        return dict(self.agents_by_pane)

    def tail(self, pane):
        return self.tails.get(pane, "")

    def providers(self, now):
        self.probes += 1
        return self.up

    def panes(self):
        return self.pane_ids

    def say(self, target, text, **_):
        self.said.append((target, text))
        return self.say_exit

    def replace(self, pane, name, runtime):
        self.replaced.append((pane, name, runtime))
        return pane

    def start(self, cwd, name, runtime, model):
        self.started.append((cwd, name, runtime, model))
        return self.next_pane


class WatchdogCase(unittest.TestCase):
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

    def log(self, lane, *lines):
        (self.state / "lanes" / f"{lane}.handoffs.jsonl").write_text(
            "".join((l if isinstance(l, str) else json.dumps(l)) + "\n" for l in lines))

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

    def assert_told_once(self, box, says, *minutes):
        # transport-desk-watchdog: a held message goes again next pass, one that timed out may still land.
        before = self.state_files()
        for say_exit, sends in ((75, 2), (124, 1)):
            with self.subTest(say_exit=say_exit):
                self.restore(before)
                box.said, box.say_exit = [], say_exit
                self.run_pass(box, self.now + timedelta(minutes=minutes[0]))
                box.say_exit = 0
                for at in minutes[1:]:
                    self.run_pass(box, self.now + timedelta(minutes=at))
                self.assertEqual([to for to, _ in box.said], ["wD:p1M4"] * sends)
                for _, text in box.said:
                    self.assertIn(says, text)

    def state_files(self):
        return {p.relative_to(self.state): p.read_text() for p in self.state.rglob("*") if p.is_file()}

    def restore(self, files):
        shutil.rmtree(self.state)
        for name, text in files.items():
            (self.state / name).parent.mkdir(parents=True, exist_ok=True)
            (self.state / name).write_text(text)

    def memory(self):
        return json.loads((self.state / "desk-watchdog-state.json").read_text())


class DeskWatchdogTest(WatchdogCase):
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
        # transport-desk-watchdog: Claude, no running record, and its log's
        # latest parked line names its pane, past a line that is no JSON.
        self.desk(running=False, runtime="claude")
        self.log("sentry-triage-desk", {"at": "2026-12-19T00:00:00Z", "kind": "parked", "pane": "w1:p1"}, "{cut off",
                 {"at": "2026-12-20T00:00:00Z", "kind": "parked", "pane": "w126:p2"})
        box = FakeBox(up={"claude": True, "codex": True})
        self.run_pass(box)
        out = self.run_pass(box, self.now + timedelta(hours=1))
        self.assertIn("PARKED", out)
        self.assertEqual(out.count("sentry-triage-desk.handoffs.jsonl: line 2 is not a JSON object; skipped"), 1)
        self.assertEqual((box.replaced, box.started, box.said), ([], [], []))

    def test_a_parked_desk_named_apart_from_its_record_is_not_dead(self):
        # handoff-parked-now: its latest parked line names its pane.
        self.desk(runtime="claude", running=False)
        self.log("sentry-triage-desk", {"at": "2026-12-20T00:00:00Z", "kind": "parked", "pane": "w126:p2", "name": "sentry"})
        self.assertIn("claude PARKED", self.run_pass(FakeBox(up={"codex": True}), None, "--stall-minutes", "0"))

    def test_a_park_appended_after_a_cut_off_line_is_read_whole(self):
        # octo-lite.spec.html#handoff-lines-json: the parked line lands on the
        # cut-off one, which is named once.
        self.desk(running=False, runtime="claude")
        line = {"at": "2026-12-20T00:00:00Z", "kind": "parked", "pane": "w126:p2"}
        self.log("sentry-triage-desk", '{"at": "2026-12-19T00' + json.dumps(line))
        out = self.run_pass(FakeBox(up={"claude": True, "codex": True}))
        self.assertIn("PARKED", out)
        self.assertEqual(out.count("sentry-triage-desk.handoffs.jsonl: line 1 is not a JSON object; skipped"), 1)

    def test_a_stopped_desk_is_down_on_any_runtime_with_or_without_a_running_record(self):
        # acceptance-desk-stopped, acceptance-desk-stopped-agy: Herdr lists no
        # agent for a stopped one. Only a parked Claude desk has no running
        # record and its pane in its log's latest parked line; each of these
        # lacks one of the two, or is no Claude.
        line = {"at": "2026-12-20T00:00:00Z", "kind": "parked", "pane": "w126:p2"}
        for runtime, running, parked, to in (("claude", True, [line], "codex"), ("claude", False, [], "codex"),
                                             ("claude", False, [dict(line, pane="w1:p1")], "codex"),
                                             ("agy", True, [], "claude"), ("agy", False, [], "claude"),
                                             ("agy", False, [line], "claude")):
            with self.subTest(runtime=runtime, running=running, parked=parked):
                self.setUp()
                self.desk(runtime=runtime, running=running)
                self.log("sentry-triage-desk", *parked)
                box = FakeBox(up={"claude": True, "codex": True})
                self.assertIn("COOLING", self.run_pass(box))
                self.assertIn(f"DEAD (no agent in its pane) -> failover to {to}",
                              self.run_pass(box, self.now + timedelta(minutes=5)))
                self.assertEqual((box.replaced, box.started), ([("w126:p2", "sentry-triage-desk", to)], []))
                self.assertEqual((self.record()["owner"], self.record()["runtime"]), ("w126:p2", to))

    def test_a_desk_waits_while_herdr_does_not_list_its_panes(self):
        # A start in a new space beside a pane Herdr still has would leave two.
        self.desk()
        box = FakeBox(up={"claude": True}, panes=None)
        self.assertIn("next pass tries again", self.run_pass(box, None, "--stall-minutes", "0"))
        self.assertEqual((box.replaced, box.started), ([], []))

    def test_crashed_desk_whose_pane_is_gone_fails_over_in_a_new_space_after_the_stall_window(self):
        self.desk()
        box = FakeBox(up={"claude": True, "codex": True, "agy": False}, panes={"w1:p1"})
        self.assertIn("COOLING (no agent in its pane)", self.run_pass(box))
        self.assertEqual(box.started, [])
        out = self.run_pass(box, self.now + timedelta(minutes=6))
        self.assertIn("DEAD (no agent in its pane) -> failover to claude", out)
        self.assertEqual(box.replaced, [])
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
        self.assertEqual(len(box.replaced), 1)
        self.run_pass(box, self.now + timedelta(minutes=12))
        out = self.run_pass(box, self.now + timedelta(minutes=18))
        self.assertIn("-> hold: failed over at 2026-12-20T19:26:00Z", out)
        self.assertEqual(len(box.replaced), 1)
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

    def test_all_providers_down_held_from_the_operator_is_told_next_pass(self):
        self.desk()
        box = FakeBox(self.agent(), {"w126:p2": AGY_COOLDOWN}, up={"claude": False, "codex": False, "agy": False})
        self.run_pass(box)
        self.assert_told_once(box, "no fallback runtime", 5, 10, 15)

    def test_a_desk_it_cannot_restart_held_from_the_operator_is_told_next_pass(self):
        self.desk(running=False)
        box = FakeBox(up={"claude": True}, panes={"w1:p1"})
        self.run_pass(box)
        self.assert_told_once(box, "restart it by hand", 6, 11, 16)

    def test_dry_run_changes_nothing(self):
        self.desk()
        before = (self.state / "lanes/sentry-triage-desk.toml").read_text()
        box = FakeBox(up={"claude": True})
        out = self.run_pass(box, None, "--dry-run", "--stall-minutes", "0")
        self.assertIn("-> failover to claude (no agent in its pane) [dry run]", out)
        self.assertEqual((box.said, box.replaced, box.started), ([], [], []))
        self.assertEqual((self.state / "lanes/sentry-triage-desk.toml").read_text(), before)
        self.assertFalse((self.state / "desk-watchdog-state.json").exists())

    def test_record_named_apart_from_its_agent_keeps_one_record(self):
        self.desk(lane="tur9335-ticket-triage", pane="w127:p2", runtime="agy")
        (self.state / "running/w127:p2").write_text(json.dumps({"pane": "w127:p2", "name": "notes-triage-desk",
                                                                "cwd": "/srv/desk"}))
        box = FakeBox(up={"claude": True}, panes={"w1:p1"})
        orig = box.start

        def start(cwd, name, runtime, model):  # octo-lite-start writes lanes/<name>.toml
            (self.state / "lanes" / f"{name}.toml").write_text('owner = "w200:p2"\n')
            return orig(cwd, name, runtime, model)
        box.start = start
        self.run_pass(box, None, "--stall-minutes", "0")
        self.assertEqual(box.started[0][1], "notes-triage-desk")
        self.assertEqual(sorted(p.name for p in (self.state / "lanes").glob("*.toml")), ["tur9335-ticket-triage.toml"])
        self.assertEqual(self.record("tur9335-ticket-triage")["owner"], "w200:p2")


class GoneOwnerTest(WatchdogCase):
    """octo-lite.spec.html#octo-lane-record-gone."""

    def lane(self, name, pane, *lines, **extra):
        # An open lane's record, log, and notes; each file by its name.
        lanes = self.state / "lanes"
        keys = {"owner": pane, "repository": "o/r", "issue": name.split("-")[0].upper(), "goal": "g", **extra}
        (lanes / f"{name}.toml").write_text("".join(f"{k} = {json.dumps(v)}\n" for k, v in keys.items()))
        self.log(name, {"at": "2026-12-19T00:00:00Z", "kind": "spawn", "pane": "w8:p3"}, *lines)
        (lanes / f"{name}-notes").mkdir()
        (lanes / f"{name}-notes/n.md").write_text(name)
        return self.files(lanes, name)

    def files(self, folder, name):
        return {str(p.relative_to(folder)): p.read_text() for p in sorted(folder.rglob("*"))
                if p.is_file() and p.relative_to(folder).parts[0].startswith(name)}

    def hours(self, box, *hours):
        return [self.run_pass(box, self.now + timedelta(hours=h)) for h in hours]

    def assert_open(self, name, files):
        self.assertEqual(self.files(self.state / "lanes", name), files)
        self.assertFalse((self.state / "lanes/archive").exists())

    def test_two_gone_lanes_are_archived_unchanged_and_told_once(self):
        # acceptance-gone-archived, acceptance-gone-told.
        one = self.lane("ann1-a", "w1:p2", "not json", pr=7)
        two = self.lane("ann2-b", "w2:p2")
        box = FakeBox()
        self.hours(box, 0, 24)
        self.assertEqual(box.said, [])
        self.hours(box, 24.1, 24.2)
        archive = self.state / "lanes/archive"
        self.assertEqual((self.files(archive, "ann1-a"), self.files(archive, "ann2-b")), (one, two))
        self.assertEqual([p.name for p in (self.state / "lanes").iterdir()], ["archive"])
        ((to, text),) = box.said
        self.assertEqual(to, "wD:p1M4")
        self.assertIn("ann1-a (ANN1, PR o/r#7); ann2-b (ANN2, no PR)", text)
        self.assertEqual([{k: v for k, v in e.items() if k != "at"} for e in self.events()], [
            {"kind": "archived", "lane": lane, "issue": issue, "pane": pane, "since": "2026-12-20T19:20:00Z"}
            for lane, issue, pane in (("ann1-a", "ANN1", "w1:p2"), ("ann2-b", "ANN2", "w2:p2"))])
        self.assertEqual(self.memory()["gone"], {})

    def test_archived_lanes_held_from_the_operator_are_told_next_pass(self):
        self.lane("ann1-a", "w1:p2")
        box = FakeBox()
        self.run_pass(box)
        self.assert_told_once(box, "archived ann1-a (ANN1, no PR)", 1450, 1455, 1460)

    def test_archived_lanes_held_from_the_operator_join_the_next_ones_whatever_herdr_lists(self):
        self.lane("ann1-a", "w1:p2")
        box = FakeBox()
        self.run_pass(box)
        self.lane("ann2-b", "w2:p2")
        box.say_exit = 75
        self.hours(box, 1, 24.5)
        box.pane_ids = None
        self.hours(box, 24.6)
        self.assertEqual(len(box.said), 2)
        before = self.memory()
        self.run_pass(box, self.now + timedelta(hours=26), "--dry-run")
        self.assertEqual((len(box.said), self.memory()), (2, before))
        box.pane_ids, box.say_exit = {"w9:p2"}, 0
        self.hours(box, 26, 26.1)
        self.assertEqual(len(box.said), 3)
        self.assertIn("archived ann1-a (ANN1, no PR); ann2-b (ANN2, no PR):", box.said[-1][1])

    def test_an_owner_gone_under_a_day_stays(self):
        # acceptance-gone-recent.
        files = self.lane("ann1-a", "w1:p2")
        box = FakeBox()
        self.hours(box, 0, 1)
        self.assert_open("ann1-a", files)
        self.assertEqual(box.said, [])

    def test_a_pane_back_or_another_owner_starts_the_day_again(self):
        for change in ("back", "owner"):
            with self.subTest(change):
                self.setUp()
                files = self.lane("ann1-a", "w1:p2")
                box = FakeBox()
                self.hours(box, 0)
                if change == "back":
                    box.pane_ids.add("w1:p2")
                    self.hours(box, 20)
                    box.pane_ids.remove("w1:p2")
                else:
                    record = self.state / "lanes/ann1-a.toml"
                    record.write_text(record.read_text().replace("w1:p2", "w1:p5"))
                    files = self.files(self.state / "lanes", "ann1-a")
                self.hours(box, 21, 44)
                self.assert_open("ann1-a", files)

    def test_a_parked_owner_stays_its_pane_open_or_its_tab_closed(self):
        # acceptance-gone-parked, acceptance-gone-parked-closed: the shape of
        # a lane parked eleven days at a human gate, whose parked line follows
        # gate lines of a later time.
        lines = [{"at": "2026-12-16T00:11:12Z", "kind": "gate"}, {"at": "2026-12-16T00:44:36Z", "kind": "gate"},
                 {"at": "2026-12-16T00:21:56Z", "kind": "parked", "pane": "wM2:p2", "name": "ann3-proto",
                  "role": "orchestrator", "cwd": "/srv/w", "session": "s-1"}]
        for panes in ({"wM2:p2", "w9:p2"}, {"w9:p2"}):
            with self.subTest(panes=panes):
                self.setUp()
                files = self.lane("ann3-proto", "wM2:p2", *lines, waiting_on="")
                box = FakeBox(panes=panes)
                self.hours(box, 0, 48, 11 * 24)
                self.assert_open("ann3-proto", files)
                self.assertEqual((box.said, self.events()), ([], []))

    def test_an_owner_parked_in_an_earlier_pane_is_gone(self):
        self.lane("ann1-a", "w1:p2", {"at": "2026-12-19T00:00:00Z", "kind": "parked", "pane": "w0:p2"})
        self.hours(FakeBox(), 0, 25)
        self.assertTrue((self.state / "lanes/archive/ann1-a.toml").exists())

    PARK = {"at": "2026-12-19T09:00:00Z", "kind": "parked", "pane": "w1:p2", "name": "ann1-a"}
    RESUMED = {"at": "2026-12-19T08:00:00Z", "kind": "resumed", "pane": "w1:p2", "name": "ann1-a"}

    def test_an_owner_that_ran_again_since_its_park_is_archived_and_told(self):
        # acceptance-gone-resumed, handoff-parked-now: by its resumed line, or
        # in a log older than those by a line it wrote; the log's order
        # decides, each of these stamped before the park.
        for later in (self.RESUMED, {**self.RESUMED, "pane": "w3:p1"},
                      {"at": "2026-12-19T08:00:00Z", "kind": "spawn", "pane": "w8:p4", "name": "implementer-ann-1"},
                      {"at": "2026-12-19T08:00:00Z", "kind": "gate", "gate": "merge", "event": "asked"}):
            with self.subTest(later=later):
                self.setUp()
                self.lane("ann1-a", "w1:p2", self.PARK, later)
                box = FakeBox()
                self.hours(box, 0, 25)
                self.assertTrue((self.state / "lanes/archive/ann1-a.toml").exists())
                self.assertEqual([to for to, _ in box.said], ["wD:p1M4"])
                self.assertIn("archived ann1-a (ANN1, no PR)", box.said[0][1])

    def test_an_owner_that_has_not_run_since_its_latest_park_stays(self):
        # handoff-parked-now: parked again after a resume, or its park followed
        # only by lines others write.
        worker = {"pane": "w8:p3", "name": "implementer-ann-1"}
        for lines in ((self.PARK, self.RESUMED, self.PARK),
                      (self.PARK, {"at": "2026-12-19T10:00:00Z", "kind": "gate", "gate": "merge", "event": "answered"}),
                      (self.PARK, {**self.PARK, **worker}), (self.PARK, {**self.RESUMED, **worker})):
            with self.subTest(lines=lines):
                self.setUp()
                files = self.lane("ann1-a", "w1:p2", *lines)
                box = FakeBox()
                self.hours(box, 0, 25)
                self.assert_open("ann1-a", files)
                self.assertEqual(box.said, [])

    def test_nothing_is_archived_while_herdr_lists_no_panes_or_for_a_standing_desk(self):
        files = self.lane("ann1-a", "w1:p2")
        box = FakeBox()
        self.hours(box, 0)
        box.pane_ids = None
        self.hours(box, 25)
        self.assert_open("ann1-a", files)
        self.setUp()
        files = self.lane("desk", "w1:p2", standing=True)
        self.hours(FakeBox(up={}), 0, 25)
        self.assert_open("desk", files)

    def test_a_dry_run_archives_nothing(self):
        files = self.lane("ann1-a", "w1:p2")
        box = FakeBox()
        self.hours(box, 0)
        before = self.memory()
        self.assertIn("-> archive [dry run]", self.run_pass(box, self.now + timedelta(hours=25), "--dry-run"))
        self.assert_open("ann1-a", files)
        self.assertEqual((self.memory(), box.said, self.events()), (before, [], []))

    def test_a_move_cut_short_is_finished_and_no_archived_name_is_overwritten(self):
        files = self.lane("ann1-a", "w1:p2")
        archive = self.state / "lanes/archive"
        archive.mkdir()
        (self.state / "lanes/ann1-a-notes").rename(archive / "ann1-a-notes")  # cut short after the notes
        theirs = self.lane("ann2-b", "w2:p2")
        (archive / "ann2-b.toml").write_text("another")
        box = FakeBox()
        self.assertIn("ann2-b: not archived", self.hours(box, 0, 25)[1])
        self.assertEqual(self.files(archive, "ann1-a"), files)
        self.assertEqual(self.files(archive, "ann2-b"), {"ann2-b.toml": "another"})
        self.assertEqual({k: v for k, v in self.files(self.state / "lanes", "ann2-b").items()}, theirs)
        self.assertNotIn("ann2-b", box.said[0][1])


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
                         ' "pane list") echo \'{"result":{"panes":[]}}\';; esac',
                "herdr-close": "",
                "herdr-say": "",
                "octo-lite-start": 'echo "workspace=w9 name=desk role=orchestrator tab=w9:t1 pane=w9:p1 cwd=/x"',
            }
            for name, body in fakes.items():
                path = bin_ / name
                path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{calls}"\n{body}\n')
                path.chmod(0o755)
            env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", HOME=str(home))
            done = progress.run([str(SCRIPT), "--once", "--state", str(state), "--stall-minutes", "0"], env=env)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("desk w5:p2 agy DEAD (no agent in its pane) -> failover to claude", done.stdout)
            said = calls.read_text().splitlines()
            self.assertFalse(any(l.startswith("herdr-close") for l in said))
            self.assertIn(f"octo-lite-start --cwd {tmp} --name desk --runtime claude", said)
            self.assertTrue(any(l.startswith("herdr-say w9:p1 Desk watchdog failover") for l in said))
            self.assertIn("herdr-say w9:p1 /goal g", said)
            rec = tomllib.loads((state / "lanes/desk.toml").read_text())
            self.assertEqual((rec["owner"], rec["runtime"]), ("w9:p1", "claude"))

    def test_a_message_herdr_say_holds_is_given_up_before_the_kill_and_sent_next_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, bin_, calls, code = root / "state", root / "bin", root / "calls", root / "code"
            (state / "lanes").mkdir(parents=True)
            bin_.mkdir()
            (state / "operator.toml").write_text('pane = "wD:p1M4"\n')
            (state / "lanes/desk.toml").write_text('owner = "w5:p2"\ngoal = "g"\nruntime = "agy"\nstanding = true\n')
            for name, body in {
                "herdr": 'case "$1 $2" in "agent list") echo \'{"result":{"agents":[]}}\';;'
                         ' "pane list") echo \'{"result":{"panes":[]}}\';; esac',
                "herdr-say": f'echo "$HERDR_SAY_HOLD_READS $*" >> "{calls}"\nexit "$(cat "{code}")"',
            }.items():
                (bin_ / name).write_text(f"#!/bin/sh\n{body}\n")
                (bin_ / name).chmod(0o755)
            env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", HOME=tmp)
            for exits, sends in (("75", 1), ("0", 2), ("0", 2)):
                code.write_text(exits)
                done = progress.run([str(SCRIPT), "--state", str(state), "--stall-minutes", "0"], env=env)
                self.assertEqual(done.returncode, 0, done.stderr)
                said = calls.read_text().splitlines()
                self.assertEqual(len(said), sends)
            for line in said:
                reads, to, _ = line.split(" ", 2)
                self.assertEqual(to, "wD:p1M4")
                self.assertLess(int(reads) * 2, 60, "herdr-say reads every two seconds; the kill is at 90")

    def test_a_desk_in_its_own_worktree_goes_on_there_in_its_pane_through_the_real_close(self):
        # acceptance-desk-worktree, transport-replace: closing the desk's tab
        # would remove this worktree, off main and with nothing uncommitted.
        # A first failover, whose Claude starts but never gets ready, leaves
        # none in the pane, so the next pass still reads the desk down.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            bin_, home, repo, tree = root / "bin", root / "home", root / "repo", root / "desk"
            for d in (bin_, home, repo):
                d.mkdir()

            def git(*args):
                subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                               capture_output=True)
            git("init", "-q", "-b", "main")
            (repo / ".gitignore").write_text("node_modules/\n")
            git("add", "-A")
            git("commit", "-qm", "seed")
            git("worktree", "add", "-q", "-b", "desk", str(tree))
            (tree / "node_modules").mkdir()
            (tree / "node_modules/a.js").write_text("a")
            pane = {"pane_id": "w5:p2", "tab_id": "w5:t2", "workspace_id": "w5", "cwd": str(tree)}
            env = {**{k: v for k, v in os.environ.items() if not k.startswith(("HERDR_", "OCTO_LITE_", "XDG_"))},
                   **fake_herdr_env(self, root), "PATH": f"{bin_}:{os.environ['PATH']}", "HOME": str(home),
                   "HERDR_SESSION": f"test-{uuid.uuid4().hex}", "FAKE_PANE_LIST": json.dumps({"result": {"panes": [pane]}}),
                   "HERDR_SPAWN_READY_RETRIES": "1"}
            # Herdr lists the desk idle while a Claude started in its pane runs.
            listing = """#!/usr/bin/env bash
if [[ "$1 $2" == "agent list" ]]; then
  ps -o stat= -p "$(paste -sd, "$FAKE_CLAUDES" 2>/dev/null)" 2>/dev/null | grep -q '^[^Z]' &&
    a='{"pane_id":"w5:p2","agent":"claude","agent_status":"idle","name":"desk"}'
  echo "{\\"result\\":{\\"agents\\":[${a:-}]}}"; exit
fi
"""
            for name, body in (("herdr", listing + FAKE_HERDR), ("herdr-say", '#!/bin/sh\necho "say $*" >>"$FAKE_LOG"\n')):
                (bin_ / name).write_text(body)
                (bin_ / name).chmod(0o755)
            for real in (CLOSE, STATE):
                (bin_ / real.name).symlink_to(real)
            (root / "gone").write_text("w5:p2\ndesk\n")
            state = Path(subprocess.check_output([str(STATE)], env=env, text=True).strip())
            (state / "lanes").mkdir(parents=True)
            record = state / "lanes/desk.toml"
            record.write_text('owner = "w5:p2"\ngoal = "g"\nruntime = "agy"\nstanding = true\n')

            def run_pass(**more):
                return progress.run([str(SCRIPT), "--stall-minutes", "0"], env={**env, **more})
            first = run_pass(FAKE_CLAUDE_BOOT="99")
            self.assertIn("desk: start on claude failed; next pass tries again", first.stdout, first.stderr)
            self.assertEqual(tomllib.loads(record.read_text())["runtime"], "agy")
            (root / "gone").write_text("w5:p2\ndesk\n")
            done = run_pass()
            calls = (root / "calls.log").read_text()
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("-> failover to claude", done.stdout)
            self.assertNotIn("failed", done.stdout, calls)
            self.assertEqual((tree / "node_modules/a.js").read_text(), "a")
            self.assertRegex(calls, r"(?m)^agent start desk --kind claude --pane w5:p2 .*--agent orchestrator")
            self.assertNotRegex(calls, r"(tab|workspace) close")
            self.assertIn("say w5:p2 /goal g", calls)
            self.assertEqual(tomllib.loads(record.read_text()),
                             {"owner": "w5:p2", "goal": "g", "runtime": "claude", "standing": True})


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
        run = progress.run([str(repo / "scripts/install-octo-lite"), "--prefix", str(prefix), *extra],
                           env={**os.environ, "PATH": path})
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
