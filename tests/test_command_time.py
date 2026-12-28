"""octo-lite's command-time hook tells an agent how long each shell command
took, a box lock wait apart, and warns of a slow iteration loop; it only
informs. Spec: spec/domains/command-time.spec.html, every criterion; the
payloads follow Claude Code 2.1's PostToolUse and PostToolUseFailure inputs
(duration_ms) and Codex 0.166's PreToolUse and PostToolUse inputs (none)."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from tests.test_box_lock import FAULT

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "octo-lite-command-time"
INSTALLER = ROOT / "scripts" / "install-octo-lite"
# skillfile and npm stubbed unreachable: installer runs never fetch.
OFFLINE = f"{ROOT / 'tests' / 'offline-bin'}:{os.environ['PATH']}"
LOOP = "Slow iteration loop"
# On PYTHONPATH, a disk of the fullness FAKE_DISK holds, and memory of the
# share FAKE_MEMORY holds available (fixtures/box).
FAKE_BOX = ROOT / "tests" / "fixtures" / "box"
# Herdr, as herdr-say reaches it: each prompt's target and text, one JSON
# line; its agent list is FAKE_AGENTS/<session>.json, by the session it reaches.
# While the file FAKE_FAIL is there, a prompt finds its pane blocked, once: that
# prompt ends once no one holds a lock on the file FAKE_HOLD, or FAULT seconds on.
FAKE_HERDR = f"""#!/usr/bin/env bash
if [[ "$1 $2" == "agent prompt" ]] && rm "$FAKE_FAIL" 2>/dev/null; then
  [[ -z "$FAKE_HOLD" ]] || flock -w {FAULT} "$FAKE_HOLD" true
  echo '{{"error":{{"code":"agent_blocked"}}}}'; exit 1
