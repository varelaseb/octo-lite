"""The box side of Aside's rails (spec/domains/aside.spec.html): the route a box
sends Aside a job or a message through, the door Aside sends the box a message
through, the check of a decision Aside signed, and the install that sets them
up, checks them, and undoes them (spec/domains/install.spec.html#install-aside
to #install-aside-keep). Aside is tests/floor-bin/aside and herdr-say a stub:
no test reaches Aside, the human's Mac, a real ~/.ssh, or a Herdr pane."""

from __future__ import annotations

import contextlib
import json
import os
import pty
import pwd
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import tomllib
import unittest
import uuid
from pathlib import Path

from tests import progress
from tests.test_install_keys import (DOOR_KEY, INSTALLER, OFFLINE, door_line, give_aside, give_keys,
                                     install_command, problems)

ROOT = Path(__file__).resolve().parents[1]
ROUTE = ROOT / "scripts/octo-lite-aside-route"
DOOR = ROOT / "scripts/octo-lite-aside-door"
CHECK = ROOT / "scripts/octo-lite-decision-check"
# The human's own key, already in the box's authorized keys: kept byte for byte.
HUMAN = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGh1bWFuLW93bi1rZXktb24tdGhlLWJveC14eHh4eHg human@mac\n"
ASIDE_VARIABLES = ("ASIDE_STUB", "ASIDE_EMAIL", "ASIDE_DOOR", "XDG_STATE_HOME", "HERDR_SESSION", "HERDR_PANE_ID",
                   "HERDR_SOCKET_PATH", "OCTO_LITE_OPERATING_MODEL", "OCTO_LITE_OPERATING_MODEL_HANDED")
RULES = (ROOT / "agents/parts/aside.md").read_text().strip()
NONE = "This box names no browser agent entries."


def key_pair(tmp: Path, name: str) -> Path:
    """A door key of a test's own, TMP/NAME and its .pub."""
    key = tmp / name
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(key)], check=True)
    return key


def signed(tmp: Path, line: str, key: Path) -> str:
    """LINE and Aside's signature of it, as Aside signs it: the line and one
    newline, with its door key, in octo-lite's namespace."""
    file = tmp / "decision.txt"
    file.write_text(line + "\n")
    Path(f"{file}.sig").unlink(missing_ok=True)
    subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(key), "-n", "octo-lite-decision", str(file)],
                   check=True, capture_output=True)
    return f"{line}\n{Path(f'{file}.sig').read_text()}"


