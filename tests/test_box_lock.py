"""octo-lite's box lock admits a box's heavy jobs by the CPUs each asks
for, in line, merge-path jobs first, short jobs beside them, while each
one's share of memory is free, tells a waiting job its place, the jobs
ahead of it, and what it waits on, tells a job the commit it starts on,
pins each job to its CPUs and tells it their count, runs it at the lowest
CPU priority, a merge-path job above it, holds each job to its memory limit, a browser it starts
too, passes a stop on to its job and leaves a Ctrl-C to it however soon
either lands, ends a job held to a limit that does not succeed whole,
runs a nested job at once on its outer job's CPUs under its limit,
caps the jobs naming a resource, keeps jobs of an earlier lock
and a job that locks heavy.lock whole safe, and is also box-heavy. Spec:
spec/domains/box-lock.spec.html, every criterion, one test each. Real flocks
and memory limits under a temporary XDG_STATE_HOME; the lock's CPU count
and the box's memory are faked, never the box's, so a limit is small."""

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
from tests.test_install_keys import install_command
from tests.test_install_stageshow import CloneCase

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "scripts" / "octo-lite-lock"
ALIAS = ROOT / "scripts" / "box-heavy"
WAIT = re.compile(r"flock: getting lock took ([0-9.]+) seconds\n")
USAGE = ("usage: octo-lite-lock [--cores N] [--short] [--cap RESOURCE=N] [--merge] CMD [ARG...]\n"
         "       octo-lite-lock --queue [STATE_HOME]\n")
# A doctor line, as the workbench doctor reads one (annotateanything
# docs/specs/peer-seams.spec.html#row-o13): its status, check, value, budget,
# and fix, which a line but ok holds.
DOCTOR = re.compile(r"(ok|slow|broken|gap) (.+?): (.+?)(?: \(budget ([^()]+)\))?(?:; fix: (.+))?")
# How long a job held its CPUs or waited, as the lock names it.
AGO = r"(?:\d+m )?\d+s"
# The line naming where a waiting job stands, before its wait line.
STANDING = re.compile(r"octo-lite-lock: .*\n")
# That line naming the one other job holding CPUs, its held time in group 2.
HOLDER = re.compile(r"octo-lite-lock: (?:place \d+ in line.*?; )?waiting on CPUs held by (.+) for ((?:\d+m )?\d+s)\n")
# That line naming a job's place in line, then the jobs ahead of it.
PLACE = re.compile(r"octo-lite-lock: place (\d+) in line(?:, behind (.+?))?(?:; waiting .*)?\n")
# That line naming the memory a job waits for, then the memory free.
MEMORY = re.compile(r"octo-lite-lock: place 1 in line; waiting for (\S+ GB) of memory free, (\S+ GB) free\n")
# That line naming the resource a job waits for and how many jobs it fits.
RESOURCE = re.compile(r"octo-lite-lock: waiting for (\S+), which fits (\d+) jobs at once, all running\n")
# The wait line as Command time reads it (scripts/octo-lite-command-time).
TIME_WAIT = re.compile(r"^flock: getting lock took ([0-9.]+) seconds$", re.M)
# The line a job held to no memory limit is told as it starts, naming why.
UNHELD = re.compile(r"octo-lite-lock: the job runs with no memory limit, as the box cannot hold it to one: (\S.*)\n")
# That line where it may be, on a box that cannot hold a job to a limit.
MAYBE_UNHELD = f"(?:{UNHELD.pattern})?"
# The line a job is told as it ends past its limit, naming the limit, then
# each process it ended or why it names none.
REACHED = re.compile(r"octo-lite-lock: the job reached its memory limit, (\S+ GB); it ended (.+)\n")
# What that line says it ended where this user cannot read the kernel's log.
UNNAMED = re.compile(r"its largest process, unnamed as this user cannot read the kernel's log: \S.*")
# A process growing to 0.3 GB, past the 0.2 GB a test holds its job to, that
# first records its command and pid, as the kernel names them, in "$0.grown".
GROW = ("python3 -c 'import os, sys; open(sys.argv[1] + \".grown\", \"w\").write("
        "open(\"/proc/self/comm\").read().strip() + \" \" + str(os.getpid())); b\"x\" * 3 * 10**8' \"$0\"")
BEFORE = "93d480f"  # the lock as octo-lite ran it before merge-path jobs lined up first
MAIN = "1afb010"  # the lock as octo-lite ran it before one-CPU jobs ran beside the rest
# A command run in a scope of its own of the user's service manager: a lock run
# so that ended its own cgroup, as it ends a job's, would end that scope alone.
SCOPED = ["systemd-run", "--user", "--scope", "--quiet", "--"]
SETTLE = 1.2  # seconds a waiting job is given to run if it wrongly would, past its first tries
REAL = os.cpu_count()
# Marks a test of a merge-path job's own priority, which no job started from a
# lower one reaches, as when this suite itself runs by the test-run recipe.
UNNICED = unittest.skipIf(os.getpriority(os.PRIO_PROCESS, 0) > 10, "this run's own CPU priority is below a merge-path job's")
# The lock run on a box of argv[2] CPUs with the free memory in meminfo file
# argv[3], each fake CPU pinned as a real one, CPU i as i modulo the machine's,
# its kernel's log at TEST_KMSG where that is set, and its clock read ahead by
# the seconds the file TEST_CLOCK holds where that is. Where TEST_START is set,
# "SIGNAL PREFIX", a signal lands as the job starts, once Popen returns and
# before the lock knows its job, PREFIX.job getting the job's pid: INT, a
# Ctrl-C, reaches the lock's process group, as at a terminal, once the job says
# it runs in PREFIX.ran; TERM, a stop, the lock alone, as kill sends it, at once.
# Where TEST_GONE is set, "FILE PREFIX", the job's scope goes between the lock's
# open of the scope's FILE and its read or write of it, which so meets the
# kernel's own ENODEV: FILE is opened while the scope surely stands, as the lock
# first reads the scope, and handed over once the scope is gone, PREFIX.gone made.
BOX = """
import os, sys, time
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
spec = spec_from_loader("lock", SourceFileLoader("lock", sys.argv[1]))
lock = module_from_spec(spec)
spec.loader.exec_module(lock)
lock.cpus = lambda: int(sys.argv[2])
lock.MEMINFO = Path(sys.argv[3])
if "TEST_KMSG" in os.environ:
    lock.KMSG = Path(os.environ["TEST_KMSG"])
if "TEST_CLOCK" in os.environ:
    now, ahead = time.time, Path(os.environ["TEST_CLOCK"])
    time.time = lambda: now() + float(ahead.read_text())
if "TEST_START" in os.environ:
    import signal, subprocess, types
    sig, prefix = os.environ["TEST_START"].split(" ", 1)
    def started(*args, **kwargs):
        job = subprocess.Popen(*args, **kwargs)
        Path(prefix + ".job").write_text(str(job.pid))
        while sig == "INT" and not Path(prefix + ".ran").exists():
            time.sleep(0.02)
        os.kill(0 if sig == "INT" else os.getpid(), signal.Signals["SIG" + sig])
        return job
    lock.subprocess = types.SimpleNamespace(**{**vars(subprocess), "Popen": started})  # the job's alone
if "TEST_GONE" in os.environ:
    import contextlib, io
    name, prefix = os.environ["TEST_GONE"].split(" ", 1)
    early = []
    def opened(path, *args, **kwargs):
        folder, _, file = str(path).rpartition("/")
        if file == "memory.events":
            early.append(open(f"{folder}/{name}", "w" if name == "cgroup.kill" else "r"))
        if file != name:
            return open(path, *args, **kwargs)
        with contextlib.suppress(OSError), open(f"{folder}/cgroup.kill", "w") as kill:  # the lock may have ended it
            kill.write("1")
        while os.path.exists(folder):
            time.sleep(0.02)
        Path(prefix + ".gone").touch()
        return early.pop()
    io.open = opened  # as pathlib opens each file
real, pin = os.cpu_count(), os.sched_setaffinity
os.sched_setaffinity = lambda pid, ids: pin(pid, {i % real for i in ids})
sys.exit(lock.main(sys.argv[4:]))
"""
# A heavy job: it records the CPUs it may use, as nproc reads them to size its
# workers, which they are, and the count it is told, says it runs, and runs
# until the test ends it.
RECORD = ('nproc >"$0.cpus"; sed -n "s/^Cpus_allowed_list:\\s*//p" /proc/self/status >"$0.on"; '
          'cat /proc/self/cgroup >"$0.cgroup"; echo "${BOX_HEAVY_CORES-}" >"$0.told"; touch "$0.ran"; echo ran')
# A heavy job that records its nice, then that of a process it starts, the cut
# reading them, each field 19 of its /proc stat.
NICE = 'cut -d" " -f19 /proc/$$/stat /proc/self/stat >"$0.nice"'
UNTIL_END = 'until [ -e "$0.end" ]; do sleep 0.02; done'
JOB = f"{RECORD}; {UNTIL_END}"
# A heavy job that leaves a server running as it ends, until the test ends it.
SERVER = '(until [ -e "$0.end" ]; do sleep 0.02; done) & echo $! >"$0.server"; touch "$0.ran"'
# A heavy job whose test starts a service in a process group and session of its
# own, as annotateanything's fixtures/agent-box.py does, recording its pid, then
# runs until the test ends it.
SERVICE = ('setsid sh -c \'echo $$ >"$0.service"; exec sleep 600\' "$0" & '
           f'until [ -s "$0.service" ]; do sleep 0.02; done; touch "$0.ran"; {UNTIL_END}')
# A heavy job that cleans up on Ctrl-C, taking a while, then exits 5.
TRAP = ('trap \'sleep 1; touch "$0.cleaned"; exit 5\' INT; touch "$0.ran"; '
        'until [ -e "$0.end" ]; do sleep 0.02; done')
# A heavy job holding a worker, which on a stop it ends and waits for, then
# exits 6, as a test runner does; it records its own pid and the worker's, and
# runs until the test ends it.
STOPS = ('sleep 600 & echo "$$ $!" >"$0.pids"; trap \'kill $!; wait $!; exit 6\' TERM; '
         f'touch "$0.ran"; {UNTIL_END}; kill $!')