fi
[[ "$1 $2" != "agent prompt" ]] || jq -nc --arg pane "$3" --arg text "$4" '[$pane, $text]' >>"$FAKE_SENT"
[[ "$1 $2" == "agent list" ]] && cat "$FAKE_AGENTS/${{HERDR_SESSION:-default}}.json" 2>/dev/null || echo '{{"result":{{}}}}'
"""
# du of a folder, its last argument: its size in KiB as its line of
# FAKE_DU_SIZES gives it, as du -s prints it; with FAKE_DU_HANG set, it never
# finishes, one process to its end. It logs its niceness and arguments.
FAKE_DU = """#!/usr/bin/env bash
echo "$(nice) $*" >>"$FAKE_DU_LOG"
[[ -z "$FAKE_DU_HANG" ]] || exec sleep 3600
while IFS=$'\\t' read -r kib path; do [[ "$path" != "${!#}" ]] || printf '%s\\t%s\\n' "$kib" "$path"; done <"$FAKE_DU_SIZES"
"""
# ps over a box's processes: the lines of FAKE_PS, each its memory in KiB,
# pid, and command, once no one holds a lock on the file FAKE_PS_HOLD, or
# FAULT seconds on.
FAKE_PS = f"""#!/usr/bin/env bash
[[ -z "$FAKE_PS_HOLD" ]] || flock -w {FAULT} "$FAKE_PS_HOLD" true
cat "$FAKE_PS"
"""
SECONDS = re.compile(r"(?:(\d+)m )?([0-9.]+)s")


def problems(run):
    """The problems a run names, but Stageshow's and the recorder's: offline,
    neither is fetched."""
    return [line for line in run.stderr.splitlines()
            if "; fix: " in line
            and not line.startswith(("Stageshow not installed", "prototype-video not installed"))]


def seconds(text: str) -> float:
    minutes, secs = SECONDS.fullmatch(text).groups()
    return int(minutes or 0) * 60 + float(secs)


class HookCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.state = self.tmp / "state"
        bindir = self.tmp / "bin"
        bindir.mkdir()
        for name, text in (("herdr", FAKE_HERDR), ("du", FAKE_DU), ("ps", FAKE_PS)):
            (bindir / name).write_text(text)
            (bindir / name).chmod(0o755)
        self.disk, self.sent, self.du = self.tmp / "disk", self.tmp / "sent.jsonl", self.tmp / "du.log"
        self.memory, self.ps = self.tmp / "memory", self.tmp / "ps"
        self.disk.write_text("50")
        self.memory.write_text("50")
        self.ps.write_text("")
        self.env = {**os.environ, "XDG_STATE_HOME": str(self.state), "HOME": str(self.tmp),
                    "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_DISK": str(self.disk),
                    "FAKE_MEMORY": str(self.memory), "FAKE_PS": str(self.ps),
                    "PYTHONPATH": os.pathsep.join(filter(None, (str(FAKE_BOX), os.environ.get("PYTHONPATH")))),
                    "FAKE_SENT": str(self.sent), "FAKE_FAIL": str(self.tmp / "fail"), "FAKE_DU_LOG": str(self.du),
                    "FAKE_DU_SIZES": str(self.tmp / "du-sizes"), "FAKE_AGENTS": str(self.tmp / "agents")}
        # A Herdr session of its own: the hook scans the box's processes by
        # session, so in the default one a concurrent run's wait would hold
        # this run's report.
        self.env["HERDR_SESSION"] = f"test-{uuid.uuid4().hex}"
        # A mark every process of the test inherits, the hook's detached ones too.
        self.env["TEST_RUN"] = uuid.uuid4().hex
        self.addCleanup(self.end)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True)
        (self.repo / "app.py").write_text("x = 1\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "seed"], check=True)
        self.calls = 0
        self.script = HOOK
        self.own = set()  # the live processes the test started itself

    def started(self) -> set:
        """Each live process started with this test's mark, the test's own
        and each one its hook runs started, such as a detached sender and its
        du, whatever their process group."""
        mark, found = f"TEST_RUN={self.env['TEST_RUN']}".encode(), set()
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                if mark in (proc / "environ").read_bytes().split(b"\0"):
                    found.add(int(proc.name))
            except OSError:
                pass  # another user's, ended, or a zombie
        return found

    def end(self) -> None:
        """Ends every process the test started before its temp dir, which
        holds the fakes they run, goes: else a sender reaching du then runs the
        real one. Until a scan finds none, as a process may fork meanwhile."""
        while pids := self.started():
            for pid in pids:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)

    def until(self, check) -> bool:
        """check(), once true, else FAULT seconds on."""
        end = time.monotonic() + FAULT
        while not check() and time.monotonic() < end:
            time.sleep(0.05)
        return check()

    def hook(self, payload: dict | str) -> subprocess.CompletedProcess:
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run([str(self.script)], input=text, capture_output=True, text=True, env=self.env)

    def start(self, source: str = "startup", **event: str) -> subprocess.CompletedProcess:
        return self.hook({"session_id": "s-op", "transcript_path": "/dev/null", "cwd": str(self.repo),
                          "hook_event_name": "SessionStart", "source": source, "model": "opus", **event})

    def session(self, session: str, name: str, source: str = "user", **record) -> None:
        """Claude's own record of a session: herdr-spawn's --name is a user name."""
        records = self.tmp / ".claude/sessions"
        records.mkdir(parents=True, exist_ok=True)
        (records / f"{100 + len(list(records.iterdir()))}.json").write_text(json.dumps(
            {"sessionId": session, "kind": "interactive", "name": name, "nameSource": source, **record}))

    def operator(self, session: str | None = None, pane: str = "w9:p1") -> Path:
        """The operator of Herdr session session, else the caller's: its file."""
        env = self.env if session is None else {**self.env, "HERDR_SESSION": session}
        state = Path(subprocess.run([ROOT / "scripts/octo-lite-state"], capture_output=True, text=True,
                                    check=True, env=env).stdout.strip())
        state.mkdir(parents=True, exist_ok=True)
        (state / "operator.toml").write_text(f'pane = "{pane}"\n')
        return state / "operator.toml"

    def said(self) -> list:
        """The messages Herdr was given so far, each its pane and text."""
        return [json.loads(line) for line in self.sent.read_text().splitlines()] if self.sent.exists() else []

    def settled(self) -> list:
        """The messages Herdr was given once each process the hook's runs
        started has ended, a sizing or a sender."""
        self.assertTrue(self.until(lambda: not self.started() - self.own), "a sizing or a sender still runs")
        return self.said()

    def told(self, result: subprocess.CompletedProcess, event: str = "PostToolUse") -> str:
        """The one line the agent is told, checked to only inform."""
        self.assertEqual(0, result.returncode, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual({"hookSpecificOutput"}, set(out), "inform only: no decision, no stop")
        self.assertEqual({"hookEventName", "additionalContext"}, set(out["hookSpecificOutput"]))
        self.assertEqual(event, out["hookSpecificOutput"]["hookEventName"])
        return out["hookSpecificOutput"]["additionalContext"]

    def claude(self, command: str, ms: float, *, cwd: Path | None = None, session: str = "s1",
               output: str = "", event: str = "PostToolUse", task: str | None = None,
               **tool_input) -> subprocess.CompletedProcess:
        self.calls += 1
        payload = {
            "session_id": session, "transcript_path": "/dev/null", "cwd": str(cwd or self.repo),
            "permission_mode": "bypassPermissions", "hook_event_name": event, "tool_name": "Bash",
            "tool_input": {"command": command, "description": "run", **tool_input},
            "tool_use_id": f"toolu_{self.calls}", "duration_ms": ms,
        }
        if event == "PostToolUseFailure":
            payload |= {"error": f"Exit code 1\n{output}", "is_interrupt": False}
        else:
            payload["tool_response"] = {"stdout": "", "stderr": output, "interrupted": False}
            if task:  # Claude 2.1's Bash output while the command runs on in the background
                payload["tool_response"]["backgroundTaskId"] = task
        return self.hook(payload)

    def codex(self, event: str, command: str, call: str, output: str = "") -> subprocess.CompletedProcess:
        payload = {
            "session_id": "019a-codex", "turn_id": "t1", "transcript_path": None, "cwd": str(self.repo),
            "hook_event_name": event, "model": "gpt", "permission_mode": "default",
            "tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": call,
        }
        if event == "PostToolUse":
            payload["tool_response"] = output
        return self.hook(payload)


class CommandTimeTests(HookCase):
    def test_claude_agent_is_told_how_long_the_command_took(self) -> None:
        self.assertEqual("octo-lite: this command took 1.2s.", self.told(self.claude("ls", 1234)))
        self.assertEqual("octo-lite: this command took 2m 05s.", self.told(self.claude("ls", 125000)))

    def test_failed_claude_command_is_told_too(self) -> None:
        line = self.told(self.claude("false", 800, event="PostToolUseFailure"), "PostToolUseFailure")
        self.assertEqual("octo-lite: this command took 0.8s.", line)

    def test_codex_agent_is_told_from_its_start_stamp(self) -> None:
        pre = self.codex("PreToolUse", "sleep 0.3", "call_1")
        self.assertEqual((0, ""), (pre.returncode, pre.stdout), "the start stamp tells nothing")
        time.sleep(0.3)
        line = self.told(self.codex("PostToolUse", "sleep 0.3", "call_1", "ok"))
        took = re.fullmatch(r"octo-lite: this command took (\S+)\.", line)
        self.assertTrue(took, line)
        self.assertGreaterEqual(seconds(took.group(1)), 0.3)

    def test_background_command_gets_no_line(self) -> None:
        result = self.claude("sleep 100", 12, run_in_background=True, task="b7k2q")
        self.assertEqual((0, ""), (result.returncode, result.stdout))

    def test_command_still_running_when_its_call_returns_gets_no_line_and_no_record(self) -> None:
        moved = self.claude("python3 -m unittest", 120000, task="b9x4m")  # timed out, moved on
        self.codex("PreToolUse", "python3 -m unittest", "call_2")
        outlived = self.codex(  # Codex 0.166 unified exec past its yield
            "PostToolUse", "python3 -m unittest", "call_2",
            "Chunk ID: 5c1e\nWall time: 10.0012 seconds\nProcess running with session ID 81\n"
            "Original token count: 4\nOutput:\nrunning 12 tests\n")
        for result in (moved, outlived):
            self.assertEqual((0, ""), (result.returncode, result.stdout))
        self.assertEqual([], list((self.state / "octo-lite/command-time").glob("*.json")))

    def test_records_older_than_a_week_are_dropped_when_a_session_starts(self) -> None:
        store = self.state / "octo-lite/command-time"
        store.mkdir(parents=True)
        old, stamp, recent = store / "old.json", store / "call_9.start", store / "recent.json"
        for path, days in ((old, 8), (stamp, 8), (recent, 1)):
            path.write_text("{}")
            os.utime(path, (time.time() - days * 86400,) * 2)
        self.told(self.claude("ls", 10, session="fresh"))
        # A disk mark is kept by its own rule (DiskWarningTests).
        self.assertEqual({"fresh.json", "recent.json"}, {p.name for p in store.iterdir() if p.suffix != ".told"})


class BoxLockTests(HookCase):
    """The test holding heavy.lock as another job would, real searches naming
    the box lock or quoting its wait line, and a real print of a lock job's
    saved output."""

    def run_command(self, command: str) -> tuple[float, str]:
        start = time.monotonic()
        done = subprocess.run(["sh", "-c", command], capture_output=True, text=True, env=self.env)
        return (time.monotonic() - start) * 1000, done.stdout + done.stderr

    def waiting(self) -> bool:
        """A process of the test waits on a flock: /proc/locks lists it blocked."""
        blocked = [line.split()[5] for line in Path("/proc/locks").read_text().splitlines() if " -> " in line]
        return bool({int(pid) for pid in blocked} & self.started())

    def test_reported_wait_is_told_apart_from_the_run(self) -> None:
        # acceptance-time-lock-reported: the test holds the box lock until the
        # command waits on it, then a second more. However slow the box, the
        # wait told is at least that second, and the run told is at least the
        # command's sleep and none of the hold, to span's rounding (0.5 s).
        lock = self.state / "octo-lite" / "heavy.lock"
        lock.parent.mkdir(parents=True)
        command = f"flock --verbose {lock} sleep 0.1"
        with lock.open("w") as hold:
            fcntl.flock(hold, fcntl.LOCK_EX)
            start = time.monotonic()
            run = subprocess.Popen(["sh", "-c", command], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env=self.env)
            self.assertTrue(self.until(self.waiting), "the command never waited on the lock")
            seen = time.monotonic()
            time.sleep(1)
            held = time.monotonic() - seen
        output = "".join(run.communicate())
        took = time.monotonic() - start
        line = self.told(self.claude(command, took * 1000, output=output))
        told = re.fullmatch(r"octo-lite: this command waited (\S+) for the box lock, then ran (\S+)\.", line)
        self.assertTrue(told, line)
        waited, ran = map(seconds, told.groups())
        self.assertGreaterEqual(waited, 1, "the hold was not told as the wait")
        self.assertGreaterEqual(ran, 0.1, "the command's sleep was not told as the run")
        self.assertLessEqual(ran, took - held + 0.5, "the hold was told as the run")

    def test_command_naming_the_box_lock_is_told_nothing_of_it(self) -> None:
        command = f"grep -rn heavy.lock {self.repo}"
        _, output = self.run_command(command)
        self.assertEqual("octo-lite: this command took 1.2s.",
                         self.told(self.claude(command, 1234, output=output)))

    def test_wait_line_quoted_inside_a_longer_line_reports_no_wait(self) -> None:
        (self.repo / "notes.py").write_text('WAIT = "flock: getting lock took 65.000000 seconds"\n')
        command = f"grep -rn 'getting lock took' {self.repo}"
        _, output = self.run_command(command)
        self.assertIn("flock: getting lock took 65.000000 seconds", output)
        self.assertEqual("octo-lite: this command took 1m 10s.",
                         self.told(self.claude(command, 70000, output=output)))
        self.codex("PreToolUse", command, "call_q")
        line = self.told(self.codex("PostToolUse", command, "call_q", f"Output:\n{output}"))
        self.assertRegex(line, r"^octo-lite: this command took \S+\.$")

    def test_printing_a_lock_jobs_saved_output_reports_no_wait(self) -> None:
        log = self.tmp / "suite.log"
        log.write_text("flock: getting lock took 65.000000 seconds\nflock: executing python3\nOK\n")
        command = f"cat {log}"
        ms, output = self.run_command(command)
        self.assertIn("\nflock: getting lock took 65.000000 seconds\n", f"\n{output}")
        self.assertEqual(f"octo-lite: this command took {ms / 1000:.1f}s.",
                         self.told(self.claude(command, ms, output=output)))


class SlowLoopTests(HookCase):
    SUITE = "python3 -m unittest"

    def edit(self, name: str = "app.py") -> None:
        path = self.repo / name
        path.write_text(path.read_text() + "y = 2\n" if path.exists() else "z = 3\n")

    def test_slow_rerun_after_an_edit_is_warned(self) -> None:
        self.edit()  # a file already changed before the first run
        self.assertNotIn(LOOP, self.told(self.claude(self.SUITE, 70000)))
        self.edit()  # changed again: its status is unchanged, its content is not
        line = self.told(self.claude(f"  {self.SUITE}\n", 75000))
        self.assertEqual(
            "octo-lite: this command took 1m 15s. Slow iteration loop: you have run this command"
            " 2 times this session, 2m 25s in all. Run only the tests your change affects, those of"
            " the code you touched and of its direct callers, and the full suite once, on the final"
            " head.", line)
        self.edit("new_test.py")
        self.assertIn("3 times this session, 3m 35s in all", self.told(self.claude(self.SUITE, 70000)))

    def test_fast_run_between_slow_runs_keeps_the_loop(self) -> None:
        self.told(self.claude(self.SUITE, 70000))
        self.edit()
        fast = self.told(self.claude(self.SUITE, 3000))  # say, an import error
        self.assertEqual("octo-lite: this command took 3.0s.", fast)
        self.edit()
        self.assertIn("3 times this session, 2m 23s in all", self.told(self.claude(self.SUITE, 70000)))

    def test_edit_before_a_fast_run_is_not_since_the_last_run(self) -> None:
        self.told(self.claude(self.SUITE, 70000))
        self.edit()
        self.told(self.claude(self.SUITE, 3000))
        self.assertEqual("octo-lite: this command took 1m 10s.", self.told(self.claude(self.SUITE, 70000)))

    def test_slow_rerun_with_no_edit_is_not_warned(self) -> None:
        self.told(self.claude(self.SUITE, 70000))
        self.assertEqual("octo-lite: this command took 1m 10s.", self.told(self.claude(self.SUITE, 70000)))

    def test_fast_rerun_after_an_edit_is_not_warned(self) -> None:
        self.told(self.claude(self.SUITE, 5000))
        self.edit()
        self.assertEqual("octo-lite: this command took 5.0s.", self.told(self.claude(self.SUITE, 5000)))

    def test_long_reported_wait_with_a_brief_run_is_not_slow(self) -> None:
        command = f"flock --verbose {self.state}/octo-lite/heavy.lock {self.SUITE}"
        wait = "flock: getting lock took 65.000000 seconds\nflock: executing python3\n"
        self.told(self.claude(command, 70000, output=wait))
        self.edit()
        line = self.told(self.claude(command, 70000, output=wait))
        self.assertEqual("octo-lite: this command waited 1m 05s for the box lock, then ran 5.0s.", line)

    def test_outside_a_repository_or_another_session_is_no_loop(self) -> None:
        elsewhere = self.tmp / "plain"
        elsewhere.mkdir()
        self.told(self.claude(self.SUITE, 70000, cwd=elsewhere))
        (elsewhere / "f").write_text("x")
        self.assertNotIn(LOOP, self.told(self.claude(self.SUITE, 70000, cwd=elsewhere)))
        self.told(self.claude(self.SUITE, 70000, session="a"))
        self.edit()
        self.assertNotIn(LOOP, self.told(self.claude(self.SUITE, 70000, session="b")))


class InformOnlyTests(HookCase):
    def test_warned_rerun_still_only_informs(self) -> None:
        self.told(self.claude(SlowLoopTests.SUITE, 70000))
        (self.repo / "app.py").write_text("x = 2\n")
        result = self.claude(SlowLoopTests.SUITE, 70000, event="PostToolUseFailure", output="FAILED")
        self.assertIn(LOOP, self.told(result, "PostToolUseFailure"))

    def test_hook_leaves_the_agents_git_index_alone(self) -> None:
        """git status refreshes and rewrites a stale index under index.lock,
        which fails the agent's own concurrent git add or commit."""
        app, index = self.repo / "app.py", self.repo / ".git/index"
        stamp = app.stat().st_mtime_ns - 5 * 10**9
        os.utime(app, ns=(stamp, stamp))  # stat changed, content not: the index is stale
        before = index.stat()
        self.told(self.claude(SlowLoopTests.SUITE, 70000))
        after = index.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))

    def test_hook_that_cannot_keep_its_records_adds_nothing(self) -> None:
        self.state.write_text("not a directory")
        for result in (self.claude("ls", 1234), self.codex("PreToolUse", "ls", "c1"),
                       self.codex("PostToolUse", "ls", "c1"), self.hook("not json")):
            self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))


