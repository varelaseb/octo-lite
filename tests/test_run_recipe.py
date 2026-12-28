"""Every test run on the box ends by itself and is stopped only through its
own record, by the one recipe the every-role part states
(spec/domains/octo-lite.spec.html#roles-test-run): run here exactly as
agents/parts/every-role.md writes it, its placeholders filled, on a command
that never finishes, alone and under the box lock (#acceptance-test-run-ends,
#acceptance-test-run-stop, #acceptance-test-run-stop-lock,
#acceptance-test-run-yield). The lock is this
checkout's, on a faked box as tests/test_box_lock.py fakes one."""

from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests import progress
from tests.test_box_lock import BOX, LOCK, UNNICED, alive

ROOT = Path(__file__).resolve().parents[1]
PART = ROOT / "agents/parts/every-role.md"
# A test that never finishes, holding a worker as a test runner does: the same
# command in every lane, recording the worker it started in the folder it runs in.
NEVER = 'sh -c "sleep 86400 & echo \\$! > ran; wait"'
NAME = "suite"


def spans(anchor: str, *starts: str) -> list[str]:
    """The part's rule at anchor, as its code: its first code span starting
    with each of starts."""
    rule = next(rule for rule in PART.read_text(encoding="utf-8").split("\n\n") if f"`{anchor}`" in rule)
    code = re.findall(r"`([^`]+)`", rule)
    return [next(span for span in code if span.startswith(start)) for start in starts]


def session(sid: int) -> list[int]:
    """The live processes of session sid, as setsid starts a run in one."""
    found = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            state, _, _, of = stat.read_text().rsplit(")", 1)[1].split()[:4]
        except OSError:  # gone as it is read
            continue
        if int(of) == sid and state != "Z":
            found.append(int(stat.parent.name))
    return sorted(found)


