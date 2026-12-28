"""octo-lite-archive moves ended sessions' transcripts and closed lanes' notes
to the box's archive, each copy checked, and restores them. Spec:
spec/domains/disk.spec.html#archive, criteria #acceptance-disk-archive-
transcripts, -live, -again, -notes, -notes-left, -notes-open, -notes-back,
-mismatch, -unmounted; the run's half of -stopped and -resume-gone. A fake
home under TMPDIR; the archive a folder on /dev/shm, another filesystem, as a
mount is, or under the home folder, as a mount that is down is."""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

from tests import progress

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "octo-lite-archive"
DAY = 86400
# The run with argv[2] executed first against its module, `archive`.
INDUCED = """
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
spec = spec_from_loader("archive", SourceFileLoader("archive", sys.argv[1]))
archive = module_from_spec(spec)
spec.loader.exec_module(archive)
exec(sys.argv[2])
sys.exit(archive.main(sys.argv[3:]))
"""
# The archive changes each file copied into it.
CHANGES = """
real = archive.copy
def copy(src, dst):
    real(src, dst)
    with open(dst, "ab") as f:
        f.write(b"!")
archive.copy = copy
"""
# A session resumed while the run moves it: Claude appends a turn to each file
# once its copy matched, before the run would remove it.
RESUMED = """
real = archive.place
def place(src, dst):
    placed = real(src, dst)
    with open(src, "a") as f:
        f.write("turn\\n")
    return placed
archive.place = place
"""
# The mount drops once the run checked it twice: at its start and its first file.
DROPS = """
checks = iter([True, True])
archive.mounted = lambda root: next(checks, False)
"""


def size(n: int) -> str:
    """The run's own wording of N bytes."""
    spec = spec_from_loader("archive", SourceFileLoader("archive", str(SCRIPT)))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.size(n)


class ArchiveCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        mount = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(mount.cleanup)
        self.home = Path(tmp.name) / "home"
        self.mount = Path(mount.name)
        self.state = self.home / ".local/state/octo-lite"
        self.state.mkdir(parents=True)
        (self.state / "archive").symlink_to(self.mount)
        self.projects = self.home / ".claude/projects/-home-worktrees-ann1"
        self.env = {**os.environ, "HOME": str(self.home), "XDG_STATE_HOME": str(self.home / ".local/state")}

    def run_archive(self, *args: str, induce: str = "") -> subprocess.CompletedProcess:
        command = [sys.executable, "-c", INDUCED, SCRIPT, induce] if induce else [SCRIPT]
        return progress.run([*command, *args], env=self.env)

    def write(self, path: Path, data: str, days: float) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        at = time.time() - days * DAY
        os.utime(path, (at, at))
        return path

    def session(self, sid: str, days: float) -> dict[Path, str]:
        """A session's transcript file and its folder's files, DAYS old."""
        made = {self.projects / f"{sid}.jsonl": f'{{"type":"user","sessionId":"{sid}"}}\n',
                self.projects / sid / "subagents/agent-1.jsonl": '{"type":"assistant"}\n',
                self.projects / sid / "tool-results/out.txt": "output\n" * 500}
        for path, data in made.items():
            self.write(path, data, days)
        return made

    def notes(self, lanes: Path, lane: str, days: float) -> dict[Path, str]:
        folder = lanes / f"{lane}-notes"
        made = {folder / "reports/findings.html": "<p>report</p>",
                folder / "frames/0001.png": "frame" * 100,
                folder / "plan.md": "plan\n"}
        for path, data in made.items():
            self.write(path, data, days)
        return made

    def archived(self, path: Path) -> Path:
        return self.mount / path.relative_to(self.home)

    def line(self) -> str:
        return (self.state / "archive.log").read_text().splitlines()[-1]

    def assert_on_box(self, made: dict[Path, str]) -> None:
        for path, data in made.items():
            self.assertEqual(data, path.read_text(), path)

    def assert_archived(self, made: dict[Path, str]) -> None:
        for path, data in made.items():
            self.assertFalse(path.exists(), path)
            self.assertEqual(data, self.archived(path).read_text(), path)