class LaneCase(HookCase):
    """A Herdr session with an operator, its lanes, and its agents."""

    def setUp(self) -> None:
        super().setUp()
        self.operator_file = self.operator()

    def listed(self, name: str, pane: str, session: str | None = None) -> str:
        """Herdr lists name in pane of Herdr session session, else the caller's: that session."""
        session = session or self.env["HERDR_SESSION"]
        listed = self.tmp / "agents" / f"{session}.json"
        listed.parent.mkdir(exist_ok=True)
        agents = json.loads(listed.read_text())["result"]["agents"] if listed.exists() else []
        agents.append({"name": name, "pane_id": pane, "workspace_id": pane.partition(":")[0]})
        listed.write_text(json.dumps({"result": {"agents": agents}}))
        return session

    def lane(self, issue: str, owner: str) -> None:
        """A lane of the caller's Herdr session, its record naming its owner's pane."""
        lanes = self.operator_file.parent / "lanes"
        lanes.mkdir(exist_ok=True)
        (lanes / f"{issue.lower()}-lane.toml").write_text(
            f'owner = "{owner}"\nrepository = "varelaseb/octo-lite"\nissue = "{issue}"\ngoal = "Lane"\n'
            'started_at = "2026-12-09T00:00:00Z"\nwaiting_on = ""\n')

    def later(self, minutes: float) -> None:
        """minutes pass: each mark is that much older."""
        for mark in (self.state / "octo-lite/command-time").glob("*.told"):
            then = mark.stat().st_mtime - minutes * 60
            os.utime(mark, (then, then))

    def live(self, **env: str) -> subprocess.Popen:
        """A live process of the box, started with env."""
        proc = subprocess.Popen(["sleep", "infinity"], env={**self.env, **env})
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.own.add(proc.pid)
        return proc