class Recipe(unittest.TestCase):
    """The part's recipe, run in a lane's checkout on this checkout's lock."""

    CPUS = 16  # the faked box's

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        # The part's rule, as its code: the folder it makes, a test run, a
        # heavy job's lock put before its limit, in place of nice, and the stop.
        self.mkdir, run, heavy, self.stop = spans("#roles-test-run", "mkdir ", "setsid ", "exec octo-lite-lock ", "kill ")
        limited = heavy.replace("octo-lite-lock [asks] ", "nice -n 19 ")
        self.assertIn(limited, run, "the heavy job puts the lock, which sets its own priority, in place of the run's")
        self.runs = {False: run, True: run.replace(limited, heavy)}
        # this checkout's lock, on a box of CPUS CPUs and 64 GB, 62 GB free
        meminfo = self.tmp / "meminfo"
        meminfo.write_text(f"MemTotal: {64 * 10**9 // 1024} kB\nMemFree: 1024 kB\n"
                           f"MemAvailable: {62 * 10**9 // 1024} kB\n")
        bin = self.tmp / "bin"
        bin.mkdir()
        lock = shlex.join([sys.executable, "-B", "-c", BOX, str(LOCK), str(self.CPUS), str(meminfo)])
        (bin / "octo-lite-lock").write_text(f'#!/bin/sh\nexec {lock} "$@"\n')
        (bin / "octo-lite-lock").chmod(0o755)
        env = {k: v for k, v in os.environ.items() if k != "BOX_HEAVY_CORES"}  # no outer job here
        self.env = {**env, "PATH": f"{bin}:{env['PATH']}", "XDG_STATE_HOME": str(self.tmp / "state")}

    def start(self, lane: str, limit: str, heavy: bool, command: str = NEVER,
              asks: str = "") -> tuple[subprocess.Popen, Path]:
        """Run command in lane's checkout by the recipe, a heavy job asking
        asks, as a shell tool runs it; the run and its checkout."""
        folder = self.tmp / lane
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        run = (self.runs[heavy].replace("<name>", NAME).replace("<limit>", limit)
               .replace("[asks] ", asks and f"{asks} ").replace("<command>", command))
        with open(self.tmp / f"{lane}.out", "w") as out:
            proc = subprocess.Popen(["bash", "-c", f"{self.mkdir} && {run}"], cwd=folder, env=self.env,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        self.addCleanup(self.end, proc, folder)
        return proc, folder

    def end(self, proc: subprocess.Popen, folder: Path) -> None:
        """Kill what the test leaves of the run in folder, by its record: a
        failed test's run, or one whose limit is not under test."""
        if (record := folder / ".git/pids" / NAME).exists():
            for pid in session(int(record.read_text())):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        progress.ended(proc)

    def ran(self, folder: Path) -> tuple[int, int]:
        """The session of the run in folder and the worker its command
        recorded, once recorded: the record is written before the command
        runs, so its limit may end the run before this reads them."""
        started = folder / "ran"
        self.until(lambda: started.exists() and started.read_text().endswith("\n"), f"the run in {folder} never ran")
        return int((folder / ".git/pids" / NAME).read_text()), int(started.read_text())

    def until(self, check, state: str) -> None:
        """check() true, while any process of the test, each carrying its
        state home, makes progress."""
        progress.progressing(f"XDG_STATE_HOME={self.tmp / 'state'}", check, state)

    def assert_none_left(self, what: str, sid: int, *workers: int) -> None:
        """Nothing of session sid or of its workers runs on, what named."""
        self.until(lambda: not session(sid) and not any(map(alive, workers)), f"{what} runs on")


class RecipeTest(Recipe):
    def ends_at_its_limit(self, heavy: bool) -> None:
        # #acceptance-test-run-ends
        began = time.monotonic()
        proc, folder = self.start("lane", "2s", heavy)
        sid, worker = self.ran(folder)
        self.assertEqual(progress.ended(proc), 124, (self.tmp / "lane.out").read_text())  # timeout's, at its limit
        self.assertGreaterEqual(time.monotonic() - began, 2)
        self.assert_none_left("a process of the run, or its worker,", sid, worker)

    def stops_alone(self, heavy: bool) -> None:
        # #acceptance-test-run-stop, #acceptance-test-run-stop-lock: neither
        # limit is under test, so neither may fire first; cleanup ends the
        # other run by its record.
        mine, folder = self.start("mine", "1h", heavy)
        _, other = self.start("other", "1h", heavy)
        (sid, worker), (other_sid, other_worker) = self.ran(folder), self.ran(other)
        running = session(other_sid)
        self.assertIn(other_worker, running, "the other lane's record names its run")
        stop = self.stop.replace("<file>", shlex.quote(str(folder / ".git/pids" / NAME)))
        subprocess.run(["bash", "-c", stop], cwd=folder, env=self.env, check=True)
        progress.ended(mine)
        self.assert_none_left("a process of the stopped run", sid, worker)
        self.assertEqual([pid for pid in running if alive(pid)], running, "the other lane's run runs on")

    def test_a_run_that_never_finishes_ends_at_its_limit_with_nothing_left(self):
        self.ends_at_its_limit(heavy=False)

    def test_a_heavy_run_that_never_finishes_ends_at_its_limit_with_nothing_left(self):
        self.ends_at_its_limit(heavy=True)

    def test_a_run_stopped_through_its_file_ends_while_the_same_command_runs_on(self):
        self.stops_alone(heavy=False)

    def test_a_heavy_run_stopped_through_its_file_ends_while_the_same_command_runs_on(self):
        self.stops_alone(heavy=True)

    @UNNICED
    def test_every_process_of_a_run_outside_the_lock_runs_below_a_merge_path_suite(self):
        # #acceptance-test-run-yield
        _, mine = self.start("mine", "1h", False)
        _, suite = self.start("suite", "1h", True, asks="--merge")
        run, merge = ({os.getpriority(os.PRIO_PROCESS, pid) for pid in session(self.ran(folder)[0])}
                      for folder in (mine, suite))
        self.assertEqual((run, merge), ({19}, {10}))


if __name__ == "__main__":
    unittest.main()
