"""A test's one wait on a process it started: on the state it checks, while that
process makes progress, never on the clock
(spec/domains/octo-lite.spec.html#acceptance-test-wait-rule, #roles-test-wait).

`of` names the processes judged, those that do the work the state waits on: a
Popen or a pid, that process and every one under it; or an environment line,
"NAME=value", every process that carries it, one run apart from its starter
included. One of them that waits by design, as on a gate the test holds, uses
no processor time, so name too what it waits for."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path


def tagged(line: str, argv: str = "") -> list[int]:
    """Live processes whose environment holds line whole and whose argv holds
    argv, bytes throughout, as a stranger's may be no UTF-8. Each poll of a
    wait scans the box, so it opens each environment plainly, a tenth of what
    pathlib costs, and reads a tagged one's argv alone."""
    found, whole = [], b"\0%b\0" % line.encode()
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/environ", "rb", 0) as environ:
                if whole not in b"\0" + environ.read():
                    continue
            if argv.encode() in Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" "):
                found.append(int(pid))
        except OSError:  # another user's, or gone
            pass
    return found


def end(line: str) -> None:
    """Kill every process whose environment holds line, until a scan finds
    none, as one may fork meanwhile: the last a test does before its folder
    goes, as one still writing there fails the removal."""
    while pids := tagged(line):
        for pid in pids:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def under(pid: int) -> list[int]:
    """Process pid and every one under it."""
    found = [pid]
    for pid in found:
        try:
            for children in Path(f"/proc/{pid}/task").glob("*/children"):
                found += map(int, children.read_text().split())
        except OSError:  # gone mid-scan
            pass
    return found


def ran(pid: int) -> int | None:
    """The processor time pid has had, in ns, or None once it is gone."""
    try:
        return int(Path(f"/proc/{pid}/schedstat").read_text().split()[0])
    except OSError:
        return None


def progressing(of, check, state, stall: float = 20, ceiling: float = 600):
    """check's first true value, waited on while a process of `of` gains
    processor time, however loaded the box; fails naming state, the one not
    reached or what tells it as the wait fails, once none has for `stall`
    seconds, none left included, or at `ceiling`."""
    start = moved = time.monotonic()
    had: dict[int, int] = {}
    fail = lambda why: AssertionError(f"{state() if callable(state) else state}: {why}")
    while not (value := check()):
        pids = tagged(of) if isinstance(of, str) else under(getattr(of, "pid", of))
        cpu = {pid: ns for pid in pids if (ns := ran(pid)) is not None}
        # Timed at the reads, not before the scan: on a starved box one scan
        # of /proc takes seconds, which are no stall of `of`.
        now = time.monotonic()
        if any(ns > had.get(pid, -1) for pid, ns in cpu.items()):
            moved = now
        had.update(cpu)
        if now - moved > stall:
            raise fail(f"no progress for {stall:g}s" if cpu else "its processes exited")
        if now - start > ceiling:
            raise fail(f"still not reached after {ceiling:g}s")
        time.sleep(0.05)
    return value


def ended(p: subprocess.Popen, state: str = "the process never ended", **bounds) -> int:
    """p's exit code, once it has ended."""
    progressing(p, lambda: p.poll() is not None, state, **bounds)
    return p.returncode


def run(argv, state: str = "the command never ended", input: str = "", **popen) -> subprocess.CompletedProcess:
    """argv run to its end, input on its standard input unless popen gives
    one, its output captured; one that stalls is killed."""
    with tempfile.TemporaryFile("w+") as given, tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        given.write(input)
        given.seek(0)
        with subprocess.Popen(argv, **{"stdin": given, "stdout": out, "stderr": err, **popen}) as p:
            try:
                ended(p, state)
            finally:
                p.kill()
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(argv, p.returncode, out.read(), err.read())