class DiskWarningTests(LaneCase):
    """spec/domains/disk.spec.html#warning, every acceptance-disk-warn-*
    criterion: the fixture disk (fixtures/box) filled past each level by a
    lane agent's command; the operator's pane gets herdr-say's prompt."""

    TAIL = "Nothing was removed; each lane frees only what it made."

    def run_at(self, full: int, **env: str) -> str:
        """A lane agent's command, run with the disk at full%: the line it is told."""
        self.disk.write_text(str(full))
        saved, self.env = self.env, {**self.env, **env}
        try:
            return self.told(self.claude("npm ci", 1234))
        finally:
            self.env = saved

    def warning(self, full: int, free: str) -> str:
        return f"octo-lite disk warning: the box's disk is {full}% full, {free} free. {self.TAIL}"

    def test_operator_is_told_once_the_disk_passes_85(self) -> None:
        # acceptance-disk-warn-first: df's Use%, 5% kept for root.
        self.assertEqual("octo-lite: this command took 1.2s.", self.run_at(84))
        self.assertEqual([], self.settled())
        self.assertEqual("octo-lite: this command took 1.2s.", self.run_at(86))
        self.assertEqual([["w9:p1", self.warning(86, "13.3 GiB")]], self.settled())

    def test_the_warning_is_sent_at_once_and_sizes_no_disk(self) -> None:
        # acceptance-disk-warn-busy, warning-levels, warning-bound: no sizing
        # finishes, as on a box short of CPUs and disk reads; the warning
        # arrives while each sizing still runs, and each sizing walks only the
        # agent's scratch folder, by a niced du, never the whole disk.
        self.env["FAKE_DU_HANG"] = "1"
        folder = self.agent("implementer-ann-1", "wL1:p3", 12)
        self.run_at(84)
        self.run_at(86)
        self.assertTrue(self.until(self.said), "no warning")
        self.assertTrue(self.started() - self.own, "the warning waited on a sizing")
        self.assertEqual([["w9:p1", self.warning(86, "13.3 GiB")]], self.said())
        self.assertTrue(self.until(lambda: self.du.exists() and len(self.du.read_text().splitlines()) == 2),
                        "a sizing at each new 10 GiB, at 79.8 and 81.7 GiB used")
        for du in self.du.read_text().splitlines():
            self.assertRegex(du, rf"^[1-9]\d* -xsk {re.escape(str(folder))}$")

    def test_operator_is_told_no_more_while_the_disk_stays_under_90(self) -> None:
        # acceptance-disk-warn-once.
        self.run_at(86)
        for full in (86, 87, 89, 85):
            self.run_at(full)
        self.assertEqual(1, len(self.settled()))

    def test_operator_is_told_once_more_past_90(self) -> None:
        # acceptance-disk-warn-second.
        self.run_at(86)
        self.settled()
        self.run_at(91)
        self.run_at(93)
        self.assertEqual([["w9:p1", self.warning(86, "13.3 GiB")], ["w9:p1", self.warning(91, "8.6 GiB")]],
                         self.settled())

    def test_a_jump_past_both_levels_is_one_message(self) -> None:
        # warning-levels: one message, both levels told.
        self.run_at(92)
        self.run_at(86)
        self.assertEqual([["w9:p1", self.warning(92, "7.6 GiB")]], self.settled())

    def test_a_failed_send_is_told_by_a_later_check_a_few_minutes_on(self) -> None:
        # acceptance-disk-warn-failed-send, warning-levels: the first send finds
        # the operator's pane blocked; the retold message says the disk as it is
        # then, and once it lands its level is told no more, however long after.
        (self.tmp / "fail").touch()
        self.run_at(86)
        self.assertEqual([], self.settled())
        self.assertFalse((self.tmp / "fail").exists(), "no send failed")
        self.run_at(86)
        self.assertEqual([], self.settled(), "told again at once")
        self.later(3)
        self.run_at(88)
        self.assertEqual([["w9:p1", self.warning(88, "11.4 GiB")]], self.settled())
        for minutes in (3, 30, 60 * 24 * 30):
            self.later(minutes)
            self.run_at(88)
        self.assertEqual(1, len(self.settled()), "told again after it landed")

    def test_a_failed_jump_past_both_levels_is_told_again_as_one_message(self) -> None:
        # warning-levels: both levels its one message told are untold again.
        (self.tmp / "fail").touch()
        self.run_at(92)
        self.assertEqual([], self.settled())
        self.later(3)
        self.run_at(91)
        self.later(3)
        self.run_at(91)
        self.assertEqual([["w9:p1", self.warning(91, "8.6 GiB")]], self.settled())

    def test_a_send_that_fails_once_the_disk_was_freed_untells_nothing(self) -> None:
        # warning-levels: a send is held while the disk falls under 80% and
        # passes 85% again, told by a send that lands; the held one's failure
        # then neither has 85% told again nor keeps 90% from being told.
        (self.tmp / "fail").touch()
        with (self.tmp / "hold").open("w") as hold:
            fcntl.flock(hold, fcntl.LOCK_EX)
            self.run_at(92, FAKE_HOLD=hold.name)
            self.assertTrue(self.until(lambda: not (self.tmp / "fail").exists()), "no send was held")
            self.run_at(79)
            self.run_at(86)
            self.assertTrue(self.until(self.said), "not told again after the disk was under 80%")
        told = [["w9:p1", self.warning(86, "13.3 GiB")]]
        self.assertEqual(told, self.settled())
        self.later(3)
        self.run_at(86)
        self.assertEqual(told, self.settled(), "85% told again after it landed")
        self.run_at(91)
        self.assertEqual([*told, ["w9:p1", self.warning(91, "8.6 GiB")]], self.settled())

    def test_each_level_is_told_again_once_the_disk_was_back_under_80(self) -> None:
        # acceptance-disk-warn-again.
        self.run_at(91)
        self.settled()
        self.run_at(80)
        self.run_at(86)
        self.assertEqual(1, len(self.settled()), "re-armed before the disk was under 80%")
        self.run_at(79)
        self.run_at(86)
        self.assertEqual([self.warning(91, "8.6 GiB"), self.warning(86, "13.3 GiB")],
                         [text for _, text in self.settled()])

    def test_the_check_starts_no_process_until_a_level_or_10_gib_is_newly_reached(self) -> None:
        # warning-check, warning-scratch: the read is cheap. Under 85%,
        # rearming included, past a level already told, and with no multiple
        # of 10 GiB of used space newly reached, the hook starts no process:
        # one would cost every command of every agent. The fixture disk holds
        # 0.95 GiB a percent: 82.7, 77.9, 75.1, 47.5, 52.3 GiB used.
        spawns = self.tmp / "spawns.log"
        self.run_at(86)
        self.settled()
        for full in (87, 82, 79, 50, 55):
            self.run_at(full, FAKE_SPAWNS=str(spawns))
        self.assertFalse(spawns.exists(), spawns.read_text() if spawns.exists() else "")
        self.run_at(86)
        self.assertEqual(2, len(self.settled()), "not told again after the disk was under 80%")

    def test_a_told_level_outlasts_the_weekly_record_sweep(self) -> None:
        # warning-levels: told once until the disk is under 80%, however long
        # it stays full; a new session's sweep of week-old records keeps it.
        self.run_at(86)
        self.settled()
        old = time.time() - 8 * 86400
        for record in (self.state / "octo-lite/command-time").iterdir():
            os.utime(record, (old, old))
        self.told(self.claude("ls", 10, session="s-new"))
        self.assertEqual(1, len(self.settled()), "told again once its record was a week old")

    def test_concurrent_agents_tell_a_level_once(self) -> None:
        # warning-levels: once per session, however many agents cross it at once.
        self.disk.write_text("86")
        payload = {"session_id": "s", "cwd": str(self.repo), "hook_event_name": "PostToolUse",
                   "tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": {"stdout": ""},
                   "duration_ms": 10}
        hooks = [subprocess.Popen([str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  env=self.env) for _ in range(6)]
        for n, hook in enumerate(hooks):
            hook.communicate(json.dumps({**payload, "session_id": f"s{n}", "tool_use_id": f"u{n}"}))
        self.assertEqual(1, len(self.settled()))

    def test_each_session_has_its_operator_and_levels(self) -> None:
        # warning-levels: per session, the operator in its operator.toml.
        self.operator("s2", pane="w4:p7")
        self.run_at(86)
        self.run_at(86, HERDR_SESSION="s2")
        self.assertEqual(["w4:p7", "w9:p1"], sorted(pane for pane, _ in self.settled()))

    def test_the_default_sessions_operator_is_where_octo_lite_state_puts_it(self) -> None:
        # warning-levels: Herdr's default session exports no HERDR_SESSION.
        del self.env["HERDR_SESSION"]
        self.operator(pane="w2:p3")
        self.run_at(86)
        self.assertEqual(["w2:p3"], [pane for pane, _ in self.settled()])

    def test_with_no_operator_the_agent_is_told_beside_its_result(self) -> None:
        # acceptance-disk-warn-no-operator, warning-no-operator.
        self.operator_file.unlink()
        told = (f"octo-lite: this command took 1.2s. octo-lite disk warning: the box's disk is 86% full,"
                f" 13.3 GiB free. {self.TAIL}")
        self.assertEqual(told, self.run_at(86))
        self.assertEqual("octo-lite: this command took 1.2s.", self.run_at(87))
        self.assertEqual([], self.settled())

    def test_the_warning_only_informs(self) -> None:
        # acceptance-disk-warn-inform, warning-inform: the command's result
        # reaches the agent while an agent's scratch folder is still sized, as
        # without the warning; it removes nothing; a failed read adds nothing.
        keep = self.agent("implementer-ann-1", "wL1:p3", 1)
        self.assertEqual("octo-lite: this command took 1.2s.", self.run_at(95, FAKE_DU_HANG="1"))
        self.assertTrue(self.started() - self.own, "the hook waited on the warning")
        self.assertTrue(self.until(self.said), "no warning")
        self.assertEqual(1, len(self.said()))
        self.assertEqual("kept", (keep / "run.log").read_text())
        self.disk.write_text("not a number")
        self.assertEqual("octo-lite: this command took 1.2s.", self.told(self.claude("ls", 1234)))

    def holds(self, folder: Path, gib: float) -> None:
        """du sizes folder at gib GiB."""
        with (self.tmp / "du-sizes").open("a") as du:
            du.write(f"{round(gib * 2**20)}\t{folder}\n")

    def agent(self, name: str, pane: str, gib: float, below: str = "", session: str | None = None) -> Path:
        """A live agent of Herdr session session, else the caller's, listed by
        Herdr as name in pane: its scratch folder in ~/.ol, as herdr-spawn
        gives one, with a file in it, holding gib GiB, and a process of the
        pane with that folder, or folder below in it, for TMPDIR."""
        folder = self.tmp / ".ol" / uuid.uuid4().hex[:12]
        (folder / below).mkdir(parents=True, exist_ok=True)
        (folder / "run.log").write_text("kept")
        self.holds(folder, gib)
        session = self.listed(name, pane, session)
        self.live(TMPDIR=str(folder / below), HERDR_PANE_ID=pane, HERDR_SESSION=session)
        return folder

    def scratch(self, named: str, gib: str, full: int = 71, free: str = "27.6 GiB") -> str:
        return (f"octo-lite disk warning: {named} holds {gib} in its scratch folder; the box's disk is {full}% full,"
                f" {free} free. That folder is for temporary files that can be made again: have the agent"
                " remove what its runs no longer need, or stop the run that fills it.")

    def filled_by_10_gib(self) -> list:
        """The messages lane agents' commands send as they fill the disk from
        57 GiB to 67.45 GiB used, past a multiple of 10 GiB, under 85%: the
        first check, at 57 GiB, sizes too, and its messages are dropped first."""
        self.run_at(60)
        self.settled()
        self.sent.unlink(missing_ok=True)
        self.run_at(62)
        self.run_at(71)
        return self.settled()

    def test_each_new_10_gib_of_used_space_starts_one_sizing(self) -> None:
        # warning-scratch: hovering at a multiple sizes once; a multiple is new
        # again only once the used space is 10 GiB below it. Each sizing is one
        # detached sender, as the hook starts it, under 85% sizing alone.
        spawns, sizings = self.tmp / "spawns.log", []
        for full in (60, 62, 59, 64, 58, 71, 64, 50, 64):  # 57, 58.9, 56.1, 60.8, 55.1, 67.5, 60.8, 47.5, 60.8 GiB
            self.run_at(full, FAKE_SPAWNS=str(spawns))
            sizings.append(spawns.read_text().count("--scratch-sizing the box's disk is"))
        self.assertEqual([1, 1, 1, 2, 2, 2, 2, 2, 3], sizings)

    def test_owner_is_told_of_a_workers_scratch_folder_over_10_gib(self) -> None:
        # acceptance-disk-warn-scratch-owner, warning-scratch-owner: told to the
        # lane owner, not the operator; the folder keeps every file.
        self.lane("ANN-1", owner="wL1:p1")
        folder = self.agent("implementer-ann-1", "wL1:p3", 12, below="tmp.x1")
        self.assertEqual([["wL1:p1", self.scratch("implementer-ann-1 (pane wL1:p3, lane ANN-1)", "12.0 GiB")]],
                         self.filled_by_10_gib())
        self.assertEqual("kept", (folder / "run.log").read_text())

    def test_no_one_is_told_of_scratch_folders_under_10_gib(self) -> None:
        # acceptance-disk-warn-scratch-small.
        self.lane("ANN-1", owner="wL1:p1")
        self.agent("ann1-lane", "wL1:p1", 9.9)
        self.agent("implementer-ann-1", "wL1:p3", 9)
        self.assertEqual([], self.filled_by_10_gib())

    def test_operator_is_told_of_a_lane_owners_or_lone_agents_scratch_folder(self) -> None:
        # acceptance-disk-warn-scratch-lane-owner, warning-scratch-agent: a
        # lane owner's owner, and that of an agent in no lane's space, is the
        # operator.
        self.lane("ANN-1", owner="wL1:p1")
        self.agent("ann1-lane", "wL1:p1", 11)
        self.agent("scientist-ann-9", "wS5:p2", 13)
        self.assertEqual([["w9:p1", self.scratch("scientist-ann-9 (pane wS5:p2)", "13.0 GiB")],
                          ["w9:p1", self.scratch("ann1-lane (pane wL1:p1, lane ANN-1)", "11.0 GiB")]],
                         self.filled_by_10_gib())

    def test_a_sizing_that_never_finishes_ends_at_its_bound_telling_no_one(self) -> None:
        # acceptance-disk-warn-scratch-busy, warning-bound: the worker's folder
        # is never sized; the bound, shortened to a second (fixtures/box),
        # kills its du within the settling wait, which ends short of an
        # unshortened bound, and the folder is left out. Each du is counted as
        # it is started: the bound may kill one before it runs.
        spawns = self.tmp / "spawns.log"
        self.lane("ANN-1", owner="wL1:p1")
        self.agent("implementer-ann-1", "wL1:p3", 12)
        self.env |= {"FAKE_DU_HANG": "1", "FAKE_BOUND": "1", "FAKE_SPAWNS": str(spawns)}
        self.run_at(60)
        self.run_at(71)
        self.assertEqual([], self.settled())
        self.assertEqual(2, spawns.read_text().count("nice du -xsk "), "a sizing at 57 and at 67.5 GiB used")

    def test_a_failed_agent_lookup_costs_only_that_agents_name(self) -> None:
        # warning-inform, warning-scratch-owner: an agent is in a session
        # whose Herdr prints nothing, as with no server running. With no
        # operator there, its folder is told to no one; with one, it goes
        # unnamed; the other owner's message goes each time.
        lost = f"test-{uuid.uuid4().hex}"
        self.lane("ANN-1", owner="wL1:p1")
        self.agent("implementer-ann-1", "wL1:p3", 12)
        self.agent("scientist-ann-9", "wS5:p2", 13, session=lost)
        (self.tmp / "agents" / f"{lost}.json").write_text("")
        self.run_at(60)
        self.assertEqual([["wL1:p1", self.scratch("implementer-ann-1 (pane wL1:p3, lane ANN-1)", "12.0 GiB",
                                                  60, "38.0 GiB")]], self.settled())
        self.sent.unlink()
        self.operator(lost, pane="w4:p7")
        self.run_at(71)
        self.assertEqual([["w4:p7", self.scratch("the agent (pane wS5:p2)", "13.0 GiB")],
                          ["wL1:p1", self.scratch("implementer-ann-1 (pane wL1:p3, lane ANN-1)", "12.0 GiB")]],
                         self.settled())


class MemoryWarningTests(LaneCase):
    """spec/domains/memory.spec.html#warning, every acceptance-memory-warn-*
    criterion: the fixture memory (fixtures/box) taken under each share as a
    lane agent's command finds it; the box's processes as ps lists them, lane
    agents' live, a service's past any pid Linux gives; the operator's pane
    gets herdr-say's prompt. Time passes as each mark's age."""

    TOOK = "octo-lite: this command took 1.2s."
    TAIL = "Nothing was stopped."
    NONE = 4194304  # past any pid Linux gives: a process whose environment no one reads
    HELD = ("`python3 -m pytest tests` 30.0 GiB, of implementer-ann-1 (pane wL1:p3, lane ANN-1);"
            " `postgres: main` 20.0 GiB;"
            " `claude --name ann1-lane` 10.0 GiB, of ann1-lane (pane wL1:p1, lane ANN-1)")

    def setUp(self) -> None:
        super().setUp()
        self.lane("ANN-1", owner="wL1:p1")
        self.test = self.live(HERDR_PANE_ID="wL1:p3", HERDR_SESSION=self.listed("implementer-ann-1", "wL1:p3"))
        self.owner = self.live(HERDR_PANE_ID="wL1:p1", HERDR_SESSION=self.listed("ann1-lane", "wL1:p1"))
        self.processes([(10, self.owner.pid, "claude --name ann1-lane"), (0.5, self.NONE + 1, "sshd: admin"),
                        (30, self.test.pid, "python3 -m pytest tests"), (20, self.NONE, "postgres: main")])

    def processes(self, held: list) -> None:
        """ps lists each process held, its GiB, pid, and command."""
        self.ps.write_text("".join(f"{round(gib * 2**20):>10} {pid:>7} {command}\n" for gib, pid, command in held))

    def run_at(self, share: float, **env: str) -> str:
        """A lane agent's command, run with share% of memory available: the line it is told."""
        self.memory.write_text(str(share))
        saved, self.env = self.env, {**self.env, **env}
        try:
            return self.told(self.claude("python3 -m pytest", 1234))
        finally:
            self.env = saved

    def warning(self, available: str, held: str = HELD) -> str:
        return (f"octo-lite memory warning: the box's memory is {available} of 100.0 GiB."
                f" Processes holding the most: {held}. {self.TAIL}")

    def test_operator_is_told_once_memory_is_under_15(self) -> None:
        # acceptance-memory-warn-first, warning-low, warning-holder: the
        # three processes holding the most, a lane agent's named with its
        # agent, pane, and lane, a service's by its command alone.
        self.assertEqual(self.TOOK, self.run_at(15.5))
        self.assertEqual([], self.settled())
        self.assertEqual(self.TOOK, self.run_at(12))
        self.assertEqual([["w9:p1", self.warning("12% available, 12.0 GiB")]], self.settled())

    def test_a_long_command_is_named_by_its_start(self) -> None:
        # warning-low: a script passed whole, as python3 -c takes it, is no
        # message line.
        script = "python3 -c import runpy, sys?from pathlib import Path?" + "held = 1?" * 40
        self.processes([(40, self.NONE, script)])
        self.run_at(12)
        self.assertEqual([["w9:p1", self.warning("12% available, 12.0 GiB", f"`{script[:80]}…` 40.0 GiB")]],
                         self.settled())

    def test_operator_is_told_no_more_while_memory_stays_under_20(self) -> None:
        # acceptance-memory-warn-once, warning-row-quiet.
        self.run_at(12)
        self.settled()
        for share in (13, 18, 19.9, 14, 10):
            self.later(4)
            self.run_at(share)
        self.assertEqual(1, len(self.settled()))

    def test_operator_is_told_again_once_memory_was_over_20(self) -> None:
        # acceptance-memory-warn-again, warning-row-rearm.
        self.run_at(12)
        self.settled()
        self.run_at(20)
        self.run_at(12)
        self.assertEqual(1, len(self.settled()), "re-armed before memory was over 20%")
        self.run_at(21)
        self.run_at(14.5)
        self.assertEqual([self.warning("12% available, 12.0 GiB"), self.warning("14% available, 14.5 GiB")],
                         [text for _, text in self.settled()])

    def test_operator_is_told_again_after_30_minutes_under_15(self) -> None:
        # acceptance-memory-warn-quiet-ends, warning-row-reminder: naming the
        # processes holding the most then; under 20% but not 15%, not told.
        self.run_at(12)
        self.settled()
        self.processes([(9, self.NONE, "node vitest"), (8, self.NONE + 1, "sshd: admin"),
                        (31, self.test.pid, "python3 -m pytest tests")])
        self.later(29)
        self.run_at(12)
        self.later(1)
        self.run_at(17)
        self.assertEqual(1, len(self.settled()))
        self.run_at(13)
        then = ("`python3 -m pytest tests` 31.0 GiB, of implementer-ann-1 (pane wL1:p3, lane ANN-1);"
                " `node vitest` 9.0 GiB; `sshd: admin` 8.0 GiB")
        self.assertEqual([self.warning("12% available, 12.0 GiB"), self.warning("13% available, 13.0 GiB", then)],
                         [text for _, text in self.settled()])

    def test_a_failed_send_is_told_by_a_later_check_a_few_minutes_on(self) -> None:
        # acceptance-memory-warn-failed-send, warning-row-failed: the first
        # send finds the operator's pane blocked.
        (self.tmp / "fail").touch()
        self.run_at(15.5)
        self.run_at(12)
        self.assertEqual([], self.settled())
        marks = (self.state / "octo-lite/command-time").glob("*.told")
        self.assertTrue(any(m.stat().st_mtime < time.time() - 60 for m in marks), "the failed send was never marked")
        self.assertFalse((self.tmp / "fail").exists())
        self.run_at(12)
        self.assertEqual([], self.settled(), "told again at once")
        self.later(3)
        self.run_at(13)
        self.assertEqual([["w9:p1", self.warning("13% available, 13.0 GiB")]], self.settled())

    def test_with_no_operator_the_agent_is_told_beside_its_result(self) -> None:
        # acceptance-memory-warn-no-operator, warning-no-operator, command-time time-row-memory.
        self.operator_file.unlink()
        self.assertEqual(self.TOOK, self.run_at(15.5))
        self.assertEqual(f"{self.TOOK} octo-lite memory warning: the box's memory is 12% available,"
                         f" 12.0 GiB of 100.0 GiB. {self.TAIL}", self.run_at(12))
        self.assertEqual(self.TOOK, self.run_at(11))
        self.assertEqual([], self.settled())

    def test_each_session_has_its_operator_and_concurrent_agents_tell_it_once(self) -> None:
        # warning-session, warning-row-first: once per session, however many
        # agents find memory low at once.
        self.operator("s2", pane="w4:p7")
        self.memory.write_text("12")
        payload = {"session_id": "s", "cwd": str(self.repo), "hook_event_name": "PostToolUse",
                   "tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": {"stdout": ""},
                   "duration_ms": 10}
        hooks = [subprocess.Popen([str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  env=self.env) for _ in range(6)]
        for n, hook in enumerate(hooks):
            hook.stdin.write(json.dumps({**payload, "session_id": f"s{n}", "tool_use_id": f"u{n}"}))
            hook.stdin.close()
        for hook in hooks:
            with hook:
                hook.stdout.read()
        self.run_at(12, HERDR_SESSION="s2")
        self.assertEqual(["w4:p7", "w9:p1"], sorted(pane for pane, _ in self.settled()))

    def test_the_check_starts_no_process_until_a_message_is_due(self) -> None:
        # warning-check: the read is cheap; only a message due starts a
        # process. The fresh store's first command sizes the disk.
        spawns = self.tmp / "spawns.log"
        self.run_at(50)
        for share in (17, 12, 13, 19, 25, 50, 18):
            self.run_at(share, FAKE_SPAWNS=str(spawns))
        started = [line for line in spawns.read_text().splitlines() if HOOK.name in line]
        self.assertEqual(1, len(started), started)
        self.assertIn(" --memory-warning w9:p1 ", started[0])

    def test_the_warning_only_informs(self) -> None:
        # acceptance-memory-warn-inform, warning-inform: the command's result
        # reaches the agent while the warning still reads the processes, its
        # ps held; every process runs on; its only write is its mark; a failed
        # read adds nothing.
        self.run_at(50)
        with (self.tmp / "hold").open("w") as hold:
            fcntl.flock(hold, fcntl.LOCK_EX)
            before = set(self.tmp.rglob("*"))
            self.assertEqual(self.TOOK, self.run_at(12, FAKE_PS_HOLD=hold.name))
            self.assertTrue(self.started() - self.own, "the hook waited on the warning")
        self.assertEqual(1, len(self.settled()))
        self.assertEqual([None, None], [self.test.poll(), self.owner.poll()])
        added = set(self.tmp.rglob("*")) - before - {self.sent}
        self.assertEqual([(self.state / "octo-lite/command-time", ".told")], [(p.parent, p.suffix) for p in added])
        self.memory.write_text("not a number")
        self.assertEqual(self.TOOK, self.told(self.claude("ls", 1234)))


class StallReportTests(LaneCase):
    """spec/domains/herdr-transport.spec.html#transport-stall-report, criteria
    #acceptance-stall-told, #acceptance-stall-failed-send,
    #acceptance-stall-failed-send-resumed, and #acceptance-stall-awaited's operator half: a
    Claude lane agent's turn a dropped connection ended, as Claude 2.1.328's
    StopFailure input carries it; the operator's pane gets herdr-say's prompt.
    Waits are processes started as herdr-await starts them, among the box's."""

    NAME, PANE = "ann9999-stall-owner", "wZZ9:p2"
    LOST, LIMIT = "server_error: API Error: Connection lost mid-response.", "rate_limit: API Error: Cooling down."

    def setUp(self) -> None:
        super().setUp()
        self.env["HERDR_PANE_ID"] = self.PANE
        self.session("s-owner", self.NAME)
        self.transcript = self.tmp / "s-owner.jsonl"

    def report(self, error: str = LOST) -> list:
        return ["w9:p1", f"octo-lite: ann9999-stall-owner (pane wZZ9:p2) stopped on an API error ({error}) with no"
                         " wait on it. Resume it: herdr-await ann9999-stall-owner continue"]

    def reply(self, **record) -> None:
        """A reply ends the agent's transcript, as Claude records it."""
        with self.transcript.open("a") as f:
            f.write(json.dumps({"type": "assistant", "isSidechain": False, "message": {"content": []}, **record}) + "\n")

    def stop(self, session: str = "s-owner", error: str = LOST, **env: str | None) -> None:
        """The agent's turn ends on an API error; the hook tells it nothing."""
        kind, text = error.split(": ", 1)
        self.reply(isApiErrorMessage=True, error=kind)
        payload = {"session_id": session, "transcript_path": str(self.transcript), "cwd": str(self.repo),
                   "hook_event_name": "StopFailure", "error": kind,
                   "last_assistant_message": f"{text}\nRetry later."}
        run = {k: v for k, v in {**self.env, **env}.items() if v is not None}
        result = subprocess.run([str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, env=run)
        self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))

    def owed(self) -> None:
        """The agent stops, and the send telling it fails."""
        (self.tmp / "fail").touch()
        self.stop()
        self.assertEqual([], self.settled())
        self.assertFalse((self.tmp / "fail").exists(), "no send failed")

    @contextlib.contextmanager
    def held_send(self):
        """The agent stops, and the send telling it is held, to fail at the end."""
        (self.tmp / "fail").touch()
        with (self.tmp / "hold").open("w") as hold:
            fcntl.flock(hold, fcntl.LOCK_EX)
            self.stop(FAKE_HOLD=hold.name)
            self.assertTrue(self.until(lambda: not (self.tmp / "fail").exists()), "no send was held")
            yield

    def other(self, minutes: float = 0, **env: str) -> None:
        """minutes on, another agent of the session runs a shell command."""
        self.later(minutes)
        saved, self.env = self.env, {**self.env, "HERDR_PANE_ID": "wZZ8:p1", **env}
        try:
            self.assertEqual("octo-lite: this command took 1.2s.", self.told(self.claude("ls", 1234)))
        finally:
            self.env = saved

    def wait_on(self, target: str, **env: str) -> subprocess.Popen:
        """A herdr-await of the owner's pane on target."""
        wait = subprocess.Popen(["sleep", "infinity"], env={**self.env, "HERDR_PANE_ID": "wZZ9:p1",
                                                       "HERDR_AWAIT_ON": target, **env})
        self.addCleanup(wait.wait)
        self.addCleanup(wait.kill)
        self.own.add(wait.pid)
        return wait

    def test_a_lane_agent_stopped_with_no_wait_on_it_is_told_to_the_operator(self) -> None:
        # acceptance-stall-told.
        self.stop()
        self.assertEqual([self.report()], self.settled())

    def test_only_a_wait_of_its_session_on_it_holds_the_report(self) -> None:
        # acceptance-stall-awaited: that wait names it stalled; the operator
        # is told nothing, the wait on it by name or by pane.
        self.wait_on("ann9999-stall-worker")
        self.wait_on(self.NAME, HERDR_SESSION="s2")
        self.stop()
        self.assertEqual(1, len(self.settled()), "a wait on another agent or of another session held it")
        for target in (self.NAME, self.PANE):
            wait = self.wait_on(target)
            self.stop()
            wait.kill()
        self.assertEqual([self.report()], self.settled())

    def test_only_a_lane_agents_stop_is_told(self) -> None:
        # transport-stall-report: not the operator's own turn, a one-shot
        # Claude a command of the pane ran, a Claude in no Herdr pane, or a
        # turn in a session with no operator.
        self.session("s-operator", "ops-10")
        self.session("s-judge", "tmp-58", source="derived")
        self.stop("s-operator", HERDR_PANE_ID="w9:p1")
        self.stop("s-judge")
        self.stop(HERDR_PANE_ID=None)
        self.stop(HERDR_SESSION="s3")
        self.stop()
        self.assertEqual([self.report()], self.settled())

    def test_a_failed_send_is_told_by_a_later_command_once(self) -> None:
        # acceptance-stall-failed-send: minutes on, by any agent's command,
        # though a subagent of the stopped agent replied since; one that
        # landed is told no more, however long after.
        self.owed()
        self.reply(isSidechain=True)
        self.other()
        self.assertEqual([], self.settled(), "told again at once")
        self.other(3)
        self.assertEqual([self.report()], self.settled())
        for minutes in (3, 30, 60 * 24 * 30):
            self.other(minutes)
        self.assertEqual([self.report()], self.settled(), "told again after it landed")

    def test_a_failed_send_is_dropped_once_the_agent_works_again(self) -> None:
        # acceptance-stall-failed-send-resumed: resumed by anyone, its turn
        # replying with no shell command.
        self.owed()
        self.reply()
        for minutes in (3, 3, 60 * 24 * 30):
            self.other(minutes)
        self.assertEqual([], self.settled())

    def test_concurrent_agents_send_an_owed_report_once(self) -> None:
        # transport-stall-report: however many agents' commands find it due at once.
        self.owed()
        self.other()
        self.later(3)
        hooks = [subprocess.Popen([str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  env=self.env) for _ in range(12)]
        for n, hook in enumerate(hooks):
            hook.stdin.write(json.dumps({
                "session_id": f"s{n}", "cwd": str(self.repo), "hook_event_name": "PostToolUse", "tool_name": "Bash",
                "tool_input": {"command": "ls"}, "tool_response": {"stdout": ""}, "tool_use_id": f"u{n}",
                "duration_ms": 10}))
            hook.stdin.close()
        for hook in hooks:
            with hook:
                hook.stdout.read()
        self.assertEqual([self.report()], self.settled())

    def test_a_new_stop_is_told_in_place_of_the_one_still_owed(self) -> None:
        # transport-stall-report: resumed, the agent stops on another error;
        # the older send, failing only then, has neither stop told again.
        with self.held_send():
            self.reply()
            self.stop(error=self.LIMIT)
            self.assertTrue(self.until(self.said), "the new stop was not told")
        self.settled()
        for minutes in (3, 60 * 24 * 30):
            self.other(minutes)
        self.assertEqual([self.report(self.LIMIT)], self.settled())

    def test_a_new_stop_a_wait_is_on_drops_the_one_still_owed(self) -> None:
        # acceptance-stall-awaited: the wait names the agent stalled.
        self.owed()
        self.wait_on(self.NAME)
        self.stop()
        self.other(3)
        self.assertEqual([], self.settled())

    def test_a_report_whose_sender_was_killed_is_told_a_day_on(self) -> None:
        # transport-stall-report: a box restart ends the send, its failure unread.
        with self.held_send():
            for pid in self.started() - self.own:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
        self.other(60 * 25)
        self.assertEqual([self.report()], self.settled())

    def test_the_check_starts_no_process_until_a_report_is_due(self) -> None:
        # transport-stall-report: every command of every agent runs the check.
        # The fresh store's first command sizes the disk.
        spawns = self.tmp / "spawns.log"
        self.other()
        self.other(FAKE_SPAWNS=str(spawns))
        self.owed()
        self.other(1, FAKE_SPAWNS=str(spawns))
        self.assertFalse(spawns.exists(), spawns.read_text() if spawns.exists() else "")
        self.other(2, FAKE_SPAWNS=str(spawns))
        self.assertIn(" --stall-report w9:p1 ", spawns.read_text())


class ChangeNoticeTests(HookCase):
    """spec/domains/octo-lite.spec.html#roles-contract-notice, criteria
    #acceptance-contract-notice-once, #acceptance-contract-notice-fetched, and
    #acceptance-contract-notice-owner: the fixture is an octo-lite clone the
    hook runs from, the box's onboarding file keeping two operating models, one
    of a clone of an origin and two repositories', one in no clone, and
    Claude's record of each session, started a minute ago; each file last
    changed an hour ago, until a test changes it as a pull would."""

    OPERATOR, OWNER = "w9:p1", "w9:p5"
    TOOK = "octo-lite: this command took 1.2s."

    def setUp(self) -> None:
        super().setUp()
        self.clone = self.tmp / "octo-lite"
        (self.clone / "scripts").mkdir(parents=True)
        self.script = self.clone / "scripts" / HOOK.name
        shutil.copy2(HOOK, self.script)
        shutil.copy2(ROOT / "scripts/octo-lite-state", self.clone / "scripts")
        self.contract, self.part = self.clone / "agents/meta-operator.md", self.clone / "agents/parts/every-role.md"
        self.models = [self.tmp / "aa/AGENTS.md", self.tmp / "bb/AGENTS.md"]
        self.origin = self.tmp / "aa-origin"
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.origin))
        self.merge("v1\n")
        self.git(self.tmp, "clone", "-q", str(self.origin), str(self.models[0].parent))
        hour_ago = time.time() - 3600
        for path in (self.contract, self.part, self.clone / "agents/orchestrator.md", *self.models):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("v1\n")
            os.utime(path, (hour_ago, hour_ago))
        self.operator(pane=self.OPERATOR)
        self.env["HERDR_PANE_ID"] = self.OPERATOR
        (self.state / "octo-lite/onboarding.toml").write_text(
            f'status = "done"\noperating_model = "{self.models[0]}"\n\n[operating_models]\n'
            f'"owner/aa" = "{self.models[0]}"\n"owner/bb" = "{self.models[1]}"\n'
            f'"owner/cc" = "{self.models[0]}"\n')
        started = round((time.time() - 60) * 1000)
        self.session("s-op", "ops-1", startedAt=started)
        self.session("s-owner", "ann1-owner", startedAt=started)

    def git(self, repo: Path, *args: str) -> None:
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, env=self.env)

    def merge(self, text: str) -> None:
        """The operating model's text on its origin's main from now on."""
        (self.origin / "AGENTS.md").write_text(text)
        self.git(self.origin, "add", "-A")
        self.git(self.origin, "commit", "-qm", "model")

    def fetch(self) -> None:
        self.git(self.models[0].parent, "fetch", "-q", "origin")

    def pull(self) -> None:
        self.git(self.models[0].parent, "pull", "-q", "--ff-only")

    def change(self, path: Path) -> None:
        time.sleep(0.05)  # past the file clock's tick of the last command's record
        path.write_text(path.read_text() + "v2\n")

    def run_in(self, pane: str, session: str) -> str:
        self.env["HERDR_PANE_ID"] = pane
        return self.told(self.claude("git pull", 1234, session=session))

    def notice(self, *named: str) -> str:
        return (f"{self.TOOK} octo-lite change notice: since your session started,"
                f" the box took a change to {', '.join(named)}.")

    def test_operator_is_told_a_change_once(self) -> None:
        # acceptance-contract-notice-once; it writes nothing into the clone.
        self.change(self.contract)
        clone = sorted(self.clone.rglob("*"))
        self.assertEqual(self.notice(f"the meta-operator contract ({self.contract})"),
                         self.run_in(self.OPERATOR, "s-op"))
        self.assertEqual(self.TOOK, self.run_in(self.OPERATOR, "s-op"))
        self.assertEqual(clone, sorted(self.clone.rglob("*")))

    def test_each_later_change_is_named_at_the_next_command(self) -> None:
        # roles-contract-notice: each file it or owners load, each operating
        # model the box keeps, one gone as a torn-down worktree's is, skipped.
        self.models[0].unlink()
        self.assertEqual(self.TOOK, self.run_in(self.OPERATOR, "s-op"))
        self.change(self.part)
        self.change(self.models[1])
        self.assertEqual(self.notice(f"the every-role part ({self.part})", f"the operating model ({self.models[1]})"),
                         self.run_in(self.OPERATOR, "s-op"))
        self.change(self.part)
        self.assertEqual(self.notice(f"the every-role part ({self.part})"), self.run_in(self.OPERATOR, "s-op"))
        self.assertEqual(self.TOOK, self.run_in(self.OPERATOR, "s-op"))

    def test_a_fetched_model_change_is_told_once_and_not_again_when_pulled(self) -> None:
        # acceptance-contract-notice-fetched; the fetch may come before the
        # session's first command, a compaction between.
        told = self.notice(f"the operating model ({self.models[0]})")
        self.start()
        for text, first in (("v2\n", True), ("v3\n", False)):
            with self.subTest(first=first):
                self.merge(text)
                self.fetch()
                self.start("compact")
                self.assertEqual(told, self.run_in(self.OPERATOR, "s-op"))
                self.assertEqual(self.TOOK, self.run_in(self.OPERATOR, "s-op"))
                self.pull()
                self.assertEqual(text, self.models[0].read_text())
                self.assertEqual(self.TOOK, self.run_in(self.OPERATOR, "s-op"))

    def test_a_model_change_pulled_or_made_in_its_clone_is_told_once(self) -> None:
        # roles-contract-notice: the text a spawn would hand has changed.
        told = self.notice(f"the operating model ({self.models[0]})")
        self.start()
        self.merge("v2\n")
        for change in (self.pull, lambda: self.change(self.models[0])):
            change()
            self.assertEqual(told, self.run_in(self.OPERATOR, "s-op"))
            self.assertEqual(self.TOOK, self.run_in(self.OPERATOR, "s-op"))

    def test_a_model_change_from_before_the_session_is_not_told(self) -> None:
        # roles-contract-notice: the session started with that text, which the
        # operator's last one had not seen.
        self.start()
        self.assertEqual(self.TOOK, self.run_in(self.OPERATOR, "s-op"))
        self.merge("v2\n")
        self.fetch()
        self.start(session_id="s-op2")
        self.session("s-op2", "ops-2", startedAt=round(time.time() * 1000))
        self.assertEqual(self.TOOK, self.run_in(self.OPERATOR, "s-op2"))

    def test_lane_owner_is_told_nothing(self) -> None:
        # acceptance-contract-notice-owner, the last pane one the operator's
        # file names in part; the check starts no process, as it runs after
        # every command of every agent. A first command, before the change,
        # finds the fresh store's disk at a new 10 GiB and starts its sizing
        # (disk.spec.html#warning-scratch).
        self.run_in(self.OWNER, "s-owner")
        self.change(self.clone / "agents/orchestrator.md")
        spawns = self.tmp / "spawns.log"
        self.env["FAKE_SPAWNS"] = str(spawns)
        for pane in (self.OWNER, "w9:p"):
            self.assertEqual(self.TOOK, self.run_in(pane, "s-owner"))
        self.assertFalse(spawns.exists(), spawns.read_text() if spawns.exists() else "")

    def test_a_failed_notice_adds_nothing(self) -> None:
        # time-row-contract-notice, acceptance-hooks-inform-rule.
        self.change(self.contract)
        (self.state / "octo-lite/onboarding.toml").write_text("not [toml")
        self.assertEqual(self.TOOK, self.run_in(self.OPERATOR, "s-op"))