# A heavy job ending as a test runner does (annotateanything tests/suite.py):
# it adopts what its own processes leave, and once the test ends it, ends
# every child it holds, SIGKILL as a child outliving SIGTERM gets, then exits 3.
ENDS_ITS_OWN = """
import ctypes, os, signal, sys, time
from pathlib import Path
ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
Path(sys.argv[1] + ".pid").write_text(str(os.getpid()))
Path(sys.argv[1] + ".ran").touch()
while not Path(sys.argv[1] + ".end").exists():
    time.sleep(0.02)
for child in Path(f"/proc/self/task/{os.getpid()}/children").read_text().split():
    os.kill(int(child), signal.SIGKILL)
    os.waitpid(int(child), 0)
sys.exit(3)
"""


def chromium() -> str | None:
    """A Chromium on this box, CHROME_PATH's or the one this clone's browser
    driver installs, as CI's does, else None."""
    if path := os.environ.get("CHROME_PATH"):
        return path
    run = subprocess.run(["node", "-e", "console.log(require('playwright-core').chromium.executablePath())"],
                         cwd=ROOT, capture_output=True, text=True)
    return run.stdout.strip() if run.returncode == 0 and Path(run.stdout.strip()).exists() else None


def naming(text: str) -> list[int]:
    """The processes whose command line names text."""
    found = []
    for proc in Path("/proc").iterdir():
        try:
            if proc.name.isdigit() and text.encode() in (proc / "cmdline").read_bytes():
                found.append(int(proc.name))
        except OSError:  # ended as it is read
            pass
    return found


def ctrl_c_default() -> None:
    """In a spawned child: Ctrl-C at its default, as at a terminal, even
    when the test runner ignores it, as one started with & does."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:  # gone, or exiting as it is read
        return False


def seconds(ago: str) -> int:
    """How long the lock says a job held or waited, "3m 07s" or "7s", in seconds (AGO)."""
    minutes, _, rest = ago.rpartition(" ")
    return int(minutes[:-1] or 0) * 60 + int(rest[:-1])


class BoxLockCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.box = self.tmp / "state/octo-lite"
        self.meminfo = self.tmp / "meminfo"
        self.set_free(62)
        # nproc reads OMP_*; a suite run under the lock is no outer job here
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("OMP_") and k != "BOX_HEAVY_CORES"}
        self.env = {**env, "XDG_STATE_HOME": str(self.tmp / "state")}
        self.mark = f"XDG_STATE_HOME={self.tmp / 'state'}"
        self.jobs: dict[str, subprocess.Popen] = {}
        self.servers: list[int] = []
        self.addCleanup(self.stop)

    def set_free(self, gb: float, total: float = 64) -> None:
        """The faked box has gb GB of its total GB of memory free."""
        new = self.tmp / "meminfo.new"
        new.write_text(f"MemTotal: {int(total * 10**9) // 1024} kB\nMemFree: 1024 kB\n"
                       f"MemAvailable: {int(gb * 10**9) // 1024} kB\n")
        new.replace(self.meminfo)

    def clock(self, ahead: float) -> None:
        """The clock each job started from now on reads runs ahead of the
        box's by ahead seconds, from now on (BOX's TEST_CLOCK)."""
        self.env["TEST_CLOCK"] = str(self.tmp / "clock")
        new = self.tmp / "clock.new"
        new.write_text(str(ahead))
        new.replace(self.tmp / "clock")

    def spawn(self, name: str, argv: list[str], **popen) -> subprocess.Popen:
        """Start argv, its stdout and stderr both to name's .out."""
        with open(self.tmp / f"{name}.out", "w") as out:
            self.jobs[name] = subprocess.Popen(argv, stdout=out, stderr=out, env=self.env, **popen)
        return self.jobs[name]

    def lock(self, *argv: str, cpus=16, command=LOCK) -> list[str]:
        """The command line running the lock with argv on a box of cpus CPUs (BOX)."""
        return [sys.executable, "-B", "-c", BOX, str(command), str(cpus), str(self.meminfo), *argv]

    def boxed(self, name: str, *ask: str, cpus=16, job=JOB, command=LOCK) -> list[str]:
        """The command line running heavy job name under the box lock of a box of cpus CPUs."""
        return self.lock(*ask, "sh", "-c", job, str(self.tmp / name), cpus=cpus, command=command)

    def start(self, name: str, *ask: str, cwd: Path | None = None, **box) -> subprocess.Popen:
        """Start heavy job name, in cwd, else in no Git repository."""
        return self.spawn(name, self.boxed(name, *ask, **box), cwd=cwd or self.tmp)

    def earlier(self, commit: str) -> Path:
        """The lock as octo-lite ran it at commit."""
        lock = self.tmp / f"lock-{commit}"
        lock.write_text(subprocess.run(["git", "-C", str(ROOT), "show", f"{commit}:scripts/octo-lite-lock"],
                                       capture_output=True, text=True, check=True).stdout)
        return lock

    def lane(self, name: str) -> Path:
        """A folder a lane's job runs in, as the lock reads it."""
        folder = self.tmp / name
        folder.mkdir()
        return folder.resolve()

    def named(self, name: str, job=JOB) -> str:
        """How a waiting job names heavy job name of command job: on one line."""
        return " ".join(shlex.join(["sh", "-c", job, str(self.tmp / name)]).split())

    def told(self, name: str, count: int = 1, line: re.Pattern = HOLDER) -> list:
        """The first count lines of line name's lock printed, each as its
        groups, by default the job a holder line names and how long that job
        held its CPUs, waiting until it has."""
        lines = lambda: line.findall((self.tmp / f"{name}.out").read_text())
        self.until(lambda: len(lines()) >= count, f"{name} never told {count} lines")
        return lines()[:count]

    def old(self, name: str, job: str = JOB) -> subprocess.Popen:
        """Start heavy job name the old way, locking heavy.lock whole."""
        self.box.mkdir(parents=True, exist_ok=True)
        return self.spawn(name, ["flock", str(self.box / "heavy.lock"), "sh", "-c", job,
                                 str(self.tmp / name)])

    def stop(self) -> None:
        """End every job and wait for its lock to end: a waiting one takes its
        CPUs as others end, and its job ends at once."""
        for name in self.jobs:
            self.end(name)
        for proc in self.jobs.values():
            progress.ended(proc)
        for server in self.servers:
            self.until(lambda: not alive(server), "a server the test ended runs on")

    def until(self, check, state: str) -> None:
        """check() true, while any process of the test, each lock, job, and
        server carrying its state home, makes progress."""
        progress.progressing(self.mark, check, state)

    def end(self, name: str) -> None:
        (self.tmp / f"{name}.end").touch()

    def assert_ended(self, name: str, code: int, why: str = "as its job ended") -> None:
        """name's lock ends with code, else its output, a crash's traceback too, is told."""
        ended = progress.ended(self.jobs[name])
        self.assertEqual(ended, code, f"{why}\n{(self.tmp / f'{name}.out').read_text()}")

    def ran(self, *names: str) -> list[str]:
        return [name for name in names if (self.tmp / f"{name}.ran").exists()]

    def wait_ran(self, *names: str, count: int | None = None) -> None:
        count = len(names) if count is None else count
        self.until(lambda: len(self.ran(*names)) >= count, f"{count} of {names} never ran")

    def wait_on(self, name: str, file: str) -> None:
        """Wait until name's lock holds, or waits for, file of the box lock's,
        as /proc/locks lists it: "1: [-> ]FLOCK ADVISORY WRITE pid dev:inode 0 EOF"."""
        path, pid = self.box / file, str(self.jobs[name].pid)
        self.until(lambda: path.exists() and any(
            field[-4] == pid and field[-3].endswith(f":{path.stat().st_ino}")
            for field in map(str.split, Path("/proc/locks").read_text().splitlines())), f"{name} never reached {file}")

    def assert_waits(self, name: str, file: str = "heavy-line.lock") -> None:
        """name's lock has reached file and its job still does not run."""
        self.wait_on(name, file)
        time.sleep(SETTLE)
        self.assertEqual(self.ran(name), [])

    def assert_wait(self, *names: str, ran: int) -> None:
        """Exactly ran of names run, the rest waiting."""
        self.wait_ran(*names, count=ran)
        time.sleep(SETTLE)
        self.assertEqual(len(self.ran(*names)), ran)

    def waited(self, name: str) -> float:
        """The wait name's lock printed on its own line, after only the lines
        naming where it stood, its job's output after it."""
        self.end(name)
        progress.ended(self.jobs[name])
        out = (self.tmp / f"{name}.out").read_text()
        while STANDING.match(out):
            out = out[STANDING.match(out).end():]
        wait = WAIT.match(out)
        self.assertTrue(wait, out)
        self.assertRegex(out[wait.end():], rf"\A{MAYBE_UNHELD}ran\n\Z")
        return float(wait[1])

    def read(self, name: str, what: str) -> str:
        return (self.tmp / f"{name}.{what}").read_text().strip()

    def cpus(self, name: str) -> int:
        return int(self.read(name, "cpus"))

    def needs(self, real: int) -> None:
        if REAL < real:
            self.skipTest(f"needs {real} real CPUs")

    def commit(self, folder: Path) -> str:
        """A new commit of the Git repository in folder, made one if not yet."""
        git = lambda *args: subprocess.run(
            ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", *args],
            capture_output=True, text=True, check=True).stdout.strip()
        if not (folder / ".git").exists():
            git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "head")
        return git("rev-parse", "HEAD")


