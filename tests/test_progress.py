"""The suite's one wait on a process a test started, tests/progress.py
(spec/domains/octo-lite.spec.html#acceptance-test-wait-rule)."""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from tests import progress

# Busy work of its first argument's seconds that then marks the file its
# second names, far past the stretches the tests give.
BUSY = 'end=$((SECONDS + $0)); while ((SECONDS < end)); do :; done; touch "$1"; exec sleep 600'


class ProgressTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.reached = Path(tmp.name) / "reached"
        self.line = f"TEST_RUN={uuid.uuid4()}"
        name, mark = self.line.split("=")
        self.env = {**os.environ, name: mark}

    def start(self, *argv: str | bytes) -> subprocess.Popen:
        p = subprocess.Popen(argv, env=self.env)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def fails(self, of, why: str, check=lambda: False, **bounds: float) -> None:
        """The wait on `of` fails with one line, the state then why."""
        with self.assertRaises(AssertionError) as e:
            progress.progressing(of, check, "the never never ran", **bounds)
        self.assertEqual(str(e.exception), f"the never never ran: {why}")

    def test_progress_past_the_stretch_reaches_the_state(self) -> None:
        # given as the process, then by a line of its environment
        for of in (lambda p: p, lambda p: self.line):
            p = self.start("bash", "-c", BUSY, "5", str(self.reached))
            self.assertTrue(progress.progressing(of(p), self.reached.exists, "the busy work never ended", stall=2))
            self.reached.unlink()
            p.kill()
            p.wait()

    def test_the_work_of_a_process_under_the_one_given_is_its_progress(self) -> None:
        p = self.start("bash", "-c", f"bash -c '{BUSY}' 5 \"$0\" & wait", str(self.reached))
        self.addCleanup(progress.end, self.line)
        self.assertTrue(progress.progressing(p, self.reached.exists, "the busy work never ended", stall=2))

    def test_a_stall_fails_naming_the_state(self) -> None:
        self.fails(self.start("sleep", "600"), "no progress for 1s", stall=1)
        self.fails(self.line, "no progress for 1s", stall=1)

    def test_an_exit_short_of_the_state_fails_naming_the_state(self) -> None:
        p = self.start("true")
        p.wait()
        self.fails(p, "its processes exited", stall=1)
        self.fails(self.line, "its processes exited", stall=1)

    def test_a_process_that_ends_mid_scan_has_none_under_it(self) -> None:
        p = self.start("sleep", "600")
        stat = os.stat

        def ends(path, **how):
            # p ends as the scan looks at its threads, answered as the kernel
            # answers a stat its end overtakes
            if str(path) == f"/proc/{p.pid}/task":
                p.kill()
                p.wait()
                raise ProcessLookupError(errno.ESRCH, os.strerror(errno.ESRCH), str(path))
            return stat(path, **how)

        with mock.patch("os.stat", ends):
            self.assertEqual(progress.under(p.pid), [p.pid])
        self.assertEqual(p.returncode, -9, "it never ended mid-scan")

    def test_the_ceiling_fails_a_process_that_never_stalls_naming_the_state(self) -> None:
        self.fails(self.start("bash", "-c", "while :; do :; done"), "still not reached after 2s", ceiling=2)

    def test_tagged_lists_a_process_whose_argv_holds_a_byte_that_is_no_utf8(self) -> None:
        # a stranger's such argv errors no wait on this box either
        p = self.start(sys.executable, "-c", "import time; time.sleep(600)", b"\xff")
        progress.progressing(p, lambda: progress.tagged(self.line, "time.sleep"), "it never ran")
        self.assertEqual(progress.tagged(self.line), [p.pid])
        self.assertEqual(progress.tagged(self.line, "time.sleep"), [p.pid])
        self.assertEqual(progress.tagged(self.line, "another"), [])
        self.assertEqual(progress.tagged(self.line[:-1]), [], "a line is matched whole")

    def test_end_kills_every_tagged_process_and_no_other(self) -> None:
        other = subprocess.Popen(["sleep", "600"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        p = self.start("bash", "-c", "sleep 600 & sleep 600; :")
        progress.progressing(p, lambda: len(progress.tagged(self.line)) == 3, "it never ran")
        progress.end(self.line)
        self.assertEqual((progress.tagged(self.line), progress.ended(p), other.poll()), ([], -9, None))

    def test_run_gives_a_commands_exit_and_output(self) -> None:
        r = progress.run(["sh", "-c", "cat; echo err >&2; exit 3"], input="in\n", env=self.env)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (3, "in\n", "err\n"))


if __name__ == "__main__":
    unittest.main()