class RunTest(ArchiveCase):
    def test_a_parked_sessions_transcript_moves_and_a_recent_one_stays(self) -> None:
        """#acceptance-disk-archive-transcripts"""
        parked = self.session("parked", days=6)
        closed = self.session("closed", days=1)
        room = sum(p.stat().st_blocks * 512 for p in parked)
        ran = self.run_archive()
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assert_archived(parked)
        self.assertFalse((self.projects / "parked").exists())
        self.assert_on_box(closed)
        self.assertFalse(self.archived(self.projects / "closed.jsonl").exists())
        self.assertIn(f"moved the transcripts of 1 session and the notes of 0 lanes, freeing {size(room)}",
                      self.line())

    def test_a_running_claudes_transcript_stays_however_long_idle(self) -> None:
        """#acceptance-disk-archive-live: a record whose process is alive with
        its procStart holds its session, of any kind; one an ended Claude left
        at a pid since reused does not."""
        claude = subprocess.Popen(["sleep", "600"])
        self.addCleanup(claude.wait)
        self.addCleanup(claude.kill)
        start = Path(f"/proc/{claude.pid}/stat").read_text().rpartition(")")[2].split()[19]
        records = self.home / ".claude/sessions"
        records.mkdir(parents=True)
        (records / f"{claude.pid}.json").write_text(json.dumps(
            {"pid": claude.pid, "sessionId": "owner", "procStart": start, "kind": "bg"}))
        (records / f"{os.getpid()}.json").write_text(json.dumps(
            {"pid": os.getpid(), "sessionId": "ended", "procStart": "1", "kind": "interactive"}))
        owner = self.session("owner", days=8)
        ended = self.session("ended", days=8)
        ran = self.run_archive()
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assert_on_box(owner)
        self.assertFalse(self.archived(self.projects / "owner.jsonl").exists())
        self.assert_archived(ended)

    def test_a_session_resumed_and_parked_again_moves_whole(self) -> None:
        """#acceptance-disk-archive-again"""
        made = self.session("worker", days=6)
        self.run_archive()
        restored = self.run_archive("--restore", "worker")
        self.assertEqual(0, restored.returncode, restored.stderr)
        transcript = self.projects / "worker.jsonl"
        turn = '{"type":"assistant","after":"resume"}\n'
        made[transcript] += turn
        made[self.projects / "worker/subagents/agent-2.jsonl"] = '{"type":"assistant"}\n'
        for path, data in made.items():
            self.write(path, data, days=6)
        ran = self.run_archive()
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assert_archived(made)

    def test_a_folder_whose_file_already_left_moves(self) -> None:
        """#acceptance-disk-archive-stopped, the run's half: a run stopped
        after it moved a session's file left its folder on the box."""
        made = self.session("worker", days=6)
        transcript = self.projects / "worker.jsonl"
        self.write(self.archived(transcript), made[transcript], days=6)
        transcript.unlink()
        ran = self.run_archive()
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assert_archived(made)
        self.assertFalse((self.projects / "worker").exists())

    def test_a_closed_lanes_notes_move_but_their_reports(self) -> None:
        """#acceptance-disk-archive-notes"""
        made = self.notes(self.state / "lanes/archive", "ann1", days=6)
        report = self.state / "lanes/archive/ann1-notes/reports/findings.html"
        ran = self.run_archive()
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assertEqual(made.pop(report), report.read_text())
        self.assertFalse(self.archived(report).exists())
        self.assert_archived(made)
        self.assertIn("the notes of 1 lane", self.line())

    def test_notes_a_close_left_beside_the_open_records_finish_that_close(self) -> None:
        """#acceptance-disk-archive-notes-left, in a named session's lanes
        directory, which the run reads as it reads every session's."""
        lanes = self.state / "sessions/fleet/lanes"
        self.write(lanes / "archive/ann2.toml", 'issue = "ANN-2"\n', days=6)
        made = self.notes(lanes, "ann2", days=6)
        ran = self.run_archive()
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assertFalse((lanes / "ann2-notes").exists())
        shelved = {lanes / "archive" / p.relative_to(lanes): data for p, data in made.items()}
        report = lanes / "archive/ann2-notes/reports/findings.html"
        self.assertEqual(shelved.pop(report), report.read_text())
        self.assert_archived(shelved)

    def test_an_open_lanes_notes_stay_however_long_untouched(self) -> None:
        """#acceptance-disk-archive-notes-open"""
        lanes = self.state / "lanes"
        self.write(lanes / "ann3.toml", 'issue = "ANN-3"\n', days=1)
        made = self.notes(lanes, "ann3", days=30)
        ran = self.run_archive()
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assert_on_box(made)
        self.assertEqual([], list(self.mount.iterdir()))

    def test_a_copy_that_does_not_match_leaves_the_file_on_the_box(self) -> None:
        """#acceptance-disk-archive-mismatch"""
        made = self.session("worker", days=6)
        ran = self.run_archive(induce=CHANGES)
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assert_on_box(made)
        transcript = self.projects / "worker.jsonl"
        self.assertFalse(self.archived(transcript).exists())
        self.assertIn(f"kept {transcript}: its copy did not match", self.line())

    def test_a_session_resumed_while_it_moves_stays_on_the_box(self) -> None:
        """#archive-transcripts, #archive-check: a file written after the run
        checked it stays, its session's folder too."""
        made = self.session("worker", days=6)
        transcript = self.projects / "worker.jsonl"
        ran = self.run_archive(induce=RESUMED)
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assertTrue(transcript.is_file())
        made.pop(transcript)
        self.assert_on_box(made)
        self.assertIn(f"kept {transcript}: it changed while it moved", self.line())

    def test_an_archive_not_mounted_takes_nothing(self) -> None:
        """#acceptance-disk-archive-unmounted: its mount point a plain folder
        on the box's own disk, said so with nothing to move too; a restore
        says so too."""
        point = self.home / "mnt/bucket"
        point.mkdir(parents=True)
        (self.state / "archive").unlink()
        (self.state / "archive").symlink_to(point)
        ran = self.run_archive()
        self.assertNotEqual(0, ran.returncode)
        self.assertIn(f"the archive at {point} is not mounted", self.line())
        made = self.session("worker", days=6)
        made |= self.notes(self.state / "lanes/archive", "ann1", days=6)
        ran = self.run_archive()
        self.assertNotEqual(0, ran.returncode)
        self.assert_on_box(made)
        self.assertEqual([], list(point.iterdir()))
        self.assertIn(f"the archive at {point} is not mounted", self.line())
        restored = self.run_archive("--restore", "gone")
        self.assertNotEqual(0, restored.returncode)
        self.assertIn(f"the archive at {point} is not mounted", restored.stderr)

    def test_a_mount_that_drops_partway_stops_the_run(self) -> None:
        """#archive-mounted"""
        first = self.write(self.projects / "a.jsonl", "a\n", days=6)
        second = self.write(self.projects / "b.jsonl", "b\n", days=6)
        ran = self.run_archive(induce=DROPS)
        self.assertNotEqual(0, ran.returncode)
        self.assert_archived({first: "a\n"})
        self.assertEqual("b\n", second.read_text())
        self.assertFalse(self.archived(second).exists())
        self.assertIn("the transcripts of 1 session", self.line())
        self.assertIn("is not mounted", self.line())

    def test_a_box_without_the_link_keeps_every_file(self) -> None:
        """#archive-folder"""
        (self.state / "archive").unlink()
        made = self.session("worker", days=6)
        made |= self.notes(self.state / "lanes", "ann1", days=6)
        ran = self.run_archive()
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assert_on_box(made)
        self.assertIn("no archive is set", self.line())

    def test_one_run_at_a_time(self) -> None:
        """Two runs at once never both move a file: a run waits while another holds the log."""
        made = self.session("worker", days=6)
        with open(self.state / "archive.log", "a") as log:
            fcntl.flock(log.fileno(), fcntl.LOCK_EX)
            waiting = subprocess.Popen([SCRIPT], env=self.env)
            self.addCleanup(waiting.kill)
            # /proc/locks lists a process waiting on a lock as "1: -> FLOCK ADVISORY WRITE pid ..."
            blocked = rf"^\d+: -> FLOCK .* {waiting.pid} "
            progress.progressing(waiting, lambda: re.search(blocked, Path("/proc/locks").read_text(), re.M),
                                 "the run never waited on the log")
            self.assert_on_box(made)
        self.assertEqual(0, progress.ended(waiting))
        self.assert_archived(made)