class CoresTest(BoxLockCase):
    def test_a_job_waits_for_cpus_held_by_others_and_is_told_its_wait(self):
        # #acceptance-lock-wait: a box of 4 CPUs, two jobs of 2 holding all, 2 asked
        for name in ("one", "two"):
            self.start(name, "--cores", "2", cpus=4)
        self.wait_ran("one", "two")
        self.start("mine", "--cores", "2", cpus=4)
        self.assert_waits("mine")
        self.end("one")
        self.wait_ran("mine")
        self.assertGreater(self.waited("mine"), SETTLE / 2)

    def test_jobs_asking_for_no_more_cpus_than_the_box_has_all_run_at_once(self):
        # #acceptance-lock-many: 16 CPUs, 4 + 4 + 4 + 2 + 1 + 1 asked, none ending
        asks = {"suite0": (), "suite1": (), "suite2": ("--cores", "4"), "build": ("--cores", "2"),
                "install0": ("--cores", "1"), "install1": ("--cores", "1")}
        for name, ask in asks.items():
            self.start(name, *ask)
        self.wait_ran(*asks)

    def test_a_job_waits_until_as_many_cpus_as_it_asks_for_are_free(self):
        # #acceptance-lock-full: 16 CPUs, 14 held, 4 asked
        for name in ("seven0", "seven1"):
            self.start(name, "--cores", "7")
        self.wait_ran("seven0", "seven1")
        self.start("mine")
        self.assert_waits("mine")
        self.end("seven1")
        self.wait_ran("mine")

    def test_the_first_in_line_keeps_cpus_as_they_free_and_runs_before_jobs_behind(self):
        # #acceptance-lock-in-turn: 4 CPUs, held by two jobs of 2; a job of 4
        # first in line, two jobs of 2 behind it
        held = ["held0", "held1"]
        for name in held:  # in turn, so held<i> holds CPUs 2i and 2i + 1
            self.start(name, "--cores", "2", cpus=4)
            self.wait_ran(name)
        self.start("big", "--cores", "4", cpus=4)
        self.wait_on("big", "heavy-line.lock")
        for name in ("small0", "small1"):
            self.start(name, "--cores", "2", cpus=4)
            self.wait_on(name, "heavy-wait.lock")
        for i, name in enumerate(held):
            self.end(name)
            self.wait_on("big", f"heavy-cpu-{2 * i}.lock")
        self.wait_ran("big")
        self.assertEqual(self.ran("small0", "small1"), [])
        self.end("big")
        self.wait_ran("small0", "small1")

    def test_the_first_in_line_waits_for_free_memory_while_another_job_runs(self):
        # #acceptance-lock-memory: 16 CPUs and 64 GB, 4 held, 15 GB free, a
        # job of 4's share 16 GB
        self.start("other")
        self.wait_ran("other")
        self.set_free(15)
        self.start("mine")
        self.assert_waits("mine")
        self.set_free(17)
        self.wait_ran("mine")

    def test_a_job_runs_with_its_share_of_memory_free(self):
        # #acceptance-lock-memory-share: 64 CPUs and 64 GB, 4 held, 5 GB free,
        # a job of 4's share 4 GB, under the 6 GB an earlier lock kept free
        self.start("other", cpus=64)
        self.wait_ran("other")
        self.set_free(5)
        self.start("mine", cpus=64)
        self.wait_ran("mine")

    def test_a_job_runs_with_little_memory_free_when_no_other_heavy_job_runs(self):
        # #acceptance-lock-memory-alone: 2 GB free, never more
        self.set_free(2)
        self.start("mine")
        self.wait_ran("mine")

    def test_a_box_of_fewer_cpus_than_asked_runs_the_job_on_every_cpu(self):
        # #acceptance-lock-small-box: a box of 2 CPUs, 4 asked
        self.needs(2)
        self.start("job", cpus=2)
        self.wait_ran("job")
        self.assertEqual((self.cpus("job"), self.read("job", "told")), (2, "2"))

    def test_a_server_the_job_leaves_holds_no_cpu(self):
        # #acceptance-lock-background: a box of 4 CPUs, all asked
        progress.ended(self.start("first", "--cores", "4", cpus=4, job=SERVER))
        self.servers.append(int(self.read("first", "server")))
        self.start("second", "--cores", "4", cpus=4)
        self.wait_ran("second")
        self.assertTrue(alive(self.servers[0]), "the server still runs")

    def test_a_failed_job_fails_the_command_with_its_own_output(self):
        # #acceptance-lock-result, on this machine's own CPUs and memory
        run = subprocess.run([str(LOCK), "sh", "-c", "echo out; echo err >&2; exit 3"],
                             capture_output=True, text=True, env=self.env, cwd=self.tmp)
        self.assertEqual(run.returncode, 3, run.stderr)
        self.assertEqual(run.stdout, "out\n")
        self.assertRegex(run.stderr, rf"\A{WAIT.pattern}{MAYBE_UNHELD}err\n\Z")

    def test_a_job_run_from_a_deleted_folder_runs_and_ends_as_its_command_did(self):
        # #lock-recipe, on this machine's own CPUs
        folder = self.lane("gone")
        run = subprocess.run(["sh", "-c", 'rmdir "$PWD" && exec "$@"', "sh", str(LOCK), "--cores", "1",
                              "sh", "-c", "echo out; exit 3"],
                             cwd=folder, capture_output=True, text=True, env=self.env)
        self.assertFalse(folder.exists())
        self.assertEqual((run.returncode, run.stdout), (3, "out\n"), run.stderr)
        self.assertRegex(run.stderr, rf"\A{WAIT.pattern}")  # then sh's own getcwd warning

    def test_a_job_sizes_its_workers_to_the_cpus_it_asked_for(self):
        # #acceptance-lock-cores: a box of 16 CPUs, 3 asked
        self.needs(3)
        self.start("job", "--cores", "3")
        self.wait_ran("job")
        self.assertEqual(self.cpus("job"), 3)

    def test_a_job_sizes_its_workers_to_the_count_it_is_told(self):
        # #acceptance-lock-cores-told: a box of 16 CPUs, 6 asked
        self.start("job", "--cores", "6")
        self.wait_ran("job")
        self.assertEqual(self.read("job", "told"), "6")

    def test_a_job_naming_no_number_runs_on_what_a_full_suite_needs(self):
        # #acceptance-lock-default: a box of 16 CPUs, a full suite needing 4
        self.start("job")
        self.wait_ran("job")
        self.assertEqual((self.cpus("job"), self.read("job", "told")), (min(4, REAL), "4"))

    def test_a_heavy_job_inside_a_heavy_job_runs_at_once_on_its_cpus(self):
        # #acceptance-lock-nested: a box of this machine's CPUs, the outer job
        # holding 2, others the rest, the inner job asking for 4
        self.needs(3)
        self.start("others", "--cores", str(REAL - 2), cpus=REAL)
        self.wait_ran("others")
        inner = shlex.join(self.boxed("inner", cpus=REAL))
        self.addCleanup(self.end, "inner")
        self.start("outer", "--cores", "2", cpus=REAL,
                   job=f'{RECORD}; {inner} >"$0.inner.out" 2>&1; {UNTIL_END}')
        self.wait_ran("outer", "inner")
        self.assertEqual((self.cpus("inner"), self.read("inner", "told")), (2, "2"))
        self.assertEqual(self.read("inner", "on"), self.read("outer", "on"))
        self.assertEqual(self.read("inner", "cgroup"), self.read("outer", "cgroup"),
                         "under the outer job's limit (#lock-limit)")

    def test_a_job_what_it_starts_and_a_job_inside_it_run_at_the_lowest_cpu_priority(self):
        # #lock-yield: held to a memory limit, then to none as
        # #acceptance-lock-limit-none, a job and a heavy job inside it, then a
        # heavy job inside an old job, each with a process it starts, at nice 19
        unheld = {k: v for k, v in self.env.items() if k not in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")}
        for held, env in (("held", self.env), ("unheld", unheld)):
            inner = shlex.join(self.boxed(f"{held}-inner", job=NICE))
            run = progress.run(self.boxed(f"{held}-outer", job=f"{NICE} && {inner}"), env=env, cwd=self.tmp)
            self.assertEqual(run.returncode, 0, run.stderr)
        self.old("old", shlex.join(self.boxed("old-inner", job=NICE)))
        self.assert_ended("old", 0)
        jobs = ("held-outer", "held-inner", "unheld-outer", "unheld-inner", "old-inner")
        self.assertEqual({job: self.read(job, "nice").split() for job in jobs},
                         {job: ["19", "19"] for job in jobs})

    @UNNICED
    def test_a_merge_path_job_what_it_starts_and_a_job_inside_it_run_above_every_other_heavy_job(self):
        # #acceptance-lock-merge-share, #lock-nested, #lock-old: a merge-path
        # job and a heavy job inside it, then a merge-path job inside an old
        # job, each with a process it starts, at nice 10; one inside a job not
        # merge-path keeps that job's 19
        for outer, *ask in (("merge", "--merge"), ("other",)):
            inner = shlex.join(self.boxed(f"{outer}-inner", *(() if ask else ("--merge",)), job=NICE))
            run = progress.run(self.boxed(f"{outer}-outer", *ask, job=f"{NICE} && {inner}"), env=self.env, cwd=self.tmp)
            self.assertEqual(run.returncode, 0, run.stderr)
        old = self.old("old", shlex.join(self.boxed("old-inner", "--merge", job=NICE)))
        self.assertEqual(progress.ended(old), 0)
        nices = {"merge-outer": "10", "merge-inner": "10", "old-inner": "10", "other-outer": "19", "other-inner": "19"}
        self.assertEqual({job: self.read(job, "nice").split() for job in nices},
                         {job: [nice, nice] for job, nice in nices.items()})

    def test_a_merge_path_job_started_at_a_lower_priority_keeps_it(self):
        # #lock-merge-share: started at nice 19, which it cannot raise
        run = progress.run(["nice", "-n", "19", *self.boxed("merge", "--merge", job=NICE)], env=self.env, cwd=self.tmp)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.read("merge", "nice").split(), ["19", "19"])