class OperatorCase(HookCase):
    """The fleet operator in the pane its operator.toml names."""

    OPERATOR, OWNER, TOOK = "w9:p1", "w9:p5", "octo-lite: this command took 1.2s."

    def setUp(self) -> None:
        super().setUp()
        self.dir = self.operator(pane=self.OPERATOR).parent
        self.env["HERDR_PANE_ID"] = self.OPERATOR

    def beside(self, command: str, **given) -> str:
        """What the agent is told after its command's time."""
        told = self.told(self.claude(command, 1234, **given))
        self.assertTrue(told.startswith(self.TOOK), told)
        return told[len(self.TOOK):].strip()


class HandsOnTests(OperatorCase):
    """spec/domains/octo-lite.spec.html#roles-operator-hands-on and its table."""

    def warning(self, *kinds: str) -> str:
        return (f"octo-lite hands-on warning: this command is hands-on work, {', '.join(kinds)}:"
                " hand such work to a peer in its own workspace.")

    def test_hands_on_work_is_warned(self) -> None:
        # acceptance-hands-on-warned; each row of the table, at each command.
        query, diff = "a database query (psql)", "reading a full diff ({})"
        script, heredoc = "running a script of your own ({})", "writing from the shell (heredoc)"
        for command, *kinds in (
                ("psql -c 'select 1'", query),
                ("psql -c 'select 1'", query),
                ("cd /tmp && PGUSER=x timeout -k 10s 60 sudo -u postgres /usr/bin/psql app", query),
                ("prod-psql -c 'select 1' | head", "a database query (prod-psql)"),
                ("for i in 1 2; do psql -c 'select 1'; done", query),
                ("bash -lc 'psql -c \"select 1\"'", query),
                ("X=\"$(prod-psql -c 'select 1')\"", "a database query (prod-psql)"),
                ("echo \"rows: `/usr/bin/psql -c 'select 1'`\"", query),
                ("git diff", diff.format("git")),
                ("git -C /tmp diff origin/main...HEAD -- app.py | head -50", diff.format("git")),
                ("git diff --stat && git diff", diff.format("git")),
                ("git diff --stat -p", diff.format("git")),
                ("git show HEAD", diff.format("git")),
                ("git log -p -2", diff.format("git")),
                ("gh pr diff 5 -R o/r", diff.format("gh")),
                ("gh -R o/r pr diff 5", diff.format("gh")),
                ("python3 -Ic 'print(1)'", script.format("python3")),
                ("herdr agent list | python3 -", script.format("python3")),
                ("node -e 'console.log(1)'", script.format("node")),
                ("python3 fix.py --all", script.format("python3")),
                ("./fix.py", script.format("fix.py")),
                ("cat > note.md <<'EOF'\nit's `text\nEOF\n", heredoc),
                ("gh pr comment 5 --body \"$(cat <<'EOF'\nit's \"ok\" (\nEOF\n)\"", heredoc),
                ("python3 - <<'EOF'\nprint('psql')\nEOF\ngit diff", script.format("python3"),
                 diff.format("git"), heredoc)):
            with self.subTest(command=command):
                self.assertEqual(self.warning(*kinds), self.beside(command))

    def test_a_light_lookup_is_not_warned(self) -> None:
        # acceptance-hands-on-light; roles-operator-hands-on: text naming a
        # program, and a line the hook cannot read, draw none.
        for command in (
                "gh pr diff 5 --name-only", "git diff --stat HEAD~1 | tail -5", "git -C . diff --name-only -- app.py",
                "git show -s --format=%h", "git show HEAD:app.py", "git log -3 --oneline", "gh pr view 5 --json files",
                'gh issue create --body "run psql, then git diff"', "echo psql # psql", "command -v psql",
                'gh pr comment 5 --body "run psql to check"', 'echo "$(date) prod-psql is up"',
                "grep -rn '<<' psql", "pg_isready", "curl -s localhost/health/db", "jq . <<< '{}'",
                "cat <(echo psql) 2>&1 >psql", "echo $((1 << 2))", "python3 --version", "python3 -m json.tool x.json",
                f"cd {self.repo} && python3 app.py", f"octo-lite-lock --cores 2 python3 {self.repo}/app.py",
                "octo-lite-state", "printf '%s\\n' '{\"kind\": \"note\"}' >> ops.handoffs.jsonl",
                "psql -c 'select 1"):
            with self.subTest(command=command):
                self.assertEqual("", self.beside(command, cwd=self.tmp if command.startswith("cd") else None))

    def test_a_peer_is_not_warned(self) -> None:
        # acceptance-hands-on-peer
        self.env["HERDR_PANE_ID"] = self.OWNER
        self.assertEqual("", self.beside("git diff"))

    def test_a_command_still_running_or_failed_is_warned(self) -> None:
        # time-row-background: the warning alone, no time.
        warned = self.warning("a database query (psql)")
        running = self.claude("psql -f big.sql", 12, run_in_background=True, task="b1")
        self.assertEqual(warned, self.told(running))
        self.assertEqual("", self.claude("sleep 9", 12, run_in_background=True, task="b2").stdout)
        failed = self.claude("psql -c x", 1234, event="PostToolUseFailure")
        self.assertEqual(f"{self.TOOK} {warned}", self.told(failed, "PostToolUseFailure"))