class RestoreTest(ArchiveCase):
    def test_a_closed_lanes_notes_come_back_at_their_path(self) -> None:
        """#acceptance-disk-archive-notes-back"""
        made = self.notes(self.state / "lanes/archive", "ann1", days=6)
        self.run_archive()
        restored = self.run_archive("--restore", str(self.state / "lanes/archive/ann1-notes"))
        self.assertEqual(0, restored.returncode, restored.stderr)
        self.assert_on_box(made)

    def test_a_session_a_stopped_run_left_in_both_places_comes_back_whole(self) -> None:
        """#acceptance-disk-archive-stopped, the restore's half: what the box
        still holds stays as it is."""
        made = self.session("worker", days=6)
        self.run_archive()
        kept = self.projects / "worker/tool-results/out.txt"
        self.write(kept, "newer\n", days=0)
        made[kept] = "newer\n"
        restored = self.run_archive("--restore", "worker")
        self.assertEqual(0, restored.returncode, restored.stderr)
        self.assert_on_box(made)
        self.assertLess(time.time() - (self.projects / "worker.jsonl").stat().st_mtime, DAY)

    def test_a_session_or_path_in_neither_place_is_named(self) -> None:
        """#acceptance-disk-archive-resume-gone, the restore's half; a path
        outside the home folder, which the archive never mirrors, too."""
        for gone in ("0f4c-gone", str(self.home.parent / "nothing")):
            with self.subTest(gone=gone):
                restored = self.run_archive("--restore", gone)
                self.assertNotEqual(0, restored.returncode)
                self.assertIn(f"{gone} is neither on the box nor in the archive", restored.stderr)


if __name__ == "__main__":
    unittest.main()
