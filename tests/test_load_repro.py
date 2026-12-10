"""A test failure the box's load causes is reproduced by the one recipe the
every-role part states (spec/domains/octo-lite.spec.html#roles-load-repro):
run here exactly as agents/parts/every-role.md writes it, its placeholders
filled, as a heavy job by the test-run recipe tests/test_run_recipe.py runs,
on a test that holds until told to end, fails a run, passes, or hangs
(#acceptance-load-repro-share, -fails, -holds, -hangs). The lock is this
checkout's, on a faked box of 2 CPUs; the load runs seconds only, on one CPU
at the lowest priority."""

from __future__ import annotations

import re
import subprocess
import time
import unittest
from pathlib import Path

from tests.test_box_lock import FAULT
from tests.test_run_recipe import NAME, PART, Recipe, session

# A test counting its runs beside it that fails the run its argument names, as
# a time bound a busy box trips fails.
TEST = ('n=$(($(cat "$0.runs" 2>/dev/null || echo 0) + 1)); echo $n >"$0.runs"; '
        '[ "$n" != "$1" ] || { echo "AssertionError: run $n took 7.2s, past its 5s bound" >&2; exit 1; }\n')
# A test that says it runs, then holds until told to end, or hangs, never told.
HOLD = 'touch "$0.ran"; until [ -e "$0.end" ]; do sleep 0.02; done\n'


def stat(pid: int) -> list[str]:
    """Process pid's /proc stat fields from its state on, field 3 at index 0."""
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()


class LoadReproTest(Recipe):
    CPUS = 2  # so a short job beside the repro starts only when the repro holds one place

    def setUp(self) -> None:
        super().setUp()
        # The part's recipe, as its code: the script, and the asks and command
        # of the heavy job that runs it.
        rule = next(rule for rule in PART.read_text(encoding="utf-8").split("\n\n") if "`#roles-load-repro`" in rule)
        code = re.findall(r"`([^`]+)`", rule)
        pick = lambda start: next(span for span in code if span.startswith(start))
        self.script, self.asks, self.command = pick("for "), pick("--cores "), pick("sh ")
        self.test = self.tmp / "test"

    def repro(self, test: str, runs: str, fails: str = "0", limit: str = "1h") -> tuple[subprocess.Popen, Path]:
        """Run the recipe on self.test, written as test and failing its run
        fails, in a lane's checkout: the script in a file of the scratch
        folder, run as a heavy job."""
        self.test.write_text(test)
        script = self.tmp / "repro.sh"
        script.write_text(self.script.replace("<test>", f"sh {self.test} {fails}").replace("<runs>", runs) + "\n")
        return self.start("lane", limit, True, self.command.replace("<script>", str(script)), self.asks)

    def session_of(self, folder: Path) -> int:
        return int((folder / ".git/pids" / NAME).read_text())

    def holding(self, proc: subprocess.Popen, folder: Path) -> int:
        """The repro's session once its test runs, its loops started before it."""
        deadline = time.monotonic() + FAULT
        while not Path(f"{self.test}.ran").exists():
            self.assertIsNone(proc.poll(), "the repro ended before its test ran")
            self.assertLess(time.monotonic(), deadline, "the repro's test never ran")
            time.sleep(0.02)
        return self.session_of(folder)

    def output(self) -> str:
        return (self.tmp / "lane.out").read_text()

    def test_a_repro_holds_one_short_place_and_one_cpu_beside_another_lanes_short_job(self):
        # #acceptance-load-repro-share
        proc, folder = self.repro(HOLD, "1")
        sid = self.holding(proc, folder)
        cpus, nices, busy = set(), set(), 0
        for pid in session(sid):
            try:
                cpus.add(re.search(r"^Cpus_allowed_list:\s*(\S+)$", Path(f"/proc/{pid}/status").read_text(), re.M)[1])
                fields = stat(pid)
            except OSError:  # gone as it is read, as each sleep of the test goes
                continue
            nices.add(fields[16])
            busy += fields[0] == "R"
        self.assertEqual(len(cpus), 1, f"every process it starts runs on one CPU: {cpus}")
        self.assertRegex(cpus.pop(), r"^\d+$")
        self.assertEqual(nices, {"19"}, "every process it starts runs at the box lock's priority")
        self.assertGreaterEqual(busy, 3, "its busy loops run, each always runnable")
        queue = subprocess.run(["octo-lite-lock", "--queue"], env=self.env, capture_output=True, text=True,
                               check=True).stdout
        jobs = [line for line in queue.splitlines() if line.startswith("ok box lock job running: ")]
        self.assertEqual(len(jobs), 1, queue)
        self.assertRegex(jobs[0], rf", short, on 1 CPU for .*, process {sid}$")
        other = subprocess.run(["octo-lite-lock", "--short", "true"], cwd=self.tmp, env=self.env,
                               capture_output=True, text=True, timeout=FAULT)
        self.assertEqual(other.returncode, 0, other.stderr)
        self.assertIsNone(proc.poll(), "the other lane's short job ran beside the repro, never after it")
        Path(f"{self.test}.end").touch()
        self.assertEqual(proc.wait(FAULT), 0, self.output())
        self.assertEqual(self.left(sid), [], "none of its load still runs")

    def test_before_the_fix_the_first_failing_run_ends_it_with_its_assertion(self):
        # #acceptance-load-repro-fails
        proc, folder = self.repro(TEST, "5", fails="3")
        self.assertEqual(proc.wait(FAULT), 1, self.output())  # the test's own code, within its limit
        self.assertEqual(Path(f"{self.test}.runs").read_text(), "3\n", "no run after the first failing one")
        self.assertIn("AssertionError: run 3 took 7.2s, past its 5s bound", self.output())
        self.assertNotIn("runs passed", self.output())
        self.assertEqual(self.left(self.session_of(folder)), [], "none of its load still runs")

    def test_after_the_fix_every_run_passes_and_it_says_how_many_ran(self):
        # #acceptance-load-repro-holds
        proc, folder = self.repro(TEST, "3")
        self.assertEqual(proc.wait(FAULT), 0, self.output())
        self.assertEqual(Path(f"{self.test}.runs").read_text(), "3\n")
        self.assertIn("runs passed: 3\n", self.output())
        self.assertEqual(self.left(self.session_of(folder)), [], "none of its load still runs")

    def test_a_test_that_hangs_ends_at_the_limit_with_its_load(self):
        # #acceptance-load-repro-hangs
        proc, folder = self.repro(HOLD, "3", limit="10s")  # seconds, past its loops' start
        sid = self.holding(proc, folder)
        running = session(sid)
        self.assertEqual(proc.wait(FAULT), 124, self.output())  # timeout's, at its limit
        self.assertEqual(self.left(sid, *running), [], "no process it started still runs, its loops included")


if __name__ == "__main__":
    unittest.main()