class MissingAskTests(OperatorCase):
    """spec/domains/octo-lite.spec.html#roles-operator-asks, criterion
    #acceptance-asks-notice."""

    def lane(self, name: str, *lines: dict | str) -> None:
        lanes = self.dir / "lanes"
        lanes.mkdir(exist_ok=True)
        (lanes / f"{name}.toml").write_text('owner = "w9:p5"\n')
        with (lanes / f"{name}.handoffs.jsonl").open("a") as log:
            log.writelines(f"{line if isinstance(line, str) else json.dumps(line)}\n" for line in lines)

    def gate(self, gate: str, event: str, **fields: str) -> dict:
        return {"at": "2026-12-27T00:00:00Z", "kind": "gate", "gate": gate, "event": event, **fields}

    def queue(self, *lanes: str) -> None:
        (self.dir / "operator.asks.toml").write_text(
            "last = 9\n" + "".join(f'[[ask]]\nn = {n}\nlane = "{lane}"\n' for n, lane in enumerate(lanes)))

    def notice(self, lanes: str) -> str:
        return (f"octo-lite missing ask notice: your asks queue ({self.dir / 'operator.asks.toml'}) has no ask for"
                f" {lanes}, whose gate line is open: queue it, or append its answered line.")

    def test_an_open_ask_the_queue_lacks_is_named_until_settled(self) -> None:
        self.lane("ann1-a", self.gate("spec review", "asked"), "{torn")
        self.lane("ann2-b", self.gate("spec review", "asked"), self.gate("spec review", "answered"),
                  self.gate("answer", "asked"), self.gate("merge", "asked"))
        self.lane("ann3-c", self.gate("merge", "asked"), self.gate("merge", "answered"))
        for _ in range(2):  # no queue file yet; at each command
            self.assertEqual(self.notice("ann1-a (spec review), ann2-b (answer, merge)"), self.beside("true"))
        self.queue("ann2-b")
        self.assertEqual(self.notice("ann1-a (spec review)"), self.beside("true"))
        self.lane("ann1-a", self.gate("spec review", "answered"))
        self.assertEqual("", self.beside("true"))
        self.lane("ann1-a", self.gate("spec review", "asked"))
        self.assertEqual(self.notice("ann1-a (spec review)"), self.beside("true"), "asked again")

    def test_an_answer_closes_only_the_ask_it_answers(self) -> None:
        # handoff-kind-gate, acceptance-gate-answer-own-ask
        def asked(**fields: str) -> dict:
            return self.gate("answer", "asked", **fields)

        def answered(**fields: str) -> dict:
            return self.gate("answer", "answered", **fields)

        for lines, still in (
                ([asked(ask="a"), asked(ask="b")], "answer, answer"),
                ([asked(ask="a"), asked(ask="b"), answered(ask="b")], "answer"),
                ([asked(ask="a"), asked(ask="b"), answered(ask="b"), answered(ask="a")], ""),
                ([asked(ask="a"), asked(ask="b"), asked(), answered()], ""),
                ([asked(ask="a"), asked(ask="a")], "answer"),
                ([asked(), asked()], "answer"),
                ([asked(), asked(ask="a"), answered(ask="a")], "answer"),
                ([asked(), answered(ask="a")], "answer"),
                ([self.gate("merge", "asked"), asked(ask="a"), answered()], "merge")):
            with self.subTest(lines=lines):
                (self.dir / "lanes/ann1-a.handoffs.jsonl").unlink(missing_ok=True)
                self.lane("ann1-a", *lines)
                self.assertEqual(self.notice(f"ann1-a ({still})") if still else "", self.beside("true"))

    def test_a_gate_line_appended_after_a_cut_off_one_is_read_whole(self) -> None:
        # spec/domains/octo-lite.spec.html#handoff-lines-json: the answer lands
        # on the cut-off line. An ask herdr-ask appends, its `at` after its
        # fields, takes a line of its own past a cut-off one.
        self.lane("ann1-a", self.gate("merge", "asked"))
        log = self.dir / "lanes/ann1-a.handoffs.jsonl"
        with log.open("a") as f:
            f.write('{"at": "2026-12-27T00:0')
        self.lane("ann1-a", self.gate("merge", "answered"))
        self.assertEqual("", self.beside("true"))
        with log.open("a") as f:
            f.write('{"at": "2026-12-27T00:0')
        ask = Path(__file__).resolve().parents[1] / "skills/herdr-comms/assets/herdr-ask"
        fields = json.dumps({"gate": "answer", "link": "u", "verb": "answer"})
        subprocess.run([ask, "--sent", "ann1-a", fields], check=True, env={**os.environ, **self.env})
        self.assertEqual(self.notice("ann1-a (answer)"), self.beside("true"))

    def test_only_the_operator_is_told_and_a_failure_adds_nothing(self) -> None:
        self.lane("ann1-a", self.gate("merge", "asked"))
        self.env["HERDR_PANE_ID"] = self.OWNER
        self.assertEqual("", self.beside("true"))
        self.env["HERDR_PANE_ID"] = self.OPERATOR
        (self.dir / "operator.asks.toml").write_text("not [toml")
        self.assertEqual("", self.beside("true"))