class StubCase(unittest.TestCase):
    """A temp folder with Aside's stub state, ASIDE_STUB, beside it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.stub = self.tmp / "aside"
        self.stub.mkdir()
        self.env = {k: v for k, v in os.environ.items() if k not in ASIDE_VARIABLES}
        self.env.update(PATH=OFFLINE, ASIDE_STUB=str(self.stub))

    def stub_file(self, name: str, text: str) -> None:
        (self.stub / name).write_text(text)

    def tasks(self) -> list[str]:
        """Each task Aside was given, in order."""
        tasks = self.stub / "tasks"
        return [(tasks / str(n)).read_text() for n in range(1, len(list(tasks.glob("*"))) // 2 + 1)] \
            if tasks.exists() else []


class RouteTest(StubCase):
    """spec/domains/aside.spec.html#aside-route."""

    def setUp(self) -> None:
        super().setUp()
        state = self.tmp / "state"
        (state / "octo-lite").mkdir(parents=True)
        (state / "octo-lite/onboarding.toml").write_text(
            'status = "done"\n\n[aside]\nhost = "stub-mac"\ndoor = "agent@box.example"\n')
        self.env["XDG_STATE_HOME"] = str(state)
        self.state = state / "octo-lite"
        self.script = ROUTE

    def route(self, message: str, *args: str) -> subprocess.CompletedProcess:
        p = self.started_route(*args, message=message)
        out, err = self.ended(p)
        return subprocess.CompletedProcess(p.args, p.returncode, out, err)

    def in_herdr(self, pane: str, name: str, session: str | None = None) -> None:
        """The route runs in Herdr pane PANE of SESSION, the default one when
        None, whose agent Herdr names NAME."""
        bin = self.tmp / "herdr-bin"
        bin.mkdir(exist_ok=True)
        agent = json.dumps({"result": {"agent": {"name": name, "pane_id": pane}}})
        (bin / "herdr").write_text(f"""#!/bin/sh
[ "$*" = "agent get {pane}" ] && [ "${{HERDR_SESSION:-default}}" = "{session or 'default'}" ] || exit 1
echo '{agent}'
""")
        (bin / "herdr").chmod(0o755)
        self.env.update(PATH=f"{bin}:{OFFLINE}", HERDR_PANE_ID=pane)
        if session:
            self.env["HERDR_SESSION"] = session

    def lane(self, name: str, owner: str, session: str | None = None) -> None:
        """A lane record in SESSION's state whose owner is the pane OWNER."""
        lanes = self.state / (f"sessions/{session}/lanes" if session else "lanes")
        lanes.mkdir(parents=True, exist_ok=True)
        (lanes / f"{name}.toml").write_text(f'owner = "{owner}"\nissue = "ANN-9"\n')

    def test_a_step_aside_takes_prints_its_report_and_exits_zero(self) -> None:
        # #acceptance-aside-job; the route prints the session once the task starts
        self.stub_file("answer", "Added the fixture `staging-db` on the dashboard.\n\n**Done.**")
        r = self.route("Add the fixture staging-db on the vendor dashboard.")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "Added the fixture `staging-db` on the dashboard.\n\n**Done.**\n")
        self.assertEqual(r.stderr, "aside session ses_stub1\n")

    def test_a_step_aside_cannot_take_prints_why_and_exits_non_zero(self) -> None:
        # #acceptance-aside-job-not-done; an answer with no verdict is not done either
        for answer in ("The dashboard asks for a sign-in code.\nNot done: it needs the human's sign-in code",
                       "I looked at the dashboard."):
            with self.subTest(answer):
                self.stub_file("answer", answer)
                r = self.route("Add the fixture staging-db on the vendor dashboard.")
                self.assertEqual((r.returncode, r.stdout), (1, answer + "\n"))

    def test_the_task_names_its_sender_its_lane_the_box_and_the_door_to_it(self) -> None:
        # #acceptance-aside-job-names-box, #aside-route-names: a lane owner of
        # a named Herdr session, named as the door takes it; the door
        # instruction offers the door key only (IdentitiesOnly), never the
        # human's own key, which reaches the box unrestricted
        self.in_herdr("wL:p2", "ann9-label", session="second")
        self.lane("ann9-label", "wL:p2", session="second")
        self.lane("ann8-other", "wL:p5", session="second")
        self.lane("ann7-default", "wL:p2")  # the default session's, whose ids repeat
        self.route("Add the fixture staging-db.")
        [task] = self.tasks()
        box = socket.gethostname()
        door = "ssh -i ~/.ssh/octo-lite-door -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new agent@box.example"
        before, message, footer = task.split("\n---\n")
        header = before.split("\n\n")[0]
        message = message.strip()
        self.assertRegex(header.splitlines()[0], rf"^From the box {re.escape(box)} \(agent@box\.example\), through"
                                                 r" octo-lite's Aside route, at \d{4}-\d\d-\d\d \d\d:\d\d UTC\.$")
        self.assertEqual(header.splitlines()[1:], [
            "Sent by the Herdr agent second/ann9-label, owner of the lane ann9-label.",
            "Answer it with this task's answer, a question included, and never send the human what is its to"
            " answer. Once this task has ended, send it anything through the box's door: run"
            f" `{door} second/ann9-label` with your message on its standard input; exit 0 means it landed,"
            " anything else says why not."])
        self.assertEqual(message, "Add the fixture staging-db.")
        self.assertIn(f"run `{door}` with your message on its standard input: the door hands it to the box's"
                      " fleet operator", footer)
        self.assertIn("ssh-keygen -Y sign -f ~/.ssh/octo-lite-door -n octo-lite-decision", footer)
        self.assertTrue(footer.endswith("`Question: <your question>` when you need a fact only its sender has,"
                                        " whose answer goes on with this task, else `Not done: <why>`."))
        args = json.loads((self.stub / "tasks/1.args").read_text())
        self.assertEqual(args[:5], ["exec", "--host", "stub-mac", "--title", f"{box}: Add the fixture staging-db."[:48]])

    def test_the_fleet_operator_has_no_lane_and_an_agent_outside_herdr_no_name(self) -> None:
        # #aside-route-names: the default session's fleet operator owns no
        # lane; an agent outside Herdr is answered through the door naming none
        self.in_herdr("w1:p1", "ops-1")
        self.lane("ann9-label", "w1:p2")
        self.route("Add the fixture staging-db.")
        del self.env["HERDR_PANE_ID"]
        self.route("Add the fixture staging-db.")
        operator, outside = [task.split("\n\n")[0].splitlines()[1:] for task in self.tasks()]
        self.assertEqual(operator[0], "Sent by the Herdr agent default/ops-1, in no lane.")
        self.assertIn("StrictHostKeyChecking=accept-new agent@box.example default/ops-1` with your message", operator[1])
        self.assertEqual(outside[0], "Sent by an agent outside Herdr, whose messages the box's fleet operator takes.")
        self.assertIn("StrictHostKeyChecking=accept-new agent@box.example` with your message", outside[1])

    def model(self, text: str) -> None:
        """The sender was handed an operating model holding TEXT."""
        model = self.tmp / "AGENTS.md"
        model.write_text(text)
        self.env["OCTO_LITE_OPERATING_MODEL"] = str(model)

    def test_the_task_opens_with_the_rules_then_the_entries_then_the_message(self) -> None:
        # #acceptance-aside-rules-open, #aside-route-names, #aside-rules-entries:
        # the part, then the model's Browser agent section through the next
        # heading of its level or above, ahead of the message
        entries = ("## Browser agent\n\nTest identity dev@example.com on staging.example.com, 1Password"
                   ' ("use 1Password for dev@", 2026-12-09).\n\n### Hosts\n\nstaging.example.com is staging.')
        self.model(f"# Operating model\n\n## Sources\n\nLinear.\n\n{entries}\n\n## Runtime\n\nNot Aside's.\n")
        self.route("Add the fixture staging-db.")
        [task] = self.tasks()
        header = task.split("\n\n")[0]
        self.assertTrue(task.startswith(f"{header}\n\n{RULES}\n\n{entries}\n\n---\nAdd the fixture staging-db.\n\n"),
                        task)
        self.assertNotIn("Linear.", task)
        self.assertNotIn("Not Aside's.", task)

    def test_a_fenced_hash_line_in_the_section_is_no_heading(self) -> None:
        # #aside-rules-entries: a `#` line inside a ``` fence, such as a shell
        # comment, ends nothing; the section runs to the next heading
        entries = ("## Browser agent\n\n```sh\n# staging admin\nopen https://staging.example.com/admin\n```\n\n"
                   "production.example.com is never signed in to.")
        self.model(f"# Operating model\n\n{entries}\n\n## Runtime\n\nNot Aside's.\n")
        self.route("Add the fixture staging-db.")
        [task] = self.tasks()
        header = task.split("\n\n")[0]
        self.assertTrue(task.startswith(f"{header}\n\n{RULES}\n\n{entries}\n\n---\nAdd the fixture staging-db.\n\n"),
                        task)
        self.assertNotIn("Not Aside's.", task)

    def test_no_model_or_no_section_names_no_entries(self) -> None:
        # #aside-rules-entries: no model handed, its file gone, or a model
        # with no Browser agent section
        self.route("Add the fixture staging-db.")
        self.env["OCTO_LITE_OPERATING_MODEL"] = str(self.tmp / "gone.md")
        self.route("Add the fixture staging-db.")
        self.model("# Operating model\n\n## Browser agents elsewhere\n\nNone here.\n\n## Runtime\n\nNot Aside's.\n")
        self.route("Add the fixture staging-db.")
        for task in self.tasks():
            header = task.split("\n\n")[0]
            self.assertTrue(task.startswith(f"{header}\n\n{RULES}\n\n{NONE}\n\n---\nAdd the fixture staging-db.\n\n"),
                            task)

    def test_the_entries_are_read_as_main_holds_them(self) -> None:
        # herdr-transport.spec.html#roles-operating-model: the model is a file
        # of a checkout behind main as last fetched
        self.model("## Browser agent\n\nOld host.\n")
        git = lambda *args: subprocess.run(["git", "-C", str(self.tmp), *args], check=True, capture_output=True,
                                           env={**self.env, **{f"GIT_{who}_{what}": "t@t" for who in ("AUTHOR", "COMMITTER")
                                                               for what in ("NAME", "EMAIL")}})
        git("init", "-q", "-b", "main")
        git("add", "AGENTS.md")
        git("commit", "-qm", "old")
        git("checkout", "-q", "-b", "now")
        self.model("## Browser agent\n\nHost now.\n")
        git("commit", "-qam", "now")
        git("update-ref", "refs/remotes/origin/main", "now")
        git("checkout", "-q", "main")
        self.route("Add the fixture staging-db.")
        [task] = self.tasks()
        self.assertIn("Host now.", task)
        self.assertNotIn("Old host.", task)

    def test_an_answer_carries_neither_rules_nor_entries(self) -> None:
        # #aside-route-names: an answer that continues a task carries neither again
        self.model("# Operating model\n\n## Browser agent\n\nTest identity dev@example.com.\n")
        self.stub_file("answer.1", "Question: which region is staging-db for?")
        self.route("Add the fixture staging-db.")
        r = self.route("eu-west.", "--answer", "ses_stub1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        task, answer = self.tasks()
        self.assertIn(f"{RULES}\n\n## Browser agent\n\nTest identity dev@example.com.\n\n---\n", task)
        self.assertTrue(answer.startswith("Its sender answers your question"), answer)
        self.assertNotIn(RULES.splitlines()[0], answer)
        self.assertNotIn("Browser agent", answer)
        self.assertNotIn("dev@example.com", answer)

    def test_a_question_prints_how_to_answer_and_the_answer_continues_its_task(self) -> None:
        # #acceptance-aside-question, #acceptance-aside-continue,
        # #aside-route-question: the report's own command answers it, and the
        # task goes on in the same session until its verdict
        self.in_herdr("wL:p2", "ann9-label")
        self.stub_file("answer.1", "The vendor asks for a region.\n**Question:** which region is staging-db for?")
        self.stub_file("answer.2", "Added staging-db in eu-west.\nDone")
        r = self.route("Add the fixture staging-db on the vendor dashboard.")
        self.assertEqual(r.returncode, 1, r.stderr)
        asked = "The vendor asks for a region.\n**Question:** which region is staging-db for?\n\n"
        self.assertTrue(r.stdout.startswith(asked), r.stdout)
        self.assertEqual(r.stdout[len(asked):],
                         f"To answer Aside's question, write your answer to <answer file>, then run `{ROUTE}"
                         " --answer ses_stub1 < <answer file>`: Aside goes on with this same task, and the route"
                         " prints its report as for a job.\n")
        command = shlex.split(re.search(r"run `(.+) < <answer file>`", r.stdout)[1])
        r = progress.run(command, input="eu-west, the team's region.\n", env=self.env)
        self.assertEqual((r.returncode, r.stdout, r.stderr),
                         (0, "Added staging-db in eu-west.\nDone\n", "aside session ses_stub1\n"))
        answer = self.tasks()[1]
        self.assertTrue(answer.startswith("default/ann9-label answers your question, through octo-lite's Aside"
                                          " route:\n\neu-west, the team's region.\n\n---\nEnd your answer"), answer)
        args = json.loads((self.stub / "tasks/2.args").read_text())
        self.assertEqual(args[:6], ["session", "resume", "ses_stub1", "--host", "stub-mac", "--timeout"])
        # an answer to a task Aside does not have is Aside's refusal
        r = self.route("eu-west.", "--answer", "ses_gone")
        self.assertEqual((r.returncode, r.stdout), (1, "Error: Session ses_gone not found.\n"))

    def test_a_mac_asleep_holds_the_message_until_it_wakes(self) -> None:
        # #acceptance-aside-asleep, #aside-route-asleep: offline for three looks,
        # then the task starts and the route prints its report
        self.stub_file("offline", "3")
        r = self.route("Add the fixture staging-db.", "--bound", "20")
        self.assertEqual((r.returncode, r.stdout), (0, "Done\n"), r.stderr)
        self.assertEqual((self.stub / "offline").read_text(), "0")
        self.assertEqual(len(self.tasks()), 1)

    def test_a_mac_asleep_past_the_bound_is_not_reached_and_nothing_is_sent(self) -> None:
        # #acceptance-aside-unreached
        self.stub_file("offline", "1000")
        r = self.route("Add the fixture staging-db.", "--bound", "1")
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("Aside could not be reached: its Mac stub-mac stayed offline"), r.stdout)
        self.assertEqual(self.tasks(), [])

    def test_a_task_its_exec_lost_is_watched_until_it_ends(self) -> None:
        # #aside-route-asleep: the Mac's sleep breaks the exec off; the route
        # watches the session until it ends, then reports
        self.stub_file("broken", "3")
        self.stub_file("answer", "Added it.\nDone")
        r = self.route("Add the fixture staging-db.", "--bound", "20")
        self.assertEqual((r.returncode, r.stdout), (0, "Added it.\nDone\n"), r.stderr)
        self.assertEqual(r.stderr, "aside session ses_stub1\n")

    def test_a_task_whose_exec_never_exits_is_reported_once_aside_says_it_ended(self) -> None:
        # #aside-route-asleep, #aside-route-done: from inspect, as for a task
        # whose exec broke off; one that inspect does not yet show running, as
        # just after its session is named, has not ended
        self.stub_file("exec-hangs", "")
        self.stub_file("starts-late", "")
        self.stub_file("runs", "3")
        self.stub_file("answer", "Added it.\nDone")
        r = self.route("Add the fixture staging-db.", "--bound", "600", "--stall", "0.4")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "Added it.\nDone\n", "aside session ses_stub1\n"))
        self.assertFalse((self.stub / "stopped").exists())
        pid = (self.stub / "exec-hangs").read_text()
        progress.progressing(int(pid), lambda: not Path(f"/proc/{pid}/cwd").exists(), "the exec outlived its route")

    def test_a_task_unended_by_the_bound_is_stopped_and_not_reached(self) -> None:
        # #aside-route-asleep: past the bound the route stops its task, so a
        # message its sender sends again runs once
        self.stub_file("runs", "-1")
        r = self.route("Add the fixture staging-db.", "--bound", "2")
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertIn("Aside could not be reached: its task ses_stub1 had not ended", r.stdout)
        self.assertEqual((self.stub / "stopped").read_text(), "ses_stub1\n")

    def cloned(self) -> Path:
        """The clone the route now runs from, its own files this checkout's,
        its stop's 8 s bound out of a loaded box's reach, as that bound is no
        subject of the tests that hold a stop or await one (#aside-route-ended)."""
        clone = self.tmp / "clone"
        for path in ("scripts/octo-lite-aside-route", "scripts/octo-lite-state", "agents/parts/aside.md"):
            (clone / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / path, clone / path)
        self.script = clone / "scripts/octo-lite-aside-route"
        route, bound = self.script.read_text(), "by = time.monotonic() + 8\n"
        self.assertEqual(route.count(bound), 1)
        self.script.write_text(route.replace(bound, "by = time.monotonic() + 600\n"))
        return clone

    def forms(self):
        """The route's arguments for a new task, an answer that continues one,
        and a box service's task, each form with the session its task has."""
        self.assertEqual(self.route("Add the fixture staging-db.").returncode, 0)
        return ((), "ses_stub2"), (("--answer", "ses_stub1"), "ses_stub1"), (("--service", "sure-tasks"), "ses_stub4")

    def started_route(self, *args: str, message: str = "Add the fixture staging-db.") -> subprocess.Popen:
        """A route running apart, its message sent, in a group of its own."""
        p = subprocess.Popen([str(self.script), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=self.env, start_new_session=True)
        self.addCleanup(p.communicate)
        self.addCleanup(p.kill)
        with contextlib.suppress(BrokenPipeError):  # one refused before it read its message
            p.stdin.write(message)
            p.stdin.close()
        p.stdin = None
        return p

    def ended(self, p: subprocess.Popen) -> tuple[str, str]:
        """What the route printed, once it has ended."""
        progress.ended(p, "the route never ended")
        return p.communicate()

    def test_a_route_told_to_end_stops_its_task_first_and_says_so(self) -> None:
        # #acceptance-aside-ended-early, #aside-route-ended: by its sender, a
        # time limit, or its terminal's close
        self.cloned()
        forms = self.forms()
        self.stub_file("runs", "-1")
        for (args, id), signum in zip(forms, (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)):
            with self.subTest(args):
                (self.stub / "stopped").unlink(missing_ok=True)
                p = self.started_route(*args)
                self.assertEqual(p.stderr.readline(), f"aside session {id}\n")
                p.send_signal(signum)
                out, err = self.ended(p)
                self.assertEqual(p.returncode, 128 + signum, out + err)
                self.assertIn(f"told to end ({signum.name}) before its task {id} did, so the route stopped it", out)
                self.assertEqual((self.stub / "stopped").read_text(), f"{id}\n")

    def test_a_second_signal_breaks_no_stop(self) -> None:
        # #aside-route-ended: timeout signals its command, then its whole group
        self.cloned()
        self.stub_file("runs", "-1")
        self.stub_file("stop-waits", "")
        p = self.started_route()
        p.stderr.readline()
        p.send_signal(signal.SIGTERM)
        progress.progressing(p, (self.stub / "stopping").exists, "the route never stopped its task")
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            os.killpg(p.pid, signum)
        self.stub_file("stop", "")
        out, err = self.ended(p)
        self.assertEqual(p.returncode, 128 + signal.SIGTERM, out + err)
        self.assertIn("so the route stopped it", out)
        self.assertEqual((self.stub / "stopped").read_text(), "ses_stub1\n")

    def test_a_stop_that_fails_as_the_route_ends_names_the_session(self) -> None:
        self.stub_file("runs", "-1")
        self.stub_file("stop-fails", "")
        p = self.started_route()
        p.stderr.readline()
        p.send_signal(signal.SIGTERM)
        out, err = self.ended(p)
        self.assertEqual(p.returncode, 128 + signal.SIGTERM, out + err)
        self.assertIn("ses_stub1", out)
        self.assertIn("the route could not stop it", out)

    def test_closing_the_tab_of_a_route_told_to_end_breaks_no_stop(self) -> None:
        # #aside-route-ended: Herdr's close of the tab hangs up the route's
        # terminal, and herdr-close then ends every process the tab tags, while
        # the stop the hangup started still runs
        self.cloned()
        self.stub_file("runs", "-1")
        self.stub_file("stop-waits", "")
        self.in_herdr("wL:p2", "ann9-label", f"test-{uuid.uuid4().hex}")
        tab = f"wL:t-{uuid.uuid4().hex}"
        closer = {**self.env, "TMPDIR": str(self.tmp), "HERDR_PANE_ID": "wL:p9", "HERDR_TAB_ID": "wL:t9",
                  "PATH": f"{self.tmp / 'herdr-bin'}:{os.environ['PATH']}"}  # the box's own jq
        self.env.update(HERDR_TAB_ID=tab, HERDR_WORKSPACE_ID="wL")
        p = self.started_route()
        p.stderr.readline()
        (self.tmp / "herdr-bin/herdr").write_text(f"""#!/bin/sh
echo '{{}}'
[ "$1 $2" = "tab close" ] || exit 0
kill -HUP {p.pid}
until [ -e {self.stub}/stopping ]; do sleep 0.05; done
""")
        closing = subprocess.Popen([str(ROOT / "skills/herdr-comms/assets/herdr-close"), tab], env=closer,
                                   stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (closing.kill(), closing.communicate()))
        progress.progressing(p, (self.stub / "stopping").exists, "the route never stopped its task")
        progress.ended(closing, "the close never ended")
        self.assertEqual(json.loads(closing.stdout.read())["close_rc"], 0)
        self.stub_file("stop", "")
        out, err = self.ended(p)
        self.assertEqual(p.returncode, 128 + signal.SIGHUP, out + err)
        self.assertIn("so the route stopped it", out)
        self.assertEqual((self.stub / "stopped").read_text(), "ses_stub1\n")

    def test_a_route_told_to_end_as_its_task_starts_stops_the_task(self) -> None:
        # #aside-route-ended: Aside has the task, and its session is not yet named
        self.cloned()
        self.stub_file("runs", "-1")
        self.stub_file("names-late", "")
        p = self.started_route()
        progress.progressing(p, (self.stub / "tasks/1.args").exists, "the task never started")
        p.send_signal(signal.SIGTERM)
        self.stub_file("name", "")
        out, err = self.ended(p)
        self.assertEqual(p.returncode, 128 + signal.SIGTERM, out + err)
        self.assertIn("so the route stopped it", out)
        self.assertEqual((self.stub / "stopped").read_text(), "ses_stub1\n")
        # one never named ends within timeout's 10 s all the same, saying so
        self.script = ROUTE
        (self.stub / "name").unlink()
        p = self.started_route()
        progress.progressing(p, (self.stub / "tasks/2.args").exists, "the task never started")
        p.send_signal(signal.SIGTERM)
        out, err = self.ended(p)
        self.assertEqual(p.returncode, 128 + signal.SIGTERM, out + err)
        self.assertIn("before Aside named its task", out)

    def test_a_route_told_to_end_while_the_mac_sleeps_sends_nothing(self) -> None:
        # #aside-route-ended
        self.stub_file("offline", "1000000")
        p = self.started_route()
        progress.progressing(p, lambda: (self.stub / "offline").read_text() != "1000000",
                             "the route never looked for the Mac")
        p.send_signal(signal.SIGTERM)
        out, err = self.ended(p)
        self.assertEqual(p.returncode, 128 + signal.SIGTERM, out + err)
        self.assertIn("nothing was sent", out)
        self.assertEqual(self.tasks(), [])

    def in_pane(self, say: str = "") -> None:
        """The route runs in a pane, from a clone whose herdr-say is a stub: it
        records `<target>`, then the message, in `said`, a send a file; SAY is
        shell it runs next."""
        self.in_herdr("wL:p2", "ann9-label")
        stub = self.cloned() / "skills/herdr-comms/assets/herdr-say"
        stub.parent.mkdir(parents=True)
        self.said = self.tmp / "said"
        self.said.mkdir()
        stub.write_text(f"""#!/bin/sh
printf '%s\\n' "$1" "$2" > {self.said}/$$.new && mv {self.said}/$$.new {self.said}/$$.sent
{say}
""")
        stub.chmod(0o755)

    def sent(self) -> list[str]:
        return [file.read_text() for file in self.said.glob("*.sent")]

    STALL = ("--bound", "600", "--stall", "0.4")

    def test_a_task_not_moving_is_told_its_sender_once_and_never_stopped(self) -> None:
        # #acceptance-aside-stuck, #acceptance-aside-slow-human,
        # #aside-route-stuck: 30 looks, a twentieth of a second or more apart,
        # outlast the progress bound three times over, the exec holding on
        # throughout; the send holds, as herdr-say's may for hours, and holds
        # neither the watch nor the route's end
        self.in_pane("echo $$ > $0.pid; exec sleep 600")
        for file, text in (("runs", "30"), ("still", ""), ("answer", "Added it.\nDone")):
            self.stub_file(file, text)
        r = self.route("Add the fixture staging-db.", *self.STALL)
        self.assertEqual((r.returncode, r.stdout), (0, "Added it.\nDone\n"), r.stderr)
        self.assertFalse((self.stub / "stopped").exists())
        [message] = self.sent()
        target, text = message.split("\n", 1)
        self.assertEqual(target, "wL:p2")
        self.assertIn("Aside's task ses_stub1 has not moved for", text)
        self.assertRegex(text, r"`kill \d+`")
        self.assertEqual(r.stderr.count("has not moved for"), 1, r.stderr)
        pid = (self.script.parents[1] / "skills/herdr-comms/assets/herdr-say.pid").read_text().strip()
        progress.progressing(int(pid), lambda: not Path(f"/proc/{pid}/cwd").exists(),
                         "the send outlived its route")

    def test_a_task_that_moves_again_is_told_of_again(self) -> None:
        # #aside-route-stuck: once until the task moves again
        self.in_pane()
        self.stub_file("runs", "-1")
        self.stub_file("still", "0")
        p = self.started_route(*self.STALL)
        progress.progressing(p, lambda: len(self.sent()) == 1, "the sender was never told")
        self.stub_file("still", "7")
        progress.progressing(p, lambda: len(self.sent()) == 2, "the sender was not told again")
        p.send_signal(signal.SIGTERM)
        self.ended(p)

    def test_a_task_that_moves_or_whose_mac_sleeps_is_told_no_one(self) -> None:
        # #aside-route-stuck: one moves at each look; the other's Mac is asleep
        # at every second look, so no two looks in a row find it unmoved
        self.in_pane()
        self.stub_file("runs", "30")
        for files in ((), ("still", "inspects-fail")):
            for file in files:
                self.stub_file(file, "")
            with self.subTest(files):
                r = self.route("Add the fixture staging-db.", *self.STALL)
                self.assertEqual((r.returncode, r.stdout), (0, "Done\n"), r.stderr)
                self.assertEqual(self.sent(), [])
                self.assertNotIn("has not moved", r.stderr)

    def test_a_service_or_an_agent_outside_herdr_is_told_on_stderr_alone(self) -> None:
        # #aside-route-stuck
        self.in_pane()
        self.stub_file("runs", "30")
        self.stub_file("still", "")
        r = self.route(self.JOB, *self.STALL, "--service", "sure-tasks")
        self.assertEqual((r.returncode, r.stdout), (0, "Done\n"), r.stderr)
        self.assertEqual(r.stderr.count("has not moved for"), 1, r.stderr)
        del self.env["HERDR_PANE_ID"]
        r = self.route("Add the fixture staging-db.", *self.STALL)
        self.assertEqual(r.stderr.count("has not moved for"), 1, r.stderr)
        self.assertEqual(self.sent(), [])

    def test_the_command_the_sender_is_given_ends_the_route_and_its_task(self) -> None:
        # #aside-route-stuck, #aside-route-ended; and a send that failed is said
        self.in_pane("echo 'herdr-say: wL:p2 is blocked' >&2; exit 75")
        self.stub_file("runs", "-1")
        self.stub_file("still", "")
        p = self.started_route(*self.STALL)
        progress.progressing(p, self.sent, "the sender was never told")
        lines = [p.stderr.readline() for _ in range(3)]
        self.assertIn("herdr-say: wL:p2 is blocked", lines[2])
        subprocess.run(re.search(r"`(kill \d+)`", self.sent()[0])[1], shell=True, check=True)
        out, err = self.ended(p)
        self.assertEqual(p.returncode, 128 + signal.SIGTERM, out + err)
        self.assertEqual((self.stub / "stopped").read_text(), "ses_stub1\n")

    def test_a_route_a_job_starts_with_no_home_runs_aside_in_the_users_home(self) -> None:
        # herdr-transport.spec.html#session-key: Aside's sign-in is under it
        del self.env["HOME"]
        self.assertEqual(self.route("Add the fixture staging-db.").returncode, 0)
        self.assertEqual((self.stub / "home").read_text(), pwd.getpwuid(os.getuid()).pw_dir)

    def test_a_box_not_set_up_or_refused_by_aside_names_the_fix(self) -> None:
        self.stub_file("signed-out", "")
        r = self.route("Add the fixture staging-db.")
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stdout.startswith("Aside refused this box: Error: Aside isn't running"), r.stdout)
        self.assertTrue(r.stdout.rstrip().endswith("fix: install-octo-lite --onboard"))
        (self.tmp / "state/octo-lite/onboarding.toml").write_text('status = "done"\n')
        r = self.route("Add the fixture staging-db.")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not set up for Aside", r.stdout)

    # A box service's jobs (#aside-service): the service sure-tasks, which
    # hands Aside each payment the human starts with a button in his product
    JOB = ("Pay the invoice from Acme GmbH, 120.00 EUR, from the bank's site, signed in as the human. Keep his"
           " approval of the payment as `payment to <payee> of <amount>`. Done when the bank shows it submitted.")

    def test_a_box_services_task_names_it_and_the_box_and_no_agent_or_door(self) -> None:
        # #acceptance-aside-service-job, #aside-service-names: the header names
        # the service in place of the agent whose pane runs the route, which
        # it does not look up, and tells Aside to ask the human in the task;
        # nothing in the task names an agent or the door; the rules and the
        # entries open it as any task's do
        self.in_herdr("wL:p2", "ann9-label")
        self.lane("ann9-label", "wL:p2")
        (self.tmp / "herdr-bin/herdr").write_text('#!/bin/sh\ntouch "$ASIDE_STUB/herdr-asked"\nexit 1\n')
        r = self.route(self.JOB, "--service", "sure-tasks")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        [task] = self.tasks()
        before, message, footer = task.split("\n---\n")
        header = before.split("\n\n")[0]
        self.assertRegex(header.splitlines()[0], rf"^From the box {re.escape(socket.gethostname())}, through"
                                                 r" octo-lite's Aside route, at \d{4}-\d\d-\d\d \d\d:\d\d UTC\.$")
        self.assertEqual(header.splitlines()[1:], [
            "Sent by the box service sure-tasks, for a task the human started himself at his Mac.",
            "Ask him in this task for everything the job needs, and wait while he takes himself each step only"
            " he can take, such as his own sign-in or a code from his phone, then go on. The service takes no"
            " message and answers no question: only your final report reaches it."])
        self.assertTrue(before.startswith(f"{header}\n\n{RULES}\n\n{NONE}"), before)
        self.assertEqual(message.strip(), self.JOB)
        for named in ("ann9-label", "Herdr", "agent@box.example", "ssh -i", "door:", "fleet operator"):
            self.assertNotIn(named, task)
        self.assertFalse((self.stub / "herdr-asked").exists(), "the sender lookup ran for a service")
        self.assertTrue(footer.endswith("`Done` once what this task asks is done, else `Not done: <the step you"
                                        " stopped at and what it needs>`."), footer)
        self.assertNotIn("Question:", footer)
        args = json.loads((self.stub / "tasks/1.args").read_text())
        self.assertEqual(args[:5], ["exec", "--host", "stub-mac", "--title", f"{socket.gethostname()}: {self.JOB}"[:48]])

    def test_a_step_the_human_takes_himself_in_a_services_task_asks_the_service_nothing(self) -> None:
        # #acceptance-aside-service-touch: the code from his phone he enters at
        # Aside's ask in the task; the route prints the report done, exits zero,
        # and the service was asked nothing: one task, no question
        answer = ("Signed in as the human on the bank's site; it asked for a code from his phone, which he entered"
                  " at my ask in this task.\nSubmitted the payment to Acme GmbH of 120.00 EUR; the bank shows it"
                  " submitted.\nDone")
        self.stub_file("answer", answer)
        r = self.route(self.JOB, "--service", "sure-tasks")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, answer + "\n", "aside session ses_stub1\n"))
        self.assertEqual(len(self.tasks()), 1)

    def test_a_services_task_stopped_at_a_step_prints_the_step_and_exits_non_zero(self) -> None:
        # #acceptance-aside-service-stopped, #aside-service-ends: the report
        # names the step and what it needs, with no command to answer it
        answer = ("Reached the bank's sign-in; it asks for the human's hardware key, which he did not press.\n"
                  "Not done: stopped at the bank's sign-in, which needs his press on the hardware key")
        self.stub_file("answer", answer)
        r = self.route(self.JOB, "--service", "sure-tasks")
        self.assertEqual((r.returncode, r.stdout), (1, answer + "\n"), r.stderr)

    def test_a_question_in_a_services_task_ends_the_route_stopped_with_no_answer_command(self) -> None:
        # #acceptance-aside-service-question, #aside-service-ends: no one
        # answers for the service, so the report carries no --answer command,
        # and a service never continues a task: --service with --answer is bad usage
        answer = "The bank asks which account the payment comes from.\n**Question:** which account?"
        self.stub_file("answer", answer)
        r = self.route(self.JOB, "--service", "sure-tasks")
        self.assertEqual((r.returncode, r.stdout), (1, answer + "\n"), r.stderr)
        r = self.route("The main account.", "--service", "sure-tasks", "--answer", "ses_stub1")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("not allowed with", r.stderr)
        self.assertEqual(len(self.tasks()), 1)

    def test_a_mac_asleep_past_the_bound_is_not_reached_for_a_service_either(self) -> None:
        # #acceptance-aside-service-unreached, #aside-service-bound
        self.stub_file("offline", "1000")
        r = self.route(self.JOB, "--bound", "1", "--service", "sure-tasks")
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("Aside could not be reached: its Mac stub-mac stayed offline"), r.stdout)
        self.assertEqual(self.tasks(), [])

    def test_his_approval_in_a_services_task_is_a_signed_decision_the_report_carries(self) -> None:
        # #acceptance-aside-service-signed, #aside-service-decision: the task
        # gives the service decision line, the same key and namespace; Aside's
        # report carries his approval signed, which checks by OpenSSH against
        # the box's signers file, and which the check of a relayed decision
        # refuses, since it names no PR or spec: no go at a human gate
        key = key_pair(self.tmp, "door")
        pub = Path(f"{key}.pub").read_text().split()
        signers = self.state / "decision-signers"
        signers.write_text(f'aside namespaces="octo-lite-decision" {pub[0]} {pub[1]}\n')
        line = 'octo-lite decision: service sure-tasks payment to Acme GmbH of 120.00 EUR: "approve" (2026-12-16)'
        self.stub_file("answer", "Asked the human to approve the payment to Acme GmbH of 120.00 EUR; he said approve.\n"
                                 f"{signed(self.tmp, line, key)}Submitted it; the bank shows it submitted.\nDone")
        r = self.route(self.JOB, "--service", "sure-tasks")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        [task] = self.tasks()
        self.assertIn("sign it before you act on it: write its one decision line, `octo-lite decision: service"
                      ' sure-tasks <what the job says it decides>: "<his words or pick>" (<YYYY-MM-DD>)`, naming no'
                      " repository, PR, or spec, to a file holding that line and one newline, run `ssh-keygen -Y sign"
                      " -f ~/.ssh/octo-lite-door -n octo-lite-decision <file>`", task)
        self.assertNotIn("PR #<n>", task)
        self.assertIn(f"\n{line}\n-----BEGIN SSH SIGNATURE-----\n", r.stdout)
        refused = subprocess.run([str(CHECK)], input=r.stdout, capture_output=True, text=True, env=self.env)
        self.assertEqual((refused.returncode, refused.stdout), (1, ""))
        self.assertEqual(refused.stderr, f"octo-lite-decision-check: the signed line is not a decision octo-lite reads: {line}\n")