class LimitTest(BoxLockCase):
    def held(self, name: str) -> str:
        """name's output, once its lock ended, on a box that holds jobs to a limit."""
        progress.ended(self.jobs[name])
        return self.holds(name)

    def holds(self, name: str) -> str:
        """name's output so far, on a box that holds jobs to a limit."""
        out = self.read(name, "out") + "\n"
        if unheld := UNHELD.search(out):
            self.skipTest(f"the box cannot hold a job to a limit: {unheld[1]}")
        return out

    def grown(self, name: str) -> str:
        """What the lock says it ended in job name: the process GROW ran as,
        where this user may read the kernel's log, as a box with
        kernel.dmesg_restrict 0 lets it (CI sets it so), else UNNAMED."""
        try:
            os.close(os.open("/dev/kmsg", os.O_RDONLY | os.O_NONBLOCK))
        except OSError:
            return UNNAMED.pattern
        task, pid = self.read(name, "grown").split()
        return re.escape(f"{task} (process {pid})")

    def reached(self, out: str, ended: str) -> None:
        """out tells once the job reached its 0.2 GB limit, ending what ended matches."""
        [(limit, it_ended)] = REACHED.findall(out)
        self.assertEqual(limit, "0.2 GB")
        self.assertRegex(it_ended, rf"\A{ended}\Z")

    def limited(self) -> None:
        """The faked box holds 0.8 GB, 0.7 GB free: a job of 4 on its 16 CPUs
        has a 0.2 GB share, the limit it is held to (#lock-limit)."""
        self.set_free(0.7, total=0.8)

    def test_a_process_past_the_jobs_share_is_ended_the_job_told_and_others_run_on(self):
        # #acceptance-lock-limit: a box of 64 CPUs and 3.2 GB, a job of 4
        # running; the agent's job of 4's share 0.2 GB, 3 GB free
        self.set_free(3, total=3.2)
        self.start("first", "--cores", "4", cpus=64)
        self.wait_ran("first")
        self.start("mine", "--cores", "4", cpus=64, job=f'{GROW}; echo "grew $?"; {RECORD}')
        out = self.held("mine")
        self.assertEqual(self.jobs["mine"].returncode, 0, out)  # as its command ended
        self.assertRegex(out, rf"\ngrew 137\nran\n{REACHED.pattern}\Z")
        self.reached(out, self.grown("mine"))
        self.assertIsNone(self.jobs["first"].poll(), "the first agent's job runs on")

    def test_a_short_job_naming_its_cpus_is_held_to_their_parts_of_memory(self):
        # #acceptance-lock-short-limit: a box of 8 CPUs and 0.8 GB; a short
        # job of 2's share two parts, 0.2 GB, never one CPU's 0.1 GB
        self.set_free(0.7, total=0.8)
        self.start("mine", "--short", "--cores", "2", cpus=8, job=f'{GROW}; echo "grew $?"; {RECORD}')
        out = self.held("mine")
        self.assertEqual(self.jobs["mine"].returncode, 0, out)  # as its command ended
        self.reached(out, self.grown("mine"))

    def test_a_short_job_naming_no_cpus_is_held_to_one_cpus_part_of_memory(self):
        # #acceptance-lock-short-limit-one: a box of 4 CPUs and 0.8 GB; a
        # short job naming no number runs on 4, its share one part, 0.2 GB
        self.set_free(0.7, total=0.8)
        self.start("mine", "--short", cpus=4, job=f'{GROW}; echo "grew $?"; {RECORD}')
        out = self.held("mine")
        self.assertEqual(self.jobs["mine"].returncode, 0, out)  # as its command ended
        self.reached(out, self.grown("mine"))

    def test_a_job_alone_grows_past_the_memory_free_as_it_started_within_its_share(self):
        # #acceptance-lock-limit-free: 16 CPUs and 64 GB, 0.2 GB free, no
        # other job; a job of 4's share 16 GB, the job itself growing to 0.3 GB
        self.set_free(0.2)
        self.start("mine", job=f'{GROW}; echo "grew $?"; {RECORD}')
        out = self.held("mine")
        self.assertEqual(self.jobs["mine"].returncode, 0, out)  # as its command ended
        self.assertRegex(out, rf"\A{WAIT.pattern}grew 0\nran\n\Z")  # no process ended, no limit reached

    def test_a_box_keeping_the_kernels_log_from_its_user_names_no_process_and_says_why(self):
        # #acceptance-lock-limit-unnamed: the lock's kernel's log a path no
        # user reads; the job itself growing past its 0.2 GB share
        self.env["TEST_KMSG"] = str(self.tmp / "kmsg")
        self.limited()
        self.start("mine", job=f"exec {GROW}")
        out = self.held("mine")
        self.assertEqual(self.jobs["mine"].returncode, -signal.SIGKILL, out)  # killed, as its command
        self.reached(out, UNNAMED.pattern)

    def test_a_job_ending_every_child_it_holds_still_ends_as_its_command_did(self):
        # #lock-limit, #lock-recipe: the job growing past its 0.2 GB share,
        # then ending as a test runner does; its lock, slower than the
        # service manager, reads the job's end only once that manager had
        # time to remove a scope left empty
        self.limited()
        lock = self.start("mine", job=f'{GROW}; echo "grew $?"; exec python3 -c {shlex.quote(ENDS_ITS_OWN)} "$0"')
        self.addCleanup(lock.send_signal, signal.SIGCONT)
        self.wait_ran("mine")
        lock.send_signal(signal.SIGSTOP)
        self.end("mine")
        job = int(self.read("mine", "pid"))
        self.until(lambda: not alive(job), "the job never ended")
        time.sleep(SETTLE)
        lock.send_signal(signal.SIGCONT)
        out = self.held("mine")
        self.assertEqual(lock.returncode, 3, out)  # as its command ended
        self.assertRegex(out, rf"\ngrew 137\n{REACHED.pattern}\Z")

    def test_a_scope_gone_as_the_lock_reads_or_ends_it_leaves_the_jobs_own_end(self):
        # #lock-recipe, #lock-close: at each file of the scope the lock opens
        # once the job ended, the scope goes before it reads or writes it
        for file, end, code in (("memory.events", "exit 0", 0), ("cgroup.kill", "exit 3", 3),
                                ("cgroup.events", "kill -KILL $$", -signal.SIGKILL)):
            with self.subTest(file=file):
                self.env["TEST_GONE"] = f"{file} {self.tmp / file}"
                self.start(file, job=end)
                self.held(file)
                self.assert_ended(file, code)
                self.assertTrue((self.tmp / f"{file}.gone").exists(), "the scope went as the lock opened the file")

    def test_a_box_that_cannot_hold_a_limit_runs_the_job_and_says_why(self):
        # #acceptance-lock-limit-none: no user service manager to reach
        env = {k: v for k, v in self.env.items() if k not in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")}
        run = progress.run(self.boxed("job", job=RECORD), env=env, cwd=self.tmp)
        self.assertEqual((run.returncode, run.stdout), (0, "ran\n"), run.stderr)
        self.assertRegex(run.stderr, rf"\A{WAIT.pattern}{UNHELD.pattern}\Z")

    def test_a_job_root_runs_is_held_by_the_system_service_manager(self):
        # #acceptance-lock-limit-root: the lock run as root with no user
        # service manager to reach, as #acceptance-lock-limit-none; the job
        # growing past its 0.2 GB share; root reads the kernel's log
        if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
            self.skipTest("sudo -n fails: the lock cannot run as root")
        self.box.mkdir(parents=True)  # the test's own, so it removes the files root leaves there
        self.limited()
        run = progress.run(["sudo", "-n", "env", "-i", "PATH=/usr/bin:/bin", f"XDG_STATE_HOME={self.tmp / 'state'}",
                            *self.boxed("mine", job=f'{GROW}; echo "grew $?"; {RECORD}')],
                           cwd=self.tmp)
        self.assertEqual((run.returncode, run.stdout), (0, "grew 137\nran\n"), run.stderr)  # as its command ended
        # between the lock's lines, the job's own: sh naming the kill
        self.assertRegex(run.stderr, rf"\A{WAIT.pattern}(?:Killed\n)?{REACHED.pattern}\Z")
        task, pid = self.read("mine", "grown").split()
        self.reached(run.stderr, re.escape(f"{task} (process {pid})"))

    def ends_with_its_lock(self, end: list[str]) -> None:
        """Job mine, under a lock run by a user service as herdr.service runs
        it, ends once systemctl end ends that lock, so it never runs on once
        its CPUs are free (#lock-close); a lock the service starts again runs
        it no more."""
        unit = f"octo-lite-lock-test-{os.getpid()}-{time.monotonic_ns()}.service"
        started = subprocess.run(
            ["systemd-run", "--user", "--quiet", "--collect", "--expand-environment=no", f"--unit={unit}",
             "-p", "KillMode=control-group", "-p", f"StandardOutput=file:{self.tmp / 'mine.out'}",
             f"--working-directory={self.tmp}", "-E", f"XDG_STATE_HOME={self.env['XDG_STATE_HOME']}",
             *self.boxed("mine", job=f'[ -e "$0.pid" ] && exit; echo $$ >"$0.pid"; {JOB}')],
            capture_output=True, text=True)
        if started.returncode:
            self.skipTest(f"no user service manager to run the lock in: {started.stderr.strip()}")
        self.addCleanup(self.end, "mine")
        self.addCleanup(subprocess.run, ["systemctl", "--user", "stop", unit], capture_output=True)
        self.wait_ran("mine")
        self.holds("mine")
        self.assert_ends(int(self.read("mine", "pid")),
                         lambda: subprocess.run(["systemctl", "--user", *end, unit], check=True))

    def assert_ends(self, pid: int, end) -> None:
        """Job pid ends once end() ends its lock."""
        self.servers.append(pid)  # one running on is ended, and waited for, as the test ends
        end()
        self.until(lambda: not alive(pid), "the job runs on past its lock")

    def test_a_job_ends_when_the_unit_running_its_lock_stops(self):
        self.ends_with_its_lock(["stop"])

    def test_a_job_ends_when_the_unit_running_its_lock_restarts(self):
        self.ends_with_its_lock(["restart"])

    def test_a_job_ends_when_its_lock_is_killed(self):
        self.ends_with_its_lock(["kill", "--kill-whom=main", "--signal=KILL"])

    def test_a_job_ends_when_its_locks_process_group_hangs_up(self):
        # #lock-close: an ssh hangup of the group the lock runs in reaches the
        # job's other processes too; the job outlives it, as a server it
        # starts may. A stop is the job's to end on (#lock-stop).
        lock = self.spawn("mine", self.boxed("mine", job=f'trap "" HUP; echo $$ >"$0.pid"; {JOB}'),
                          cwd=self.tmp, start_new_session=True)
        self.wait_ran("mine")
        self.holds("mine")
        self.assert_ends(int(self.read("mine", "pid")), lambda: os.killpg(lock.pid, signal.SIGHUP))

    def stopped(self) -> str:
        """Stop job mine's lock, as kill does by default, while job other of
        the same command runs: every process of mine ends, its lock ends as
        mine did, and other runs on (#lock-stop); mine's output."""
        for name in ("mine", "other"):
            self.start(name, job=STOPS)
        self.wait_ran("mine", "other")
        mine = [int(pid) for pid in self.read("mine", "pids").split()]
        other = [int(pid) for pid in self.read("other", "pids").split()]
        self.jobs["mine"].send_signal(signal.SIGTERM)
        progress.ended(self.jobs["mine"])
        out = self.read("mine", "out") + "\n"
        self.assertEqual(self.jobs["mine"].returncode, 6, out)  # as its job ended
        self.assertEqual([pid for pid in mine if alive(pid)], [], "every process of the job ends")
        self.assertEqual([pid for pid in other if alive(pid)], other, "the other job runs on")
        self.assertIsNone(self.jobs["other"].poll(), "the other job's lock runs on")
        return out

    def test_a_stop_ends_the_job_held_to_a_limit_and_its_lock_as_it_did(self):
        self.stopped()
        self.holds("mine")

    def test_a_stop_ends_the_job_held_to_no_limit_and_its_lock_as_it_did(self):
        # #acceptance-lock-stop: no user service manager to reach, as
        # #acceptance-lock-limit-none
        self.env = {k: v for k, v in self.env.items() if k not in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")}
        self.assertRegex(self.stopped(), UNHELD)

    def test_a_stop_while_the_job_waits_fails_the_command_and_the_job_never_runs(self):
        # #acceptance-lock-stop-waiting: a box of 4 CPUs, all held; the
        # agent's job of 4 waits first in line
        self.start("other", "--cores", "4", cpus=4)
        self.wait_ran("other")
        self.start("mine", "--cores", "4", cpus=4)
        self.assert_waits("mine")
        self.jobs["mine"].send_signal(signal.SIGTERM)
        self.assertNotEqual(progress.ended(self.jobs["mine"]), 0, "the command fails")
        self.end("other")  # the CPUs come free
        self.until(lambda: not progress.tagged(self.mark), "a lock or a job runs on")
        self.assertEqual(self.ran("mine"), [])

    def test_a_job_whose_outputs_reader_is_gone_while_it_waits_never_runs_and_its_command_fails(self):
        # #acceptance-lock-stop-unread: a box of 4 CPUs, all held; the agent's
        # job of 4 waits, its output piped into a reader of its first line
        self.start("other", "--cores", "4", cpus=4)
        self.wait_ran("other")
        with open(self.tmp / "mine.out", "w") as out:
            lock = subprocess.Popen(self.boxed("mine", "--cores", "4", cpus=4), stdout=out, stderr=subprocess.PIPE,
                                    env=self.env, cwd=self.tmp, text=True)
        self.jobs["mine"] = lock
        self.assertRegex(lock.stderr.readline(), HOLDER)  # read while it waits
        lock.stderr.close()
        self.end("other")  # the CPUs come free
        self.assertNotEqual(progress.ended(lock), 0, "the command fails")
        self.assertEqual(self.ran("mine"), [])

    def service(self, name: str) -> int:
        """The service job name's test started, ended as the test ends should it run on."""
        pid = int(self.read(name, "service"))
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        return pid

    def test_a_stopped_job_ends_whole_a_service_its_test_started_included(self):
        # #acceptance-lock-stop-whole
        self.start("mine", job=SERVICE)
        self.wait_ran("mine")
        self.holds("mine")
        service = self.service("mine")
        self.jobs["mine"].send_signal(signal.SIGTERM)
        self.assert_ended("mine", -signal.SIGTERM, "as its job, ended by the stop")
        self.assertFalse(alive(service), "the service ends with the job")

    def test_a_job_cut_at_its_time_limit_ends_whole_a_service_its_test_started_included(self):
        # #acceptance-lock-end-cut: the job's time limit, timeout's, reached as
        # timeout's own timer reaches it, by SIGALRM, never by the clock
        mine = self.tmp / "mine"
        self.spawn("mine", self.lock("timeout", "-k", "10s", "600", "sh", "-c", f'echo $PPID >"$0.timeout"; {SERVICE}',
                                     str(mine)), cwd=self.tmp)
        self.wait_ran("mine")
        self.holds("mine")
        service = self.service("mine")
        os.kill(int(self.read("mine", "timeout")), signal.SIGALRM)
        self.assert_ended("mine", 124, "as its job, cut")
        self.assertFalse(alive(service), "the service ends with the job")

    def test_a_browser_the_job_starts_runs_held_to_its_limit_and_ends_with_it(self):
        # #acceptance-lock-end-browser: Chromium, which asks the service
        # manager over the session bus it is told for a unit of its own
        if not (chrome := chromium()):
            self.skipTest("no Chromium on this box")
        profile = str(self.tmp / "mine.profile")
        self.addCleanup(lambda: [os.kill(pid, signal.SIGKILL) for pid in naming(profile)])  # should one run on
        self.start("mine", job=f'cat /proc/self/cgroup >"$0.cgroup"; {shlex.quote(chrome)} --headless --no-sandbox '
                               f'--remote-debugging-port=0 --user-data-dir="$0.profile" about:blank & '
                               f'touch "$0.ran"; {UNTIL_END}')
        self.wait_ran("mine")
        self.holds("mine")
        port = self.tmp / "mine.profile/DevToolsActivePort"
        progress.progressing(self.jobs["mine"], lambda: port.exists() and port.read_text(), "the browser never listened")
        browser = naming(profile)
        self.assertTrue(browser)
        self.assertEqual({pid: Path(f"/proc/{pid}/cgroup").read_text().strip() for pid in browser},
                         dict.fromkeys(browser, self.read("mine", "cgroup")), "every process in the job's scope")
        self.jobs["mine"].send_signal(signal.SIGTERM)
        progress.ended(self.jobs["mine"])
        self.assertEqual([pid for pid in browser + naming(profile) if alive(pid)], [],
                         "none runs once the command ends")

    def stopped_as_it_starts(self, *scope: str) -> None:
        """Job mine, waiting first in line for the CPUs job other holds, is
        stopped as it starts, once other ends: once its command ends, no process
        of mine runs (#acceptance-lock-stop-start)."""
        self.start("other", "--cores", "4", cpus=4)
        self.wait_ran("other")
        self.env["TEST_START"] = f"TERM {self.tmp / 'mine'}"
        self.spawn("mine", [*scope, *self.boxed("mine", "--cores", "4", cpus=4)], cwd=self.tmp)
        self.wait_on("mine", "heavy-line.lock")
        self.end("other")  # the CPUs come free
        self.assert_ended("mine", -signal.SIGTERM, "as its job, ended by the stop")
        self.assertFalse(alive(int(self.read("mine", "job"))), "no process of the job runs")

    def test_a_stop_as_the_job_starts_leaves_no_process_of_it_held_to_a_limit(self):
        # the lock in a scope of its own: its job ends before reaching its own
        if subprocess.run([*SCOPED, "true"], capture_output=True).returncode:
            self.skipTest("no user service manager to run the lock in")
        self.stopped_as_it_starts(*SCOPED)
        self.holds("mine")

    def test_a_stop_as_the_job_starts_leaves_no_process_of_it_held_to_no_limit(self):
        # no user service manager to reach, as #acceptance-lock-limit-none
        self.env = {k: v for k, v in self.env.items() if k not in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")}
        self.stopped_as_it_starts()


class MergeTest(BoxLockCase):
    def test_a_merge_path_job_runs_before_every_job_waiting(self):
        # #acceptance-lock-merge-first: a box of 4 CPUs, 3 held; a job of 4
        # first in line holding the fourth, a job of 2 behind it
        self.start("held", "--cores", "3", cpus=4)
        self.wait_ran("held")
        self.start("first", "--cores", "4", cpus=4)
        self.wait_on("first", "heavy-cpu-3.lock")
        self.start("behind", "--cores", "2", cpus=4)
        self.wait_on("behind", "heavy-wait.lock")
        self.start("merge", "--merge", "--cores", "4", cpus=4)
        self.wait_on("merge", "heavy-cpu-3.lock")  # the first in line gave it back
        self.end("held")
        self.wait_ran("merge")
        self.assert_wait("first", "behind", ran=0)
        self.end("merge")
        self.wait_ran("first")  # its place kept ahead of the job behind it
        self.assert_wait("behind", ran=0)
        self.end("first")
        self.wait_ran("behind")

    def test_merge_path_jobs_run_in_the_order_they_asked(self):
        # #acceptance-lock-merge-in-turn: 4 CPUs, held by two jobs of 2; a
        # merge-path job of 4 waiting, then a merge-path job of 2
        held = ["held0", "held1"]
        for name in held:  # in turn, so held<i> holds CPUs 2i and 2i + 1
            self.start(name, "--cores", "2", cpus=4)
            self.wait_ran(name)
        self.start("merge0", "--merge", "--cores", "4", cpus=4)
        self.wait_on("merge0", "heavy-line.lock")
        self.start("merge1", "--merge", "--cores", "2", cpus=4)
        self.wait_on("merge1", "heavy-line.lock")
        for i, name in enumerate(held):
            self.end(name)
            self.wait_on("merge0", f"heavy-cpu-{2 * i}.lock")
        self.wait_ran("merge0")
        self.assert_wait("merge1", ran=0)
        self.end("merge0")
        self.wait_ran("merge1")

    def test_a_merge_path_job_waits_for_a_running_job_to_end(self):
        # #acceptance-lock-merge-running: a box of 4 CPUs, all held by a running job
        running = self.start("running", "--cores", "4", cpus=4)
        self.wait_ran("running")
        self.start("merge", "--merge", cpus=4)
        self.assert_waits("merge")
        self.assertIsNone(running.poll(), "the running job still runs")
        self.end("running")
        self.assert_ended("running", 0)
        self.wait_ran("merge")


class HolderTest(BoxLockCase):
    def test_a_waiting_job_is_told_the_job_holding_its_cpus(self):
        # #acceptance-lock-holder: a box of 4 CPUs, all held by a job in
        # another folder, its command holding the wait line on a line of its
        # own, which the line naming it never is (#lock-holder, #time-lock)
        folder, job = self.lane("lane-a"), f"{JOB}\n: '\nflock: getting lock took 9.000000 seconds\n'"
        start = time.monotonic()
        self.start("other", "--cores", "4", cpus=4, job=job, cwd=folder)
        self.wait_ran("other")
        self.start("mine", "--cores", "4", cpus=4)
        [(named, held)] = self.told("mine")
        self.assertEqual(named, f"{self.named('other', job)} in {folder}")
        self.assertRegex(held, r"^\d+s$")
        self.assertLessEqual(1, int(held[:-1]))
        self.assertLessEqual(int(held[:-1]), time.monotonic() - start)
        self.assertEqual(self.ran("mine"), [])
        self.end("other")
        self.wait_ran("mine")
        self.waited("mine")
        self.assertEqual(len(TIME_WAIT.findall((self.tmp / "mine.out").read_text())), 1)

    def test_a_waiting_job_is_told_anew_when_the_jobs_holding_its_cpus_change(self):
        # #acceptance-lock-holder-changes: a box of 4 CPUs, all held; a job of 4
        # first in line, the agent's job behind it
        first, third = self.lane("lane-a"), self.lane("lane-c")
        self.start("first", "--cores", "4", cpus=4, cwd=first)
        self.wait_ran("first")
        self.start("third", "--cores", "4", cpus=4, cwd=third)
        self.wait_on("third", "heavy-line.lock")
        self.start("mine", "--cores", "4", cpus=4)
        self.wait_on("mine", "heavy-wait.lock")
        self.assertEqual(self.told("mine")[0][0], f"{self.named('first')} in {first}")
        self.end("first")
        self.wait_ran("third")
        self.assertEqual(self.told("mine", 2)[1][0], f"{self.named('third')} in {third}")
        self.assertEqual(self.ran("mine"), [])

    def test_a_waiting_job_is_told_again_every_5_minutes_while_nothing_changes(self):
        # #acceptance-lock-holder-again: a box of 4 CPUs, all held by a job in
        # another folder; the agent's job of 4 waits while 5 minutes pass on
        # its clock, run ahead, so nothing else changes
        folder = self.lane("lane-a")
        self.clock(0)
        self.start("other", "--cores", "4", cpus=4, cwd=folder)
        self.wait_ran("other")
        self.start("mine", "--cores", "4", cpus=4)
        [(named, held)] = self.told("mine")
        self.clock(300)
        [_, (again, held_again)] = self.told("mine", 2)
        self.assertEqual((named, again), (f"{self.named('other')} in {folder}",) * 2)
        self.assertGreaterEqual(seconds(held_again) - seconds(held), 300)
        self.assertEqual(self.ran("mine"), [])


class UpdateTest(BoxLockCase):
    def test_jobs_lined_up_before_an_update_and_after_it_all_run_in_turn(self):
        # #acceptance-lock-update: a box of 4 CPUs, 3 held by a job; two
        # jobs of the lock before the update waiting, the first holding the
        # fourth CPU; then a merge-path job and another job of the lock after
        # it. A job after it taking CPUs beside a job before it would split the
        # CPUs between them, neither able to run.
        before = self.earlier(BEFORE)
        self.start("held", "--cores", "3", cpus=4)
        self.wait_ran("held")
        self.start("before0", "--cores", "4", cpus=4, command=before)
        self.wait_on("before0", "heavy-cpu-3.lock")
        self.start("before1", "--cores", "2", cpus=4, command=before)
        self.wait_on("before1", "heavy-line.lock")
        self.start("merge", "--merge", "--cores", "4", cpus=4)
        self.wait_on("merge", "heavy-merge.lock")
        self.start("after", "--cores", "2", cpus=4)
        self.wait_on("after", "heavy-wait.lock")
        self.end("held")
        order = ["before0", "before1", "merge", "after"]
        for at, name in enumerate(order):
            self.wait_ran(name)
            self.assert_wait(*order[at + 1:], ran=0)
            self.end(name)

    def test_jobs_of_an_earlier_lock_run_and_wait_beside_one_cpu_jobs_after_an_update(self):
        # #acceptance-lock-update-running: a box of 4 CPUs; under the lock
        # before one-CPU jobs ran beside the rest, two jobs of 2 run, a job of 4
        # waits first in line and a job of 1 behind it; after the update, a job
        # of 1 and a job of 2
        before = self.earlier(MAIN)
        running = {name: self.start(name, "--cores", "2", cpus=4, command=before) for name in ("run0", "run1")}
        self.wait_ran(*running)
        self.start("first", "--cores", "4", cpus=4, command=before)
        self.wait_on("first", "heavy-line.lock")
        self.start("behind", "--cores", "1", cpus=4, command=before)
        self.wait_on("behind", "heavy-wait.lock")
        self.start("light", "--cores", "1", cpus=4)
        self.wait_ran("light")  # at once, beside the jobs running
        self.start("after", "--cores", "2", cpus=4)
        self.wait_on("after", "heavy-wait.lock")
        for name, proc in running.items():
            self.assertIsNone(proc.poll(), f"{name} still runs")
            self.end(name)
            self.assert_ended(name, 0)
        self.wait_ran("first")
        self.assert_wait("behind", "after", ran=0)
        self.end("first")
        self.wait_ran("behind", "after")

class CapTest(BoxLockCase):
    def test_jobs_naming_a_resource_run_only_as_many_as_it_fits(self):
        # #acceptance-lock-cap: 16 CPUs fit 4 captures, the QA database 2
        names = [f"capture{i}" for i in range(3)]
        for name in names:
            self.start(name, "--cap", "qa-db=2")
        self.assert_wait(*names, ran=2)
        [waiting] = set(names) - set(self.ran(*names))
        self.assertEqual(self.told(waiting, line=RESOURCE), [("qa-db", "2")])  # #lock-holder
        self.assertEqual(HOLDER.findall((self.tmp / f"{waiting}.out").read_text()), [],
                         "waiting on its cap, it waits on no CPU")
        self.end(self.ran(*names)[0])
        self.wait_ran(*names, count=3)

    def test_a_job_naming_no_resource_takes_free_cpus_at_once(self):
        # #acceptance-lock-cap-free: 2 captures run, a third waits, 8 CPUs free
        names = [f"capture{i}" for i in range(3)]
        for name in names:
            self.start(name, "--cap", "qa-db=2")
        self.assert_wait(*names, ran=2)
        self.start("suite")
        self.wait_ran("suite")

    def test_a_repeated_ask_is_refused_and_the_job_never_runs(self):
        # #lock-recipe, #lock-cap: a dropped cap lets more jobs at a resource than it fits
        for ask in (["--cap", "qa-db=1", "--cap", "other=2"], ["--cores", "1", "--cores", "2"],
                    ["--merge", "--merge"], ["--short", "--short"]):
            with self.subTest(ask=ask):
                done = progress.run(self.boxed("job", *ask, job='touch "$0.ran"'), env=self.env)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (64, "", USAGE))
                self.assertEqual(self.ran("job"), [])


class LightTest(BoxLockCase):
    def test_a_one_cpu_job_runs_at_once_beside_a_full_box_and_its_line(self):
        # #acceptance-lock-light: a box of 4 CPUs held by a job of 4, a job of 4 in line
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.start("big", "--cores", "4", cpus=4)
        self.wait_on("big", "heavy-line.lock")
        self.start("mine", "--cores", "1", cpus=4)
        self.wait_ran("mine")
        self.assertEqual((self.cpus("mine"), self.read("mine", "told")), (1, "1"))
        self.assertEqual(self.ran("big"), [])

    def test_a_one_cpu_job_runs_on_a_cpu_no_other_job_holds(self):
        # #acceptance-lock-light-free: a box of 3 CPUs, 2 held
        self.needs(3)
        self.start("held", "--cores", "2", cpus=3)
        self.wait_ran("held")
        self.start("mine", "--cores", "1", cpus=3)
        self.wait_ran("mine")
        self.assertEqual((self.read("held", "on"), self.read("mine", "on")), ("0-1", "2"))

    def test_a_one_cpu_job_waits_while_every_cpu_runs_one(self):
        # #acceptance-lock-light-full: a box of 4 CPUs, each running a job of 1
        ones = [f"one{cpu}" for cpu in range(4)]
        for name in ones:
            self.start(name, "--cores", "1", cpus=4)
        self.wait_ran(*ones)
        self.start("mine", "--cores", "1", cpus=4)
        self.told("mine")  # waiting on the jobs holding the CPUs
        self.assertEqual(self.ran("mine"), [])
        self.end("one2")
        self.wait_ran("mine")

    def test_a_one_cpu_job_waits_for_its_share_of_memory_while_another_job_runs(self):
        # #lock-memory: a box of 4 CPUs and 64 GB held by a job of 4, 2 GB
        # free, a job of 1's share 16 GB; it stands in no line
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.set_free(2)
        self.start("mine", "--cores", "1", cpus=4)
        memory = re.compile(r"octo-lite-lock: waiting for (\S+ GB) of memory free, (\S+ GB) free\n")
        self.assertEqual(self.told("mine", line=memory), [("16.0 GB", "2.0 GB")])
        self.assertEqual(self.ran("mine"), [])
        self.set_free(17)
        self.wait_ran("mine")

    def test_a_job_in_line_runs_while_one_cpu_jobs_still_run(self):
        # #acceptance-lock-light-turn: a box of 4 CPUs held by a job of 4, a job
        # of 4 first in line, then two jobs of 1, the second starting before the
        # first ends
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.start("big", "--cores", "4", cpus=4)
        self.wait_on("big", "heavy-line.lock")
        for name in ("light0", "light1"):
            self.start(name, "--cores", "1", cpus=4)
            self.wait_ran(name)
        self.end("full")
        self.wait_ran("big")
        self.assertEqual([self.jobs[name].poll() for name in ("light0", "light1")], [None, None])

    def test_a_short_job_runs_at_once_on_the_cpus_it_asks_beside_a_full_box_and_its_line(self):
        # #acceptance-lock-short: a box of 16 CPUs held by four jobs of 4, a
        # merge-path job waiting; a short job naming no number asks for 4
        self.needs(4)
        full = [f"full{i}" for i in range(4)]
        for name in full:
            self.start(name)
        self.wait_ran(*full)
        self.start("merge", "--merge")
        self.wait_on("merge", "heavy-line.lock")
        self.start("mine", "--short")
        self.wait_ran("mine")
        self.assertEqual((self.cpus("mine"), self.read("mine", "told")), (4, "4"))
        self.assertEqual(self.ran("merge"), [])

    def test_a_short_job_waits_while_the_box_runs_a_short_job_for_each_cpu(self):
        # #acceptance-lock-short-full: a box of 4 CPUs running four short jobs
        # of 2, started in turn, each on the CPUs the fewest others run on (#lock-light)
        self.needs(4)
        shorts = [f"short{i}" for i in range(4)]
        for name in shorts:
            self.start(name, "--short", "--cores", "2", cpus=4)
            self.wait_ran(name)
        self.assertEqual([self.read(name, "on") for name in shorts], ["0-1", "2-3", "0-1", "2-3"])
        self.start("mine", "--short", "--cores", "2", cpus=4)
        self.told("mine")  # waiting on the short jobs running
        self.assertEqual(self.ran("mine"), [])
        self.end("short2")
        self.wait_ran("mine")

    def test_a_job_in_line_runs_while_short_jobs_still_run(self):
        # #acceptance-lock-short-turn: a box of 4 CPUs held by a job of 4, a job
        # of 4 first in line, then two short jobs of 2, the second starting
        # before the first ends
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.start("big", "--cores", "4", cpus=4)
        self.wait_on("big", "heavy-line.lock")
        for name in ("short0", "short1"):
            self.start(name, "--short", "--cores", "2", cpus=4)
            self.wait_ran(name)
        self.end("full")
        self.wait_ran("big")
        self.assertEqual([self.jobs[name].poll() for name in ("short0", "short1")], [None, None])

    def test_a_short_job_runs_with_one_cpus_share_of_memory_free(self):
        # #acceptance-lock-short-memory: a box of 4 CPUs and 64 GB held by a job
        # of 4, 17 GB free; a short job of 4's share is one CPU's, 16 GB
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.set_free(17)
        self.start("mine", "--short", "--cores", "4", cpus=4)
        self.wait_ran("mine")


class PlaceTest(BoxLockCase):
    def test_a_waiting_job_is_told_its_place_and_each_job_ahead(self):
        # #acceptance-lock-place: a box of 4 CPUs held by a job of 4; a job of 2
        # in line, then a merge-path job of 2, then the agent's job
        first, merge = self.lane("lane-a"), self.lane("lane-b")
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.start("first", "--cores", "2", cpus=4, cwd=first)
        self.wait_on("first", "heavy-line.lock")
        self.start("merge", "--merge", "--cores", "2", cpus=4, cwd=merge)
        self.wait_on("merge", "heavy-line.lock")
        self.start("mine", "--cores", "2", cpus=4)
        self.wait_on("mine", "heavy-wait.lock")
        self.assertEqual(self.told("mine", line=PLACE),
                         [("3", f"{self.named('merge')} in {merge} (merge-path); {self.named('first')} in {first}")])
        self.assertEqual(self.ran("mine"), [])

    def test_a_waiting_job_is_told_its_new_place_when_the_job_ahead_starts(self):
        # #acceptance-lock-place-moves: a box of 4 CPUs held by a job of 4; a
        # job of 2 in line ahead of the agent's job of 4
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.start("ahead", "--cores", "2", cpus=4)
        self.wait_on("ahead", "heavy-line.lock")
        self.start("mine", "--cores", "4", cpus=4)
        self.wait_on("mine", "heavy-wait.lock")
        self.assertEqual(self.told("mine", line=PLACE)[0][0], "2")
        self.end("full")
        self.wait_ran("ahead")
        self.told("mine", line=re.compile(r"octo-lite-lock: place 1 in line; waiting on CPUs held by .*\n"))
        self.assertEqual(self.ran("mine"), [])

    def test_a_job_waiting_for_memory_is_told_how_much_it_needs_and_is_free(self):
        # #acceptance-lock-why-memory: 16 CPUs and 64 GB, 4 held, 15 GB free, a
        # job of 4's share 16 GB
        self.start("other")
        self.wait_ran("other")
        self.set_free(15)
        self.start("mine")
        self.assertEqual(self.told("mine", line=MEMORY), [("16.0 GB", "15.0 GB")])
        self.assertEqual(self.ran("mine"), [])


class HeadTest(BoxLockCase):
    def test_a_job_is_told_the_commit_it_starts_on(self):
        # #acceptance-lock-head
        folder = self.lane("repo")
        head = self.commit(folder)
        progress.ended(self.start("job", cwd=folder, job=RECORD))
        self.assertRegex(self.read("job", "out") + "\n",
                         rf"\A{WAIT.pattern}octo-lite-lock: runs on commit {head}\n{MAYBE_UNHELD}ran\n\Z")

    def test_a_job_is_told_the_commit_it_lined_up_on_when_its_folder_moved(self):
        # #acceptance-lock-head-moved: a box of 4 CPUs held by a job of 4
        folder = self.lane("repo")
        lined = self.commit(folder)
        self.start("other", "--cores", "4", cpus=4)
        self.wait_ran("other")
        self.start("mine", "--cores", "4", cpus=4, cwd=folder, job=RECORD)
        self.assert_waits("mine")
        head = self.commit(folder)
        self.end("other")
        self.assert_ended("mine", 0)
        self.assertRegex(self.read("mine", "out") + "\n",
                         rf"\nocto-lite-lock: runs on commit {head}, lined up on commit {lined}\n{MAYBE_UNHELD}ran\n")


class AliasTest(BoxLockCase):
    def test_box_heavy_waits_as_the_lock_does_then_runs_on_the_cpus_asked(self):
        # #acceptance-lock-alias: a box of 4 CPUs, 2 held, 3 asked
        self.needs(3)
        self.start("other", "--cores", "2", cpus=4)
        self.wait_ran("other")
        self.start("mine", "--cores", "3", cpus=4, command=ALIAS)
        self.assert_waits("mine")
        self.end("other")
        self.wait_ran("mine")
        self.assertEqual((self.cpus("mine"), self.read("mine", "told")), (3, "3"))

    def test_box_heavy_runs_an_install_once_the_job_holding_every_cpu_ends_and_ends_as_it_did(self):
        # #acceptance-lock-alias-install: a box of 4 CPUs, all held; the
        # install, a stand-in for npm ci's run and output, asks no number
        self.start("other", "--cores", "4", cpus=4)
        self.wait_ran("other")
        install = 'touch "$0.ran"; echo "added 3 packages"'
        with open(self.tmp / "mine.out", "w") as err, open(self.tmp / "mine.stdout", "w") as out:
            self.jobs["mine"] = subprocess.Popen(self.boxed("mine", cpus=4, job=install, command=ALIAS),
                                                 stdout=out, stderr=err, env=self.env, cwd=self.tmp)
        self.assert_waits("mine")
        self.end("other")
        self.assert_ended("mine", 0)
        self.assertEqual(self.read("mine", "stdout"), "added 3 packages")
        self.assertRegex(self.read("mine", "out") + "\n", rf"\A(?:{STANDING.pattern})*{WAIT.pattern}{MAYBE_UNHELD}\Z")


class OldWayTest(BoxLockCase):
    def test_an_old_job_waits_until_no_heavy_job_runs(self):
        # #acceptance-lock-old-waits: 16 CPUs, 4 held
        self.start("mine")
        self.wait_ran("mine")
        self.old("old")
        self.assert_waits("old", "heavy.lock")
        self.end("mine")
        self.wait_ran("old")

    def test_a_job_waits_while_an_old_job_holds_the_box(self):
        # #acceptance-lock-old-holds
        self.old("old")
        self.wait_ran("old")
        self.start("mine")
        self.assert_waits("mine", "heavy.lock")
        self.end("old")
        self.wait_ran("mine")
        self.assertGreater(self.waited("mine"), SETTLE / 2)

    def test_a_heavy_job_inside_an_old_job_runs_at_once(self):
        # #acceptance-lock-old-inside: under the lock, then as box-heavy, each
        # on the CPUs it asks for of those the old job runs on
        commands = (LOCK, ALIAS)
        inner = " && ".join(shlex.join(self.boxed(command.name, job=RECORD, command=command))
                            for command in commands)
        self.old("old", inner)
        self.assert_ended("old", 0)
        cpus = min(4, len(os.sched_getaffinity(0)))
        for command in commands:
            with self.subTest(command=command.name):
                self.assertEqual((self.cpus(command.name), self.read(command.name, "told")),
                                 (cpus, str(cpus)))


class QueueTest(BoxLockCase):
    """The queue read as the doctor runs it: with no shell, naming the box's
    state home, in an environment naming none (install.spec.html#install-doctor)."""

    NONE = "ok box lock queue: no job in line (budget 10 min)"

    def queue(self) -> list[str]:
        """The lines the queue read writes, each a doctor line, read as the
        clock stands (clock); it exits 0 saying nothing else."""
        env = {k: v for k, v in self.env.items() if k != "XDG_STATE_HOME"}
        done = progress.run(self.lock("--queue", str(self.tmp / "state")), env=env)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        lines = done.stdout.splitlines()
        for line in lines:
            parts = DOCTOR.fullmatch(line)
            self.assertTrue(parts and (parts[1] == "ok" or parts[5]), f"not a doctor line: {line}")
        return lines

    def job(self, name: str, folder: Path | None = None) -> str:
        """How the read names job name, run in folder, else in no lane's."""
        return re.escape(f"{self.named(name)} in {folder or self.tmp}")

    def assert_lines(self, lines: list[str], patterns: list[str]) -> list[re.Match]:
        """Each of lines matching its pattern whole: their matches."""
        found = [re.fullmatch(pattern, line) for line, pattern in zip(lines, patterns)]
        self.assertTrue(len(lines) == len(patterns) and all(found), "\n".join(lines))
        return found

    def test_the_read_names_the_queue_the_running_job_and_each_job_in_line_in_turn(self):
        # #acceptance-lock-queue: a box of 4 CPUs held by a job of 4; a job of 2
        # in line, then a merge-path job of 2, which goes ahead of it
        full, first, merge = self.lane("lane-a"), self.lane("lane-b"), self.lane("lane-c")
        self.start("full", "--cores", "4", cpus=4, cwd=full)
        self.wait_ran("full")
        self.start("first", "--cores", "2", cpus=4, cwd=first)
        self.wait_on("first", "heavy-line.lock")
        self.start("merge", "--merge", "--cores", "2", cpus=4, cwd=merge)
        self.wait_on("merge", "heavy-line.lock")
        queue, _, _, behind = self.assert_lines(self.queue(), [
            rf"ok box lock queue: 2 jobs in line, 1 merge-path, the longest waiting ({AGO}) \(budget 10 min\)",
            rf"ok box lock job running: {self.job('full', full)}, on 4 CPUs for {AGO}, "
            rf"process {self.jobs['full'].pid}",
            rf"ok box lock job in line: place 1, {self.job('merge', merge)}, merge-path, waiting {AGO}, "
            rf"process {self.jobs['merge'].pid}",
            rf"ok box lock job in line: place 2, {self.job('first', first)}, waiting ({AGO}), "
            rf"process {self.jobs['first'].pid}"])
        self.assertEqual(queue[1], behind[1], "the longest wait is the job that lined up first")
        self.assertEqual(self.ran("first", "merge"), [])

    def test_the_read_names_a_short_job_beside_a_full_box_as_short(self):
        # #acceptance-lock-queue-short: a box of 4 CPUs held by a job of 4, a
        # short job of 2 beside it
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.start("short", "--short", "--cores", "2", cpus=4)
        self.wait_ran("short")
        self.assert_lines(self.queue(), [
            re.escape(self.NONE),
            rf"ok box lock job running: {self.job('full')}, on 4 CPUs for {AGO}, process {self.jobs['full'].pid}",
            rf"ok box lock job running: {self.job('short')}, short, on 2 CPUs for {AGO}, "
            rf"process {self.jobs['short'].pid}"])

    def test_the_queue_line_is_slow_past_the_waits_budget_naming_how_to_stop_a_job(self):
        # #acceptance-lock-queue-slow: a box of 4 CPUs held by a job of 4, a
        # job of 4 in line, read 11 minutes on
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.start("next", "--cores", "4", cpus=4)
        self.wait_on("next", "heavy-line.lock")
        self.clock(660)
        self.assert_lines(self.queue(), [
            r"slow box lock queue: 1 job in line, 0 merge-path, the longest waiting 11m \d\ds \(budget 10 min\); "
            r"fix: stop a job no lane still needs: kill the process its line names, the lock command running it",
            rf"ok box lock job running: {self.job('full')}, on 4 CPUs for 11m \d\ds, process {self.jobs['full'].pid}",
            rf"ok box lock job in line: place 1, {self.job('next')}, waiting 11m \d\ds, process {self.jobs['next'].pid}"])

    def test_the_read_names_a_job_in_a_folder_utf8_cannot_encode(self):
        # #lock-queue-lines: a box of 4 CPUs held by a job of 4; a job of 2 in
        # line in a folder whose name holds a byte UTF-8 cannot encode
        odd = self.lane(os.fsdecode(b"bad\xffdir"))
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.start("odd", "--cores", "2", cpus=4, cwd=odd)
        self.wait_on("odd", "heavy-line.lock")
        shown = Path(str(odd).encode("utf-8", "backslashreplace").decode())
        self.assert_lines(self.queue(), [
            rf"ok box lock queue: 1 job in line, 0 merge-path, the longest waiting {AGO} \(budget 10 min\)",
            rf"ok box lock job running: {self.job('full')}, on 4 CPUs for {AGO}, process {self.jobs['full'].pid}",
            rf"ok box lock job in line: place 1, {self.job('odd', shown)}, waiting {AGO}, "
            rf"process {self.jobs['odd'].pid}"])

    def test_the_read_names_no_job_once_every_job_ended(self):
        # #acceptance-lock-queue-ended: a box of 4 CPUs held by a job of 4, a
        # job of 4 lined up behind it, a short job beside them, all ended, their
        # records left in the lock's files
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.start("next", "--cores", "4", cpus=4)
        self.wait_on("next", "heavy-line.lock")
        self.start("short", "--short", cpus=4)
        self.wait_ran("short")
        self.stop()
        self.assertTrue(all(path.read_text() for path in self.box.glob("heavy-in-line-*.lock")))
        self.assertEqual(self.queue(), [self.NONE])

    def test_the_read_on_a_box_where_no_job_ran_creates_no_file(self):
        # #acceptance-lock-queue-empty: no state directory yet, then one
        # holding octo-lite's onboarding file only
        for onboarded in (False, True):
            with self.subTest(onboarded=onboarded):
                if onboarded:
                    self.box.mkdir(parents=True)
                    (self.box / "onboarding.toml").write_text('status = "done"\n')
                before = sorted(self.tmp.rglob("*"))
                self.assertEqual(self.queue(), [self.NONE])
                self.assertEqual(sorted(self.tmp.rglob("*")), before)

    def test_the_read_moves_no_job_and_leaves_no_file(self):
        # #acceptance-lock-queue-moves-nothing: a box of 4 CPUs held by a job
        # of 4, two jobs of 4 in line
        self.start("full", "--cores", "4", cpus=4)
        self.wait_ran("full")
        self.start("first", "--cores", "4", cpus=4)
        self.wait_on("first", "heavy-line.lock")
        self.start("second", "--cores", "4", cpus=4)
        self.wait_on("second", "heavy-wait.lock")
        files = sorted(self.box.iterdir())
        self.assertEqual(len(self.queue()), 4)
        self.assertEqual(sorted(self.box.iterdir()), files)
        self.end("full")
        self.wait_ran("first")
        self.assert_wait("second", ran=0)


class InstallTest(CloneCase):
    def test_install_again_links_the_lock_under_both_names(self):
        # #acceptance-lock-installed
        for _ in range(2):
            install = self.run_installer()
            self.assertEqual(install.returncode, 0, install.stderr)
        for name in ("octo-lite-lock", "box-heavy"):
            with self.subTest(name=name):
                self.assertEqual(os.path.realpath(self.prefix / ".local/bin" / name),
                                 str(self.clone / "scripts/octo-lite-lock"))

    def test_the_check_names_a_box_heavy_of_the_boxs_own_with_its_fix(self):
        # #acceptance-lock-alias-occupied: install leaves it, the check names it
        # with the one command that moves it aside and installs again
        # (install.spec.html#install-collision, #acceptance-check-lines)
        own = self.prefix / ".local/bin/box-heavy"
        own.parent.mkdir(parents=True)
        own.write_text("#!/bin/sh\n")
        install = self.run_installer()
        self.assertEqual(install.returncode, 0, install.stderr)
        self.assertIn(f"skipped: {own} (occupied by file)", install.stdout)
        self.assertEqual(own.read_text(), "#!/bin/sh\n")
        check = self.run_installer("--check")
        self.assertNotEqual(check.returncode, 0)
        self.assertEqual(check.stderr.splitlines(),
                         [f"bad link: {own} (occupied by file); fix: "
                          + install_command(self.installer, self.prefix, "--move-aside", own)])


class SignalTest(BoxLockCase):
    def test_ctrl_c_is_left_to_the_job(self):
        # #lock-recipe: ends as the job ended, a job cleaning up on Ctrl-C too
        proc = self.spawn("job", [str(LOCK), "sh", "-c", TRAP, str(self.tmp / "job")],
                          start_new_session=True, preexec_fn=ctrl_c_default)
        self.wait_ran("job")
        os.killpg(proc.pid, signal.SIGINT)  # Ctrl-C, to the command's process group
        self.assert_ended("job", 5)
        self.assertTrue((self.tmp / "job.cleaned").exists(), "the job finished its cleanup")
        self.assertNotIn("Traceback", (self.tmp / "job.out").read_text())

    def test_a_script_stops_on_a_job_ended_by_ctrl_c(self):
        # #lock-recipe: ends as the job ended, killed by Ctrl-C too, so bash
        # stops its script as with no wrapper; the job runs until the Ctrl-C
        # ends it, however long that takes to land
        job = f'touch "$0.ran"; {UNTIL_END}'
        script = f'"$0" sh -c {shlex.quote(job)} "$1"; "$0" true; echo second-ran'
        proc = self.spawn("job", ["bash", "-c", script, str(LOCK), str(self.tmp / "job")],
                          start_new_session=True, preexec_fn=ctrl_c_default)
        self.wait_ran("job")
        os.killpg(proc.pid, signal.SIGINT)  # Ctrl-C, to the script's process group
        self.assert_ended("job", -signal.SIGINT)
        self.assertNotIn("second-ran", (self.tmp / "job.out").read_text())

    def test_a_ctrl_c_as_the_job_starts_is_the_jobs_to_end_on(self):
        # #acceptance-lock-ctrl-c-start: a box of 4 CPUs, all held; the Ctrl-C
        # lands once the agent's job runs, before its lock knows it
        self.start("other", "--cores", "4", cpus=4)
        self.wait_ran("other")
        self.env["TEST_START"] = f"INT {self.tmp / 'mine'}"
        lock = self.spawn("mine", self.boxed("mine", "--cores", "4", cpus=4, job=TRAP), cwd=self.tmp,
                          start_new_session=True, preexec_fn=ctrl_c_default)
        self.wait_on("mine", "heavy-line.lock")
        self.end("other")  # the CPUs come free
        out = (progress.ended(lock), self.read("mine", "out"))
        self.assertEqual(out[0], 5, out[1])  # as its job ended
        self.assertTrue((self.tmp / "mine.cleaned").exists(), "the job finished its cleanup")
        self.assertFalse(alive(int(self.read("mine", "job"))), "no process of the job runs")

    def killed_by(self, sig: int) -> None:
        """A job killed by sig, whose disposition no one can set, kills the
        command by it too (#lock-recipe: ends as the job ended)."""
        run = subprocess.run([str(LOCK), "sh", "-c", f"kill -{int(sig)} $$"],
                             capture_output=True, text=True, env=self.env, cwd=self.tmp)
        self.assertEqual(run.returncode, -sig, run.stderr)
        self.assertRegex(run.stderr, rf"\A{WAIT.pattern}{MAYBE_UNHELD}\Z")

    def test_a_job_killed_by_sigkill_kills_the_command_by_it_too(self):
        self.killed_by(signal.SIGKILL)

    def test_a_job_killed_by_signal_32_kills_the_command_by_it_too(self):
        self.killed_by(32)  # which glibc keeps for itself

    def test_a_background_job_still_ignores_ctrl_c(self):
        # #lock-recipe: a script's background job ignores Ctrl-C, as with no wrapper
        job = 'grep "^SigIgn" /proc/$$/status >"$0.ignored"'
        progress.ended(self.spawn("job", ["sh", "-c", '"$0" sh -c "$1" "$2" & wait',
                                          str(LOCK), job, str(self.tmp / "job")]))
        ignored = int((self.tmp / "job.ignored").read_text().split()[1], 16)
        self.assertTrue(ignored & 1 << signal.SIGINT - 1, "the job ignores SIGINT")


if __name__ == "__main__":
    unittest.main()