class InvariantsTests(OperatorCase):
    """spec/domains/octo-lite.spec.html#roles-operator-invariants."""

    def hold(self, *lines: str) -> str:
        path = self.dir / "operator.invariants.md"
        path.write_text("".join(f"{line}\n" for line in lines))
        return f"octo-lite product invariants ({path}):\n"

    def test_the_operator_is_handed_them_at_each_start(self) -> None:
        # acceptance-invariants-start, acceptance-invariants-compact
        line = "Record more, \"never\" remove data."
        head = self.hold(line)
        for source in ("startup", "resume", "clear", "compact"):
            with self.subTest(source=source):
                self.assertEqual(head + line, self.told(self.start(source), "SessionStart"))
        (self.dir / "operator.toml").unlink()  # a first start, before it writes its pane
        self.assertEqual(head + line, self.told(self.start(agent_type="meta-operator"), "SessionStart"))

    def test_past_the_cap_it_is_told_to_cut(self) -> None:
        # acceptance-invariants-cap: 25 lines of 200 characters.
        over = ("\nThe file is over its cap of 25 lines of 200 characters each,"
                " and what is past it is left out here: cut the file.")
        full = ["x" * 200] * 25
        head = self.hold(*full)
        self.assertEqual(head + "\n".join(full), self.told(self.start(), "SessionStart"))
        for lines in (full + ["y"], ["x" * 201, *full[1:]]):
            self.hold(*lines)
            self.assertEqual(head + "\n".join(full) + over, self.told(self.start(), "SessionStart"))

    def test_no_file_or_another_agent_is_handed_nothing(self) -> None:
        self.assertEqual("", self.start().stdout)
        self.hold()
        self.assertEqual("", self.start().stdout)
        self.hold("Never remove data.")
        self.env["HERDR_PANE_ID"] = self.OWNER
        self.assertEqual("", self.start(agent_type="orchestrator").stdout)