class DoorTest(unittest.TestCase):
    """spec/domains/aside.spec.html#aside-door, run as sshd runs it: a bare
    environment, HOME the box user's, a search path without ~/.local/bin."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.state = self.home / ".local/state/octo-lite"
        self.state.mkdir(parents=True)
        (self.state / "operator.toml").write_text('pane = "w1:p1"\n')
        # herdr-say where Herdr links it, which sshd's search path lacks; it
        # finds each agent in self.agents, `<session>/<name or pane>` a line,
        # and records `<session>/<target>`, then what it typed
        bin = self.home / ".local/bin"
        bin.mkdir(parents=True)
        self.said = self.home / "said"
        self.agents = self.home / "agents"
        self.agents.write_text("default/w1:p1\ndefault/ann9-label\nsecond/ann7-label\n")
        (bin / "herdr-say").write_text(f"""#!/bin/sh
[ ! -e {self.home}/refuse ] || {{ cat {self.home}/refuse >&2; exit 1; }}
grep -qxF "${{HERDR_SESSION:-default}}/$1" {self.agents} || {{
  echo '{{"error":{{"code":"agent_not_found","message":"agent target '"$1"' not found"}}}}' >&2; exit 1; }}
printf '%s\\n' "${{HERDR_SESSION:-default}}/$1" "$2" > {self.said}
""")
        (bin / "herdr-say").chmod(0o755)
        self.env = {"HOME": str(self.home), "USER": "agent", "PATH": "/usr/bin:/bin", "SHELL": "/bin/sh"}

    def door(self, message: str, **env: str) -> subprocess.CompletedProcess:
        return progress.run([str(DOOR)], input=message, env={**self.env, **env})

    def test_a_door_run_with_no_home_hands_over_in_the_users_home(self) -> None:
        # herdr-transport.spec.html#session-key; the stub herdr-say comes first
        # on PATH, as the user's own home may hold the real one
        stub = self.home / "stub"
        stub.mkdir()
        (stub / "herdr-say").write_text(f'#!/bin/sh\necho "$HOME" > {self.said}\n')
        (stub / "herdr-say").chmod(0o755)
        del self.env["HOME"]
        r = self.door("Go.", PATH=f"{stub}:/usr/bin:/bin", XDG_STATE_HOME=str(self.home / ".local/state"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.said.read_text(), pwd.getpwuid(os.getuid()).pw_dir + "\n")

    def test_a_message_lands_with_the_fleet_operator_stamped_as_asides(self) -> None:
        # #acceptance-aside-door, #aside-door-message: herdr-say found in
        # ~/.local/bin, and the default session's operator reached
        for asked in ({}, {"SSH_ORIGINAL_COMMAND": ""}):
            with self.subTest(asked):
                r = self.door("Merge PR #7 when it is green.\n", HERDR_SESSION="other", **asked)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout, "octo-lite door: landed with the fleet operator (w1:p1)\n")
                pane, stamp, message = self.said.read_text().split("\n", 2)
                self.assertEqual(pane, "default/w1:p1")
                self.assertRegex(stamp, r"^From Aside, through this box's door \(\d{4}-\d\d-\d\d \d\d:\d\d UTC\):$")
                self.assertEqual(message, "Merge PR #7 when it is green.\n")

    def test_a_message_naming_an_agent_lands_with_it_in_its_session(self) -> None:
        # #acceptance-aside-door-agent, #aside-door-message: the name as a
        # task's header gives it, `<session>/<name>`; a bare name is the
        # default session's
        for asked, session in (("second/ann7-label", "second"), ("default/ann9-label", "default"),
                               ("ann9-label", "default")):
            with self.subTest(asked):
                r = self.door("Which region is staging-db for? eu-west, its last task said.\n",
                              SSH_ORIGINAL_COMMAND=asked)
                self.assertEqual((r.returncode, r.stdout), (0, f"octo-lite door: landed with {asked}\n"), r.stderr)
                agent, stamp, message = self.said.read_text().split("\n", 2)
                self.assertEqual(agent, f"{session}/{asked.split('/')[-1]}")
                self.assertTrue(stamp.startswith("From Aside, through this box's door ("))
                self.assertEqual(message, "Which region is staging-db for? eu-west, its last task said.\n")

    def test_a_message_naming_an_agent_the_box_lacks_names_it_not_found(self) -> None:
        # #acceptance-aside-door-unknown; an agent of another session is not
        # this one's
        for asked in ("default/ann99-gone", "default/ann7-label"):
            with self.subTest(asked):
                r = self.door("Done.\n", SSH_ORIGINAL_COMMAND=asked)
                self.assertEqual((r.returncode, r.stdout, r.stderr),
                                 (1, "", f"octo-lite door: {asked} not found on this box; message not handed over\n"))
        self.assertFalse(self.said.exists())

    def test_a_command_asked_for_runs_nothing_and_hands_nothing_over(self) -> None:
        # #acceptance-aside-door-only: the authorized keys run the door whatever
        # command a connection asks (InstallTest proves the line); the door
        # reads it as a name only, and runs none of it
        ran = self.home / "ran"
        for command in (f"touch {ran}; bash -i", "bash -i", f"$(touch {ran})", f"ann9-label; touch {ran}",
                        f"ann9-label\ntouch {ran}", "-x", "--parked ann9-label"):
            with self.subTest(command):
                r = self.door("Merge PR #7.\n", SSH_ORIGINAL_COMMAND=command)
                self.assertEqual(r.returncode, 1)
                self.assertTrue(r.stderr.startswith("octo-lite door: runs no command, so nothing ran"), r.stderr)
        # a command that reads as a name is one: an agent the box lacks
        r = self.door("Merge PR #7.\n", SSH_ORIGINAL_COMMAND="bash")
        self.assertEqual((r.returncode, r.stderr), (1, "octo-lite door: bash not found on this box;"
                                                       " message not handed over\n"))
        self.assertFalse(ran.exists())
        self.assertFalse(self.said.exists())

    def test_a_message_that_cannot_land_ends_failed_saying_why(self) -> None:
        # #acceptance-aside-door-down, #aside-door-fail
        r = self.door(" \n\n")
        self.assertEqual((r.returncode, r.stderr), (1, "octo-lite door: empty message; nothing handed over\n"))
        self.agents.write_text("default/ann9-label\n")
        r = self.door("Merge PR #7.\n")
        self.assertEqual((r.returncode, r.stderr), (1, "octo-lite door: the fleet operator (w1:p1) not found on"
                                                       " this box; message not handed over\n"))
        (self.home / "refuse").write_text('{"error":{"code":"agent_blocked","message":"w1:p1 is blocked"}}\n')
        r = self.door("Merge PR #7.\n")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, 'octo-lite door: message not handed to the fleet operator (w1:p1):'
                                   ' {"error":{"code":"agent_blocked","message":"w1:p1 is blocked"}}\n')
        (self.state / "operator.toml").unlink()
        r = self.door("Merge PR #7.\n")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, f"octo-lite door: no fleet operator on this box ({self.state}/operator.toml"
                                   " names none); message not handed over\n")
        self.assertFalse(self.said.exists())


class DecisionCheckTest(unittest.TestCase):
    """spec/domains/aside.spec.html#aside-signed: octo-lite-decision-check, the
    one check every agent runs before acting on a decision Aside relayed."""

    COMMIT = "9be60f6" + "0" * 33

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.key = self.key_pair("door")
        state = self.tmp / "state"
        (state / "octo-lite").mkdir(parents=True)
        self.signers = state / "octo-lite/decision-signers"
        pub = Path(f"{self.key}.pub").read_text().split()
        self.signers.write_text(f'aside namespaces="octo-lite-decision" {pub[0]} {pub[1]}\n')
        self.repo = self.tmp / "clone"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "remote", "add", "origin", "git@github.com:Owner/Repo.git"],
                       check=True)
        self.env = {k: v for k, v in os.environ.items() if k not in ASIDE_VARIABLES}
        self.env["XDG_STATE_HOME"] = str(state)

    def key_pair(self, name: str) -> Path:
        return key_pair(self.tmp, name)

    def signed(self, line: str, key: Path | None = None) -> str:
        return signed(self.tmp, line, key or self.key)

    def check(self, text: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(CHECK), *args], input=text, capture_output=True, text=True,
                              env=self.env, cwd=self.repo)

    def pr_line(self, pr: int = 7, words: str = "merge #7") -> str:
        return f'octo-lite decision: owner/repo PR #{pr} at {self.COMMIT}: "{words}" (2026-12-08)'

    def test_a_receipt_quoting_a_signed_decision_checks_and_names_its_commit(self) -> None:
        # #aside-signed-receipt, #acceptance-aside-merge: the receipt quotes
        # the decision and its signature, here as a quote
        quoted = "\n".join(f"> {line}" for line in self.signed(self.pr_line()).splitlines())
        receipt = f"Acceptance receipt: human via Aside (2026-12-08) accepts and merges PR #7.\n\n{quoted}\n"
        r = self.check(receipt, "--pr", "7")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(r.stdout, f"{self.pr_line()}\n{self.COMMIT}\n")

    def test_a_decision_changed_after_signing_does_not_check(self) -> None:
        # #acceptance-aside-changed, project rule #acceptance-aside-signed-rule
        changed = self.signed(self.pr_line()).replace('"merge #7"', '"merge #7 and #8"')
        r = self.check(changed, "--pr", "7")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertTrue(r.stderr.startswith("octo-lite-decision-check: the signature does not check: "), r.stderr)

    def test_a_decision_signed_by_another_key_does_not_check(self) -> None:
        # #aside-signed-why: only the door key in the signers file proves Aside sent it
        r = self.check(self.signed(self.pr_line(), self.key_pair("other")), "--pr", "7")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("the signature does not check", r.stderr)

    def test_a_decision_for_another_pr_or_repository_is_no_go(self) -> None:
        # #acceptance-aside-other-pr, #aside-signed-names
        r = self.check(self.signed(self.pr_line()), "--pr", "8")
        self.assertEqual((r.returncode, r.stderr),
                         (1, "octo-lite-decision-check: the decision names PR #7, not PR #8\n"))
        other = self.pr_line().replace("owner/repo", "owner/other")
        r = self.check(self.signed(other), "--pr", "7")
        self.assertEqual((r.returncode, r.stderr),
                         (1, "octo-lite-decision-check: the decision names owner/other, not this repository owner/repo\n"))

    def test_an_unsigned_decision_needs_asides_signature(self) -> None:
        # #acceptance-aside-unsigned, #aside-signed-unsigned
        r = self.check(f"Aside: the human picked Accept and merge.\n{self.pr_line()}\n", "--pr", "7")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(r.stderr, "octo-lite-decision-check: the decision carries no signature: Aside must sign it\n")
        r = self.check("Aside: the human said go.\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no signed decision line", r.stderr)

    def test_a_spec_decision_names_each_spec_and_its_commit(self) -> None:
        # #aside-signed-names: specs joined by ` and `
        other = "1a2b3c4" + "f" * 33
        line = (f"octo-lite decision: owner/repo spec spec/a.spec.html at {self.COMMIT}"
                f' and spec spec/b.spec.html at {other}: "accept both" (2026-12-08)')
        text = self.signed(line)
        r = self.check(text, "--spec", "spec/b.spec.html", "--spec", "./spec/a.spec.html")
        self.assertEqual((r.returncode, r.stdout), (0, f"{line}\n{other}\n{self.COMMIT}\n"), r.stderr)
        r = self.check(text, "--spec", "spec/c.spec.html")
        self.assertEqual((r.returncode, r.stderr), (1, "octo-lite-decision-check: the decision names spec"
                                                       " spec/a.spec.html and spec spec/b.spec.html, not spec spec/c.spec.html\n"))
        r = self.check(text, "--pr", "7")
        self.assertEqual(r.returncode, 1)
        r = self.check(text)
        self.assertEqual((r.returncode, r.stdout), (0, f"{line}\n{self.COMMIT}\n{other}\n"))

    def test_a_box_with_no_signers_file_checks_no_signature(self) -> None:
        self.signers.unlink()
        r = self.check(self.signed(self.pr_line()), "--pr", "7")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"no signers file, so no signature checks: {self.signers}", r.stderr)


class InstallTest(StubCase):
    """spec/domains/install.spec.html#install-aside to #install-aside-keep."""

    def setUp(self) -> None:
        super().setUp()
        self.prefix = self.tmp / "prefix"
        give_keys(self.prefix, aside=False)
        self.state = self.prefix / ".local/state/octo-lite"
        self.route_link = self.state / "browser-job"
        self.signers = self.state / "decision-signers"
        self.authorized = self.prefix / ".ssh/authorized_keys"
        self.authorized.parent.mkdir(mode=0o700)
        self.authorized.write_text(HUMAN)
        self.authorized.chmod(0o600)
        self.env["ASIDE_DOOR"] = "agent@box.example"
        # The Mac's door key, which the setup task answers with
        self.stub_file("answer", f"Made the door key and turned on Save tasks.\n{DOOR_KEY} octo-lite-door\nDone")

    def run_installer(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(INSTALLER), "--prefix", str(self.prefix), *extra], capture_output=True,
                              text=True, env=self.env, stdin=subprocess.DEVNULL)

    def at_terminal(self, *typed: str) -> subprocess.CompletedProcess:
        """Onboarding at a terminal, which the operator types each line at."""
        terminal, stdin = pty.openpty()
        self.addCleanup(os.close, terminal)
        self.addCleanup(os.close, stdin)
        os.write(terminal, "".join(f"{line}\n" for line in typed).encode())
        return progress.run([str(INSTALLER), "--prefix", str(self.prefix), "--onboard"], stdin=stdin, env=self.env)

    def aside_table(self) -> dict:
        return tomllib.loads((self.state / "onboarding.toml").read_text()).get("aside", {})

    def onboard_fix(self) -> str:
        return install_command(INSTALLER, self.prefix, "--onboard")

    def assert_set_up(self) -> None:
        self.assertEqual(self.authorized.read_text(), HUMAN + door_line(self.prefix) + "\n")
        self.assertEqual(self.authorized.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.signers.read_text(), f'aside namespaces="octo-lite-decision" {DOOR_KEY}\n')
        self.assertEqual(self.route_link.readlink(), ROOT / "scripts/octo-lite-aside-route")
        self.assertEqual(self.aside_table(), {"host": "stub-mac", "door": "agent@box.example"})

    def test_onboarding_signs_in_with_one_confirmation_and_sets_up_the_rails(self) -> None:
        # #acceptance-aside-onboard, project rule #acceptance-keys-rule: the
        # email asked once, the sign-in kept by Aside, the check proving it;
        # the authorized keys gain one line, the human's own key untouched
        self.stub_file("signed-out", "")
        r = self.at_terminal("human@example.com")
        self.assertEqual(problems(r), [], r.stderr)
        self.assertEqual(r.stderr.count("Aside account email, to sign this box in (Enter skips): "), 1, r.stderr)
        self.assertIn("confirm the code STUB-CODE in Aside", r.stdout)
        self.assertEqual((self.stub / "email").read_text(), "human@example.com")
        self.assert_set_up()
        [setup] = self.tasks()
        self.assertIn("Set the Mac up for this box's rails (octo-lite onboarding)", setup)
        r = self.run_installer("--check")
        self.assertEqual(problems(r), [], r.stderr)
        self.assertIn("Aside sign-in proved by Aside", r.stdout)
        self.assertIn("Aside's Mac reachable: Stub-MacBook.local", r.stdout)

    def test_onboarding_records_the_mac_under_the_onboarding_files_lock(self) -> None:
        # spec/domains/install.spec.html#install-onboarding, ANN-2053: python3
        # stands in to say whether another run could take the lock as it is run
        # to write the file.
        onboarding, seen = self.state / "onboarding.toml", self.tmp / "seen"
        python = self.tmp / "python-bin/python3"
        python.parent.mkdir()
        self.env["PATH"] = f"{python.parent}:{self.env['PATH']}"
        python.write_text(f'#!/bin/bash\n[[ "$1 $2" != "- {onboarding}" ]] || flock -n "{onboarding}" echo free >"{seen}"'
                          f' || echo held >"{seen}"\nexec {sys.executable} "$@"\n')
        python.chmod(0o755)
        self.assertEqual(problems(self.run_installer("--onboard")), [])
        self.assertEqual(self.aside_table()["host"], "stub-mac")
        self.assertEqual(seen.read_text(), "held\n")

    def test_onboarding_again_asks_nothing_and_keeps_one_door(self) -> None:
        # #acceptance-aside-onboard-again, #acceptance-install-again
        self.stub_file("signed-out", "")
        self.at_terminal("human@example.com")
        r = self.at_terminal("human@example.com")
        self.assertNotIn("Aside account", r.stderr)
        self.assertIn("Aside's door and signer kept", r.stdout)
        self.assertEqual(len(self.tasks()), 1, "no second setup task")
        self.assert_set_up()
        for mode in ((), ("--after-pull",)):
            self.assertEqual(problems(self.run_installer(*mode)), [])
        self.assert_set_up()
        self.assertEqual(problems(self.run_installer("--check")), [])

    def test_an_update_sets_up_no_box_never_set_up_for_aside(self) -> None:
        # #acceptance-aside-after-pull, project rule #acceptance-update-keeps-box
        for mode in ((), ("--after-pull",)):
            r = self.run_installer(*mode)
            self.assertEqual(problems(r), [], r.stderr)
            self.assertFalse(self.route_link.exists() or self.route_link.is_symlink())
        self.assertEqual(self.authorized.read_text(), HUMAN)
        self.assertFalse(self.signers.exists())
        self.assertEqual(self.tasks(), [])

    def test_the_check_names_each_missing_part_once_with_its_fix(self) -> None:
        # #acceptance-aside-door-missing, #acceptance-check-lines, and a box
        # signed in but never set up: one line, fixed by onboarding
        self.run_installer()
        r = self.run_installer("--check")
        onboarding = self.state / "onboarding.toml"
        self.assertEqual(problems(r), [f"no Mac picked for Aside: {onboarding}; fix: {self.onboard_fix()}"])
        give_aside(self.prefix)
        self.authorized.write_text(HUMAN)
        self.route_link.unlink()
        r = self.run_installer("--check")
        self.assertEqual(problems(r), [f"Aside route missing: {self.route_link}; fix: {self.onboard_fix()}",
                                       f"Aside's door missing: {self.authorized}; fix: {self.onboard_fix()}"])
        self.signers.write_text('aside namespaces="octo-lite-decision" ssh-ed25519 AAAAother\n')
        self.authorized.write_text(HUMAN + door_line(self.prefix) + "\n")
        self.route_link.symlink_to(self.tmp / "gone-clone/scripts/octo-lite-aside-route")
        r = self.run_installer("--check")
        self.assertEqual(problems(r), [
            f"Aside route dangling: {self.route_link} -> {self.tmp}/gone-clone/scripts/octo-lite-aside-route;"
            f" fix: {install_command(INSTALLER, self.prefix)}",
            f"Aside's door names another key than its signer: {self.authorized}, {self.signers};"
            f" fix: {self.onboard_fix()}"])
        # a plain install links the route into its clone again
        self.run_installer()
        self.assertEqual(self.route_link.readlink(), ROOT / "scripts/octo-lite-aside-route")

    def test_the_check_names_aside_tool_missing_with_its_installer(self) -> None:
        # #acceptance-aside-tool-missing: the floor tools but no aside
        bin = self.tmp / "bin"
        bin.mkdir()
        for tool in (ROOT / "tests/floor-bin").iterdir():
            if tool.name != "aside":
                (bin / tool.name).symlink_to(tool)
        self.env["PATH"] = f"{ROOT / 'tests/offline-bin'}:{bin}:/usr/local/bin:/usr/bin:/bin"
        self.run_installer()
        r = self.run_installer("--check")
        self.assertEqual(problems(r), ["Aside's tool missing; fix: install it with"
                                       " `curl -fsSL https://releases.aside.com/install.sh | bash`,"
                                       f" then run {self.onboard_fix()}"])

    def test_the_check_names_a_refused_sign_in(self) -> None:
        # #acceptance-aside-signed-out
        give_aside(self.prefix)
        self.run_installer()
        self.stub_file("signed-out", "")
        r = self.run_installer("--check")
        self.assertEqual(problems(r), ["Aside sign-in refused: Error: Aside isn't running on this machine. Ask the"
                                       " user to open Aside, then retry the same command.; fix: "
                                       + self.onboard_fix()])

    def test_a_mac_asleep_is_no_problem(self) -> None:
        # #acceptance-aside-mac-asleep
        give_aside(self.prefix)
        self.run_installer()
        self.stub_file("offline", "1")
        r = self.run_installer("--check")
        self.assertEqual(problems(r), [], r.stderr)
        self.assertIn("Aside's Mac not reachable now, asleep or with Aside closed: Stub-MacBook.local", r.stdout)

    def test_another_browser_agents_route_stays(self) -> None:
        # #acceptance-aside-other-route
        self.state.mkdir(parents=True, exist_ok=True)
        self.route_link.write_text("#!/bin/sh\n# another browser agent's route\n")
        for run in (self.run_installer, lambda: self.at_terminal("human@example.com")):
            r = run()
            self.assertEqual(problems(r), [], r.stderr)
            self.assertIn(f"browser-job route is another browser agent's, kept: {self.route_link}", r.stdout)
        self.assertEqual(self.route_link.read_text(), "#!/bin/sh\n# another browser agent's route\n")
        self.assertEqual((self.authorized.read_text(), self.tasks()), (HUMAN, []))
        r = self.run_installer("--check")
        self.assertEqual(problems(r), [])
        self.assertIn("Aside's rails not checked", r.stdout)

    def test_undo_removes_the_rails_and_keeps_the_sign_in(self) -> None:
        # #acceptance-aside-undo; a last line with no newline ends before the door's
        self.authorized.write_text(HUMAN.rstrip("\n"))
        self.at_terminal("human@example.com")
        self.assert_set_up()
        r = self.run_installer("--undo")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.route_link.exists() or self.route_link.is_symlink())
        self.assertEqual(self.authorized.read_text(), HUMAN)
        self.assertFalse(self.signers.exists())
        self.assertFalse((self.stub / "signed-out").exists())
        self.assertIn("kept Aside sign-in", r.stdout)

    def test_onboarding_picks_the_mac_the_human_names_among_several(self) -> None:
        # #install-aside-sign-in: one Mac Aside lists is picked; of several,
        # the one named at the terminal, and none when no terminal names one
        macs = [{"id": f"mac-{n}", "deviceName": f"Mac {n}", "online": True, "remoteControlEnabled": True}
                for n in (1, 2)]
        self.stub_file("hosts.json", json.dumps({"hosts": macs}))
        r = self.run_installer("--onboard")
        self.assertIn("Aside not set up: no Mac picked from the 2 Aside lists", r.stdout)
        self.assertEqual(self.aside_table(), {})
        r = self.at_terminal("2")
        self.assertIn(" 2. Mac 2", r.stdout)
        self.assertEqual(self.aside_table()["host"], "mac-2")

    def test_the_door_address_is_where_the_box_reaches_the_internet_from(self) -> None:
        # #install-aside-sign-in: with no ASIDE_DOOR, the box user at the
        # address its route out names; ASIDE_DOOR, when set, names it instead
        bin = self.tmp / "ip-bin"
        bin.mkdir()
        (bin / "ip").write_text("#!/bin/sh\necho '1.1.1.1 via 203.0.113.1 dev eth0 src 203.0.113.7 uid 1000'\n")
        (bin / "ip").chmod(0o755)
        self.env["PATH"] = f"{bin}:{self.env['PATH']}"
        del self.env["ASIDE_DOOR"]
        self.run_installer("--onboard")
        user = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(self.aside_table()["door"], f"{user}@203.0.113.7")
        self.run_installer("--onboard")
        self.assertEqual(self.aside_table()["door"], f"{user}@203.0.113.7", "kept")
        self.env["ASIDE_DOOR"] = "agent@door.example"
        self.run_installer("--onboard")
        self.assertEqual(self.aside_table()["door"], "agent@door.example")


if __name__ == "__main__":
    unittest.main()