class HooksInformRuleTests(HookCase):
    """Project rule #acceptance-hooks-inform-rule: every hook octo-lite
    registers, read from the settings the installer writes, only informs."""

    def test_every_registered_hook_only_informs(self) -> None:
        prefix = self.tmp / "prefix"
        # Herdr, as every tool at its floor, is its stand-in: no test reaches the box's.
        done = subprocess.run([str(INSTALLER), "--prefix", str(prefix)], capture_output=True, text=True,
                              env={**self.env, "PATH": f"{ROOT / 'tests/floor-bin'}:{OFFLINE}"},
                              stdin=subprocess.DEVNULL)
        self.assertEqual([], problems(done), done.stderr)
        registered = []
        for settings in (prefix / ".claude/settings.json", prefix / ".codex/hooks.json"):
            for event, groups in json.loads(settings.read_text())["hooks"].items():
                registered += [(event, h["command"]) for g in groups for h in g["hooks"]]
        self.assertTrue(registered)
        for event, command in registered:
            self.assertTrue(Path(command).resolve().is_relative_to(ROOT), command)
            payload = {"session_id": "s", "turn_id": "t", "cwd": str(self.repo), "hook_event_name": event,
                       "tool_name": "Bash", "tool_use_id": "u", "tool_input": {"command": "true"},
                       "tool_response": "", "duration_ms": 70000}
            for stdin in (json.dumps(payload), json.dumps(payload), "{"):
                with self.subTest(event=event, stdin=stdin[:20]):
                    result = subprocess.run(["sh", "-c", command], input=stdin, capture_output=True,
                                            text=True, env=self.env)
                    self.assertEqual(0, result.returncode, "exit 2 blocks in Codex PreToolUse")
                    if result.stdout:
                        self.told(result, event)


if __name__ == "__main__":
    unittest.main()
