"""Contract checks: octo-lite's published lane record and hand-off formats,
its one acceptance record, and the worker result send, read back by their own
spec keys."""

from __future__ import annotations

from html import unescape
from pathlib import Path
import json
import os
import re
import subprocess
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "spec/domains/octo-lite.spec.html"
OPERATOR = ROOT / "agents/meta-operator.md"
UTC = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
# The confirm and resend rule every Claude role's report recipe states
# (spec/domains/herdr-transport.spec.html#transport-native).
REPORT_CONFIRM = (
    "Only a native send Claude reports delivered or timed out, or a `herdr-say` exit 0, confirms the send; "
    "one Claude reports undelivered, or a later delivery notice says denied or expired, goes by `herdr-say`; "
    "on exit 69, which `herdr-say` already re-sent for hours, send it no more; "
    "on any other exit, send it again, 3 sends in all."
)
# The one step from a pane id to its native address, stated where each Claude
# role reports (#transport-native): a pane id is no address.
REPORT_ADDRESS = (
    "Address a native send to `uds:` and the path "
    "`herdr-claude-session <pane> | jq -r '.messagingSocketPath // empty'` prints, looked up just before each send; "
    "none printed means no live Claude session (herdr-transport spec `#transport-native`)."
)


# The one step that makes an ask of the human, as the owner's gate line rule
# states it (spec/domains/herdr-transport.spec.html#transport-ask).
ASK_SEND = (
    "which `herdr-ask` appends from the ask's own fields as the ask goes out "
    "([make an ask](../skills/herdr-comms/SKILL.md#make-an-ask-of-the-human), herdr-transport spec `#transport-ask`): "
    "send the ask natively first, as Output says, then `herdr-ask --sent <lane> <fields>`; "
    "with no live Claude session at the operator's pane, or a native send that failed, "
    "`herdr-ask <lane> <fields> <message>`, which sends by `herdr-say`. "
    "Never append the line yourself: a send that fails leaves no line and tells you the ask did not go "
    "(spec `#acceptance-gate-asked-sent-only`)."
)


class LaneRecordTests(unittest.TestCase):
    def test_spec_example_is_valid_toml_with_declared_types(self) -> None:
        html = SPEC.read_text(encoding="utf-8")
        match = re.search(
            r'<pre data-anchor="octo-lane-record-example"><code>(.*?)</code></pre>',
            html,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(match, "lane record example is missing")
        record = tomllib.loads(unescape(match.group(1)))

        self.assertRegex(record["owner"], r"^w\d+:p")
        self.assertIsInstance(record["repository"], str)
        self.assertIsInstance(record["issue"], str)
        self.assertIsInstance(record["pr"], int)
        self.assertIsInstance(record["last_handoff_at"], str)
        self.assertRegex(record["started_at"], UTC)
        self.assertIn(
            record["waiting_on"],
            {"", "blocked", "operator"},
        )
        self.assertNotIn("workers", record)
        self.assertNotIn("tickets", record)

    def test_lane_record_holds_no_tickets(self) -> None:
        # spec #acceptance-lane-no-tickets: no contract writes ticket entries.
        contracts = [*ROOT.glob("agents/*.md"), *ROOT.glob("skills/**/SKILL.md")]
        for path in contracts:
            self.assertNotIn("[[tickets]]", path.read_text(encoding="utf-8"), path)

    def test_contracts_locate_session_state_through_octo_lite_state(self) -> None:
        # spec/domains/herdr-transport.spec.html#session-state: lane and operator files
        # live in the caller's Herdr session state directory, located only through
        # octo-lite-state.
        docs = [*ROOT.glob("agents/*.md"), *ROOT.glob("skills/**/SKILL.md"), ROOT / "README.md"]
        for path in docs:
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"octo-lite/(lanes|operator)", path)

    def test_acceptance_has_one_record_the_pr_receipt(self) -> None:
        contracts = [*ROOT.glob("agents/*.md"), *ROOT.glob("skills/**/SKILL.md")]
        for path in contracts:
            self.assertNotIn("octo-lite/acceptance/", path.read_text(encoding="utf-8"), path)
        self.assertNotRegex(OPERATOR.read_text(encoding="utf-8"), r"gate relay|merge executed")

    def test_operator_logs_start_and_filed_lines(self) -> None:
        # spec #acceptance-operator-log-start, #acceptance-operator-log-filed:
        # starting a lane or filing an issue for an action event appends one
        # operator log line naming the event's id.
        self.assertRegex(
            OPERATOR.read_text(encoding="utf-8"),
            r"sole writer of `operator\.handoffs\.jsonl`:\s+on each prod .*, note to the human .*, "
            r"lane you start that an action\s+event asks for \(`start`\), and issue you file that one "
            r"asks for \(`filed`\), each naming the event's id, append one JSON line per octo-lite spec "
            r"`#handoff-operator`",
        )

    def test_owner_leaves_relayed_spec_acceptance_to_operator(self) -> None:
        # spec #gates-chat-acceptance, #acceptance-chat-acceptance: a spec
        # acceptance the operator relays is the operator's receipt; the owner
        # posts a receipt only for a review-page Accept spec hand-off.
        lines = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8").splitlines()
        relayed = [line for line in lines if "#gates-chat-acceptance" in line]
        self.assertEqual(len(relayed), 1, relayed)
        self.assertRegex(relayed[0], r"operator relays is the operator's to record.*never post")
        posts = [line for line in lines if "gh pr comment" in line]
        self.assertTrue(posts)
        for line in posts:
            self.assertIn("Accept spec hand-off from the review page", line)

    def assert_receipt_command(self, command: str, fill: dict[str, str], posted: str) -> None:
        # Runs a receipt command as written: it posts nothing when the PR's
        # remote head lacks the accepted commit, else posts the body verbatim.
        for slot, value in {"<branch>": "ann1527", "<pr>": "208", "<commit>": "1a2b3c4", **fill}.items():
            command = command.replace(slot, value)
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "body"
            gh = Path(tmp) / "gh"
            gh.write_text(
                "#!/bin/sh\n"
                "while [ $# -gt 0 ]; do\n"
                '  case $1 in --body) printf %s "$2" > "$BODY";; --body-file) cat "$2" > "$BODY";; esac\n'
                "  shift\n"
                "done\n",
                encoding="utf-8",
            )
            gh.chmod(0o755)
            git = Path(tmp) / "git"
            git.write_text('#!/bin/sh\necho "$*" >> "$LOG"\n[ "$1" = merge-base ] && exit "$PROOF"\nexit 0\n',
                           encoding="utf-8")
            git.chmod(0o755)
            log = Path(tmp) / "log"
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "BODY": str(body), "LOG": str(log)}
            run = subprocess.run(["sh", "-c", command], env={**env, "PROOF": "1"}, capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertFalse(body.exists(), "receipt posted without push proof")
            self.assertEqual(log.read_text(encoding="utf-8").splitlines(),
                             ["fetch origin ann1527", "merge-base --is-ancestor 1a2b3c4 origin/ann1527"])
            run = subprocess.run(["sh", "-c", command], env={**env, "PROOF": "0"}, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(body.read_text(encoding="utf-8").strip(), posted)

    def test_review_page_receipt_command_needs_push_proof(self) -> None:
        # spec #acceptance-receipt-paths, #gates-push-proof,
        # #acceptance-push-proof-receipt: the owner's Accept spec receipt command,
        # run as written, names each spec by full path then at <commit>, and
        # posts nothing when the PR's remote head lacks the accepted commit.
        text = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        match = re.search(r"Accept spec hand-off from the review page, record it with `([^`]*)`", text)
        self.assertIsNotNone(match, "review page receipt command is missing")
        self.assert_receipt_command(
            match.group(1),
            {
                "<date>": "2026-11-02",
                "<full repository path>": "spec/domains/octo-lite.spec.html",
                "<owner agent name>": "ann1527-prototype-first",
            },
            'Spec acceptance receipt: human "Accept spec" on the review page (2026-11-02) accepts '
            "spec/domains/octo-lite.spec.html at 1a2b3c4. Recorded by ann1527-prototype-first.",
        )

    def test_push_reports_and_receipts_need_ancestor_proof(self) -> None:
        # spec #gates-push-proof, #acceptance-push-proof-report: each surface
        # that reports a push or records a receipt proves the commit is an
        # ancestor of the remote branch head first.
        fetch, prove = "`git fetch origin <branch>`", "`git merge-base --is-ancestor <commit> origin/<branch>`"
        for rel, steps in {
            "agents/orchestrator.md": (fetch, prove),
            "agents/implementer.md": (fetch, prove),
            "agents/integrator.md": (fetch, prove.replace("<commit>", "<head>")),
            "agents/meta-operator.md": ("git fetch origin <branch> && " + prove.strip("`") + " &&\ngh pr comment",),
            "skills/push/SKILL.md": (fetch, prove),
        }.items():
            text = (ROOT / rel).read_text(encoding="utf-8")
            for step in (*steps, "(spec `#gates-push-proof`)"):
                self.assertIn(step, text, rel)

    def test_standing_spec_acceptance_recorded_on_owner_send(self) -> None:
        # spec #gates-chat-acceptance, #acceptance-standing-acceptance: a standing
        # acceptance is recorded at once when the owner sends the spec head.
        self.assertRegex(
            OPERATOR.read_text(encoding="utf-8"),
            r"standing acceptance .* before the spec head exists is recorded the same way, at once, "
            r"when the owner sends you that spec's review link or head, quoting the human's standing words",
        )
        # One naming repositories is read from the fleet operator's own model.
        self.assertRegex(
            OPERATOR.read_text(encoding="utf-8"),
            r"Standing acceptance naming repositories.* Read it only from the operating model you run with\. "
            r"It holds only in the repositories and for the work its words name",
        )

    def test_addendum_receipt_recorded_by_operator_as_spec_example(self) -> None:
        # spec #gates-addendum, #acceptance-receipt-addendum-example: the owner
        # sends the restating commit to the operator, whose receipt body, filled
        # in, is the spec's example.
        text = OPERATOR.read_text(encoding="utf-8")
        body = re.search(r"\(spec `#gates-addendum`\)\. Its body:\n```text\n(.*?)\n```", text)
        self.assertIsNotNone(body, "addendum receipt body is missing")
        html = SPEC.read_text(encoding="utf-8")
        # The example quotes text the anchor it names really states.
        quoted = "it reads the delivered-work receipt on its PR"
        self.assertIn(quoted, re.search(r'<p data-anchor="gates-merge-check".*?</p>', html, flags=re.DOTALL).group(0))
        fill = {
            "<full repository path>": "spec/domains/octo-lite.spec.html",
            "<addendum commit>": "5d6e7f8",
            "<anchor>": "gates-merge-check",
            "<accepted commit>": "1a2b3c4",
            "<accepted text>": quoted,
            "<words>": "accept both",
            "<date>": "2026-10-19",
        }
        receipt = body.group(1)
        for slot, value in fill.items():
            receipt = receipt.replace(slot, value)
        example = re.search(r'data-anchor="acceptance-receipt-addendum-example"><code>(.*?)</code>', html)
        self.assertEqual(receipt, unescape(example.group(1)))
        owner = " ".join((ROOT / "agents/orchestrator.md").read_text(encoding="utf-8").split())
        self.assertIn("send the operator the commit and the accepted text it restates, quoted with its anchor, "
                      "for an addendum receipt; never record one yourself", owner)

    def test_merge_at_the_go_never_merges_main_first(self) -> None:
        # spec #gates-merge-check, #delivery-path ("later only on a conflict"),
        # #acceptance-merge-pin, #acceptance-merge-go-main: at the go the owner
        # merges the head at once, a queue taking it as an entry; only a refusal
        # moves the head, and the head its main merge or fix batch leaves merges
        # under the same go. #delivery-linear: only a PR that reads merged
        # completes the lane, a queue entry watched till then.
        github = " ".join((ROOT / "skills/octo-lite-github/SKILL.md").read_text(encoding="utf-8").split())
        for phrase in ("merge pinned to that head at once, never merging main first",
                       "a repo with a merge queue takes the merge as a queue entry",
                       "the head changes only when the merge or queue refuses it, for a conflict (main goes in) or a "
                       "failure on the combined build (a fix batch), and the head that leaves merges under the same "
                       "go, with no fresh ask",
                       "the PR head is the accepted commit, or adds to it only main merges, commits that only rename "
                       "or renumber, and fix batches whose review is clear",
                       "The merge completes the worklane only once `gh pr view <pr> --json state` reads `MERGED`, "
                       "a queue entry watched until it merges or the queue refuses it"):
            self.assertIn(phrase, github)
        skill = " ".join((ROOT / "skills/implement-spec/SKILL.md").read_text(encoding="utf-8").split())
        callback = skill[skill.index("## Human acceptance callback"):]
        for phrase in ("merge that head at once by its [merge check](../octo-lite-github/SKILL.md#merge-and-linear-sync)",
                       "never merging main first",
                       "a repo with a merge queue takes the merge as a queue entry",
                       "When the merge or queue refuses the head, for a conflict (main goes in) or a failure on the "
                       "combined build (a fix batch), the head that leaves merges under the same go, with no fresh ask",
                       "The merge completes the worklane only once the PR reads merged, a queue entry watched "
                       "until it merges or the queue refuses it"):
            self.assertIn(phrase, callback)
        for text in (github, skill):
            self.assertNotIn("fresh go", text)

    def run_chain(self, command: str, fill: dict[str, str], comment_rc: int, state: str = "",
                  merge_rc: int = 0) -> list[str]:
        # Runs a receipt chain as written, with gh's PR comment exiting
        # comment_rc, gh's PR merge exiting merge_rc, and octo-lite-state
        # printing state; returns each gh, git, and herdr-say call it made.
        for slot, value in fill.items():
            command = command.replace(slot, value)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log"
            for name, rc in (("gh", '[ "$2" = comment ] && exit "$COMMENT_RC"; [ "$2" = merge ] && exit "$MERGE_RC"; exit 0'),
                             ("git", "exit 0"), ("herdr-say", "exit 0")):
                tool = Path(tmp) / name
                tool.write_text(f'#!/bin/sh\necho "{name} $*" >> "$LOG"\n{rc}\n', encoding="utf-8")
                tool.chmod(0o755)
            tool = Path(tmp) / "octo-lite-state"
            tool.write_text('#!/bin/sh\necho "$STATE"\n', encoding="utf-8")
            tool.chmod(0o755)
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "LOG": str(log), "COMMENT_RC": str(comment_rc),
                   "MERGE_RC": str(merge_rc), "STATE": state}
            run = subprocess.run(["sh", "-c", command], env=env, capture_output=True, text=True)
            self.assertEqual(run.returncode != 0, comment_rc != 0, run.stderr)
            return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def operator_chain(self, first: str) -> str:
        # The operator's receipt chain whose first line starts with first.
        match = re.search(rf"```sh\n({re.escape(first)}.*?)\n```", OPERATOR.read_text(encoding="utf-8"), flags=re.DOTALL)
        self.assertIsNotNone(match, f"the operator's chain from {first} is missing")
        return match.group(1)

    MERGE_GO = ("gh pr comment <pr> --body-file <receipt file> &&",
                {"<pr>": "74", "<receipt file>": "/dev/null", "<lane name>": "ann74-notes", "<head>": "9be60f6"})
    SPEC_GO = ("git fetch origin <branch> &&",
               {"<branch>": "ann1527", "<commit>": "1a2b3c4", "<pr>": "208", "<receipt file>": "/dev/null",
                "<lane name>": "ann1527-notes"})

    def gate_answered_by(self, chain: tuple[str, dict[str, str]], gate: str) -> tuple[list[str], list[dict]]:
        # Runs an operator receipt chain on a lane log holding the owner's
        # asked line for gate: a failed comment leaves that line alone and wakes
        # no one; a posted one appends to it, then wakes. Returns the posted
        # run's calls and the log's lines.
        first, fill = chain
        command = self.operator_chain(first)
        asked = json.dumps(self.gate_examples()[gate]) + "\n"
        with tempfile.TemporaryDirectory() as state:
            log = Path(state) / "lanes" / f"{fill['<lane name>']}.handoffs.jsonl"
            log.parent.mkdir()
            log.write_text(asked, encoding="utf-8")
            calls = self.run_chain(command, fill, 1, state)
            self.assertRegex(calls[-1], r"^gh pr comment ")
            self.assertEqual(log.read_text(encoding="utf-8"), asked)
            calls = self.run_chain(command, fill, 0, state)
            return calls, [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def assert_answered(self, lines: list[dict], gate: str, answer: str) -> None:
        # The log gained one answered line after the asked one: its time, the
        # gate and answer named, and no link.
        self.assertEqual([line["event"] for line in lines], ["asked", "answered"])
        self.assertRegex(lines[1]["at"], UTC)
        self.assertEqual({key: value for key, value in lines[1].items() if key != "at"},
                         {"kind": "gate", "gate": gate, "event": "answered", "answer": answer})

    def test_operator_records_a_merge_go_merges_on_it_and_wakes_the_owner(self) -> None:
        # spec #gates-chat-acceptance, #gates-merge-check, #acceptance-receipt,
        # #acceptance-merge-go-relayed, #acceptance-fix-go-merges,
        # #acceptance-merge-receipt-fails, #acceptance-merge-go-main: the fleet
        # operator records a merge go as the PR's receipt, appends the lane's
        # answered line, merges pinned to the merge ask's head in that chain,
        # then wakes the owner naming the receipt and the merge's result; a
        # receipt that cannot be recorded writes no line, merges nothing, and
        # wakes no one; a refused merge still wakes the owner, whose main merge
        # or fix batch leaves the head that merges under the same go.
        text = " ".join(OPERATOR.read_text(encoding="utf-8").split())
        calls, lines = self.gate_answered_by(self.MERGE_GO, "merge")
        self.assertEqual(calls[:2], ["gh pr comment 74 --body-file /dev/null",
                                     "gh pr merge 74 --merge --match-head-commit 9be60f6"])
        self.assertRegex(calls[2], r"^herdr-say ann74-notes .*PR #74 at 9be60f6.*merged")
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(lines), 2)
        first, fill = self.MERGE_GO
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "lanes").mkdir()
            calls = self.run_chain(self.operator_chain(first), fill, 0, state, merge_rc=1)
        self.assertEqual(calls[:2], ["gh pr comment 74 --body-file /dev/null",
                                     "gh pr merge 74 --merge --match-head-commit 9be60f6"])
        self.assertRegex(calls[2], r"^herdr-say ann74-notes .*PR #74 at 9be60f6.*refused")
        self.assertEqual(len(calls), 3)
        # Its receipt body is the one the merge check reads, recorded by meta-operator.
        self.assertIn("its body the one [Merge](../skills/octo-lite-github/SKILL.md#merge-and-linear-sync) gives, "
                      "recorded by meta-operator", text)
        self.assertIn("the head its main merge or fix batch leaves merges under the same go, by its merge check, "
                      "with no fresh ask (spec `#gates-merge-check`)", text)

    def test_the_recorder_of_a_go_merges_and_a_reviewer_may_start_a_fix_merge(self) -> None:
        # spec #gates-merge-check, #gates-fix, #delivery-green,
        # #acceptance-fix-reviewer-merges, #acceptance-standing-merge: whoever
        # records a go merges on it in the same step, the owner on an Accept and
        # merge hand-off, the fleet operator on a go in chat or by a standing
        # acceptance, and every other merge on a go is the owner's; a fix PR's
        # merge set to run once checks pass is started by its code reviewer with
        # the clear verdict where the target's CI runs on the PR and no capture
        # runs before the merge, else by the owner. Both contracts and the
        # GitHub skill say so where they merge.
        github = " ".join((ROOT / "skills/octo-lite-github/SKILL.md").read_text(encoding="utf-8").split())
        owner = " ".join((ROOT / "agents/orchestrator.md").read_text(encoding="utf-8").split())
        operator = " ".join(OPERATOR.read_text(encoding="utf-8").split())
        for phrase in ("A merge to the main branch is the step of the agent that records its go, in one chain with "
                       "the receipt (spec `#gates-merge-check`): the lane owner's on an Accept and merge hand-off, "
                       "the fleet operator's on a go in chat or by a standing acceptance; every other merge on a go "
                       "is the lane owner's",
                       "by a merge its code reviewer or the lane owner starts (below)",
                       "its code reviewer starts it with the verdict that leaves nothing to fix, on the head that "
                       "verdict judged, where the target's CI runs on the PR and no capture runs before its merge; "
                       "else the lane owner (spec `#delivery-green`)"):
            self.assertIn(phrase, github)
        self.assertIn("Merge (spec `#gates-merge-check`): whoever records a go merges on it in the same step, pinned "
                      "to the merge ask's head", owner)
        self.assertIn("by its code reviewer with the verdict that leaves nothing to fix, on the head that verdict "
                      "judged, where the target's CI runs on the PR and no capture runs before its merge, else by "
                      "you; report the merge after (spec `#gates-fix`, `#delivery-green`)", owner)
        self.assertIn("naming its PR by number and its head by full sha on the Checks line", owner)
        self.assertIn("a merge go by merging on it (spec `#gates-merge-check`)", operator)
        self.assertIn("Merge a lane's PR but in the chain of the go you record (Behavior).", operator)
        for text in (github, owner, operator):
            self.assertNotIn("no fleet operator merges", text)
            self.assertNotIn("never merge a lane's PR", text)
            self.assertNotIn("Only the lane owner merges", text)

    def test_owner_tells_each_conflicting_lane_at_close_and_merges_main_on_a_notice(self) -> None:
        # spec #delivery-main-moved, #roles-teardown, #acceptance-main-moved-notice:
        # once its PR reads merged, before teardown, the owner checks each other
        # open PR out of draft for a conflict with the new main, the check run as
        # written exiting 1 and listing the conflicting files, and wakes that
        # lane's owner naming the merged PR and the files; a draft gets no
        # notice; the notified owner has main merged in at once under the go
        # already given.
        owner = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        rule = re.search(r"^- Main moved \(spec `#delivery-main-moved`\): (.*)$", owner, flags=re.MULTILINE)
        self.assertIsNotNone(rule, "the main moved rule is missing")
        rule = rule.group(1)
        for phrase in ("once your PR reads merged, before teardown",
                       "that has left draft",
                       "`herdr-say <lane name> 'PR #<merged pr> merged into main, which now conflicts with <branch> "
                       "in <files>: merge main in.'`, which resumes a parked owner",
                       "A PR still in draft gets no notice",
                       "have main merged into the lane branch at once",
                       "its resolution reviewed as a fix delta; a go already given covers the head it leaves (Merge)"):
            self.assertIn(phrase, rule)
        check = re.search(r"`git fetch origin main <branch> && (git merge-tree [^`]*)`", rule)
        self.assertIsNotNone(check, "the conflict check is missing")
        check = check.group(1).replace("origin/main", "main").replace("origin/<branch>", "<branch>")
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args: str) -> None:
                subprocess.run(["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                               check=True, capture_output=True)

            git("init", "-q", "-b", "main")
            Path(tmp, "f").write_text("a\n", encoding="utf-8")
            git("add", "f")
            git("commit", "-qm", "f")
            git("branch", "lane")
            git("branch", "clean")
            Path(tmp, "f").write_text("main\n", encoding="utf-8")
            git("commit", "-qam", "main")
            git("checkout", "-q", "lane")
            Path(tmp, "f").write_text("lane\n", encoding="utf-8")
            git("commit", "-qam", "lane")
            git("checkout", "-q", "clean")
            Path(tmp, "g").write_text("g\n", encoding="utf-8")
            git("add", "g")
            git("commit", "-qm", "clean")
            for branch, code, files in (("lane", 1, ["f"]), ("clean", 0, [])):
                run = subprocess.run(["sh", "-c", check.replace("<branch>", branch)], cwd=tmp,
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, code, run.stderr)
                self.assertEqual(run.stdout.splitlines()[1:], files)
        self.assertIn("An accepted PR merged into target main closes the lane: send each conflict notice its merge "
                      "calls for (Main moved), reconcile the PR and worklane state together, reconcile the primary "
                      "Linear issue to Done, file the PR's review notes", owner)

    def test_operator_go_in_chat_answers_the_merge_ask_line(self) -> None:
        # spec #acceptance-gate-answered-go, #handoff-kind-gate: the go's chain
        # appends one gate line answered after the merge ask's asked line,
        # naming gate merge and answer Accept and merge, and no link.
        self.assert_answered(self.gate_answered_by(self.MERGE_GO, "merge")[1], "merge", "Accept and merge")

    def test_operator_spec_acceptance_in_chat_answers_the_review_line(self) -> None:
        # spec #acceptance-gate-answered-spec, #handoff-kind-gate: the spec
        # acceptance chain appends one gate line answered after the review
        # link's asked line, naming gate spec review and answer Accept spec, and
        # no link.
        self.assert_answered(self.gate_answered_by(self.SPEC_GO, "spec review")[1], "spec review", "Accept spec")

    def test_operator_answer_in_chat_answers_only_its_question(self) -> None:
        # spec #acceptance-gate-answer-own-ask, #handoff-kind-gate: the answer's
        # chain appends one gate line answered naming the question it answers by
        # that asked line's ask, none when it has none, and wakes the owner.
        command = self.operator_chain("jq -nc ")
        for ask in ("5e1f09ab", ""):
            with self.subTest(ask=ask), tempfile.TemporaryDirectory() as state:
                log = Path(state) / "lanes/ann74-notes.handoffs.jsonl"
                log.parent.mkdir()
                before = "".join(json.dumps({**self.gate_examples()["answer"], "ask": q}) + "\n" for q in ("0", "5e1f09ab"))
                log.write_text(before, encoding="utf-8")
                fill = {"<lane name>": "ann74-notes", "<answer>": 'Drop "100%" of it', "<ask>": ask}
                calls = self.run_chain(command, fill, 0, state)
                self.assertEqual(calls, ['herdr-say ann74-notes Answer recorded in your hand-off log: Drop "100%" of it'])
                text = log.read_text(encoding="utf-8")
                self.assertTrue(text.startswith(before))
                line = json.loads(text[len(before):])
                self.assertRegex(line.pop("at"), UTC)
                self.assertEqual(line, {"kind": "gate", "gate": "answer", "event": "answered",
                                        "answer": 'Drop "100%" of it', **({"ask": ask} if ask else {})})
        self.assertIn("`<ask>` the `ask` of the asked line it answers, empty when that line has none",
                      OPERATOR.read_text(encoding="utf-8"))

    def test_owner_names_the_question_a_page_answer_closes(self) -> None:
        # spec #acceptance-gate-answer-own-ask, #handoff-kind-gate: only a
        # question's gate line shows an ask; the owner's answered line copies it.
        self.assertEqual([gate for gate, line in self.gate_examples().items() if "ask" in line], ["answer"])
        self.assertIn("Append `answered` lines for page hand-offs you consume directly, a question's with the `ask` of "
                      "the asked line it answers, none when that line has none",
                      (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8"))
        skill = " ".join((ROOT / "skills/herdr-comms/SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn("On a question, `gate` `answer`, the line also gets `ask`, a new id", skill)

    def test_operator_spec_acceptance_wakes_the_owner_naming_the_receipt(self) -> None:
        # spec #acceptance-receipt-wakes, #gates-chat-acceptance: once the receipt
        # posts, the owner's pane gets a message naming it on the lane's PR.
        calls = self.gate_answered_by(self.SPEC_GO, "spec review")[0]
        self.assertEqual(calls[:3], ["git fetch origin ann1527", "git merge-base --is-ancestor 1a2b3c4 origin/ann1527",
                                     "gh pr comment 208 --body-file /dev/null"])
        self.assertRegex(calls[3], r"^herdr-say ann1527-notes .*receipt .*PR #208 at 1a2b3c4")
        self.assertEqual(len(calls), 4)

    def test_owner_merges_only_after_the_receipt_it_records(self) -> None:
        # spec #acceptance-receipt, #gates-merge-check, #acceptance-merge-receipt-fails:
        # the owner's chain posts the receipt first, and a failed post merges nothing.
        github = (ROOT / "skills/octo-lite-github/SKILL.md").read_text(encoding="utf-8")
        command = re.search(r"```sh\n(gh pr comment [^\n]*gh pr merge [^\n]*)\n```", github)
        self.assertIsNotNone(command, "the owner's merge chain is missing")
        fill = {"<pr>": "74", "<receipt file>": "/dev/null", "<head sha>": "9be60f6"}
        self.assertEqual(self.run_chain(command.group(1), fill, 1), ["gh pr comment 74 --body-file /dev/null"])
        self.assertEqual(self.run_chain(command.group(1), fill, 0),
                         ["gh pr comment 74 --body-file /dev/null",
                          "gh pr merge 74 --merge --match-head-commit 9be60f6"])
        receipt = re.search(r"```text\n(Acceptance receipt: [^\n]*)\n```", github).group(1)
        example = re.search(r'data-anchor="acceptance-receipt-example"><code>(.*?)</code>',
                            SPEC.read_text(encoding="utf-8")).group(1)
        for slot, value in {"<words>": "merge #74", "<date>": "2026-09-26", "<pr>": "74", "<accepted sha>": "9be60f6",
                            "<agent name>": "meta-operator"}.items():
            receipt = receipt.replace(slot, value)
        self.assertEqual(receipt, unescape(example))

    def test_every_finding_on_one_head_goes_in_one_fix_batch(self) -> None:
        # spec #delivery-path, #delivery-review, #health-notes: one batch per
        # head, rounds uncapped over the whole PR (#acceptance-review-rounds),
        # only a shaping call stopping them (#acceptance-review-shaping-call),
        # notes in one last batch with no blocker, a batch's delta reviewed as
        # its implementer reports it; #acceptance-path-round-count: a later
        # main merge's resolution is reviewed as a candidate's delta.
        # Step 2 stays the step acting on the verdict: agents/orchestrator.md
        # and annotateanything's operating model link it by number.
        skill = " ".join((ROOT / "skills/implement-spec/SKILL.md").read_text(encoding="utf-8").split())
        step2 = re.search(r" 2\. (.*?) 3\. ", skill[skill.index("## Review and finish"):]).group(1)
        for phrase in ("Every finding on one head, the verdict's blockers and its notes marked `Fix in this PR`, "
                       "the suite's failures, the capture's code faults, and your own, goes into one fix batch",
                       "the findings, not the history, its round, and the lane's reviewer's pane, the lane's one "
                       "writer, and one push, its own",
                       "Blockers send the PR back for fix rounds until review finds none, with no cap, counted over "
                       "the whole PR, so neither a main merge nor the merge ask restarts the count",
                       "the second a fresh step-back pass",
                       "each later one a fix batch, its implementer's brief naming its round",
                       "Only a blocker whose only fix changes the behavior or scope the accepted spec states stops "
                       "the rounds: it goes back to shaping, the spec's review link naming that change",
                       "no other blocker goes to the human",
                       "With no blocker, the notes marked `Fix in this PR` still go in one last batch, which is no fix round",
                       "A batch's head, or a later main merge's, is a candidate too: the lane's reviewer, or a "
                       "fresh one once it is closed (step 4), reviews only its fix delta or conflict resolution",
                       "starting as the batch's implementer sends it the pushed commit, with no owner between them "
                       "(spec `#delivery-review`), or as you send it a main merge's head, "
                       "while the target's CI runs on it",
                       "A verdict that sends the PR back is no last result: keep your wait on that reviewer, "
                       "`herdr-await --since <seq> <name>`",
                       "A commit that only renames or renumbers",
                       "gets the required checks and no review"):
            self.assertIn(phrase, step2)
        # #acceptance-suite-final: the box's suite runs once, as the final verdict arrives.
        self.assertIn("3. The full suite checks the head the lane would merge: the box runs it once, on the final "
                      "candidate, the candidate whose review leaves nothing to fix, starting as that verdict arrives, "
                      "never once per fix round (spec `#delivery-path`)", skill)
        self.assertNotIn("full suite runs again", skill)
        self.assertNotIn("batch of their own", skill)
        self.assertNotIn("asking how to go on", skill)
        self.assertIn("[Review and finish](../skills/implement-spec/SKILL.md#review-and-finish) step 2",
                      (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8"))

    def test_operator_sends_the_human_three_kinds_and_supports_grouped_asks(self) -> None:
        # spec #roles-operator-writes, #roles-operator-asks, #store-operator-asks,
        # #acceptance-operator-quiet, #acceptance-operator-one-ask,
        # #acceptance-operator-next-ask, #acceptance-operator-asks-order,
        # #roles-box-problem, #roles-eta, #acceptance-eta-relay: three kinds of
        # message, the rest kept until asked; standalone or grouped executive
        # decision asks from the queue, most unblocking first, with zero
        # artificial lane-load throttling.
        raw = OPERATOR.read_text(encoding="utf-8")
        text = " ".join(raw.split())
        for phrase in (
            "send the human three kinds of message only: an ask at one of the two human gates (spec `#gates-list`)",
            "a live confirmation the human asked for",
            "a blocker only the human can clear",
            "stays with you until the human asks, such as what is happening",
            "ordered by what unblocks the most work",
            "Send asks singly or grouped as a concise numbered executive decision batch when multiple independent "
            "picks are ready or the human prefers fast batched picks: each ask stands alone, saying what it is, why "
            "it matters now, the choice in plain words, and your pick, fits on one screen, and links no diff or PR",
            "never throttle active parallel lanes for load",
            "when the human asks what is happening, your line on a lane carries it",
            "it reaches the human only as a blocker only the human can clear",
        ):
            self.assertIn(phrase, text)
        self.assertNotIn("held back for load", text)
        self.assertNotIn("Ask one thing at a time", text)
        self.assertNotIn("recommendations", text)
        # The queue is the file, with the fields and kinds, the spec names.
        html = unescape(SPEC.read_text(encoding="utf-8"))
        asks = re.search(r'<p data-anchor="roles-operator-asks".*?</p>', html, flags=re.DOTALL).group(0)
        name = re.search(r"The queue is <code>([\w.]+)</code>", asks).group(1)
        self.assertIn(f"`$(octo-lite-state)/{name}`", text)
        fields = set(re.findall(r"<code>(\w+)</code>", asks))
        kinds = re.search(r"<code>kind</code> \((.*?)\)", asks).group(1).replace(" or ", " ").split(", ")
        block = next(b for b in re.findall(r"```toml\n(.*?)```", raw, flags=re.DOTALL) if "[[ask]]" in b)
        doc = tomllib.loads(block)
        queue = doc["ask"]
        for ask in queue:
            self.assertLessEqual(set(ask), fields)
            self.assertIn(ask["kind"], kinds)
            self.assertTrue(ask["text"])
        # spec #roles-judgement-list, #acceptance-judgement-list-number, -coming,
        # -gates, -ahead, -number-kept: the queue is the judgement list, due and
        # coming asks numbered one past `last`, never reused; the example holds one
        # of each, due first then coming soonest first; the human answers by number
        # and sees the list per project; coming asks come from owners' ETA reports,
        # a brief naming only path gates.
        self.assertIn("last", doc)
        numbers = [ask["n"] for ask in queue]
        self.assertEqual(len(set(numbers)), len(numbers))
        self.assertGreaterEqual(doc["last"], max(numbers))
        etas = [ask.get("eta") for ask in queue]
        self.assertIn(None, etas)
        self.assertTrue(any(etas))
        self.assertEqual(etas, [e for e in etas if e is None] + sorted(e for e in etas if e))
        for eta in filter(None, etas):
            self.assertRegex(eta, UTC)
        for ask in queue:
            self.assertEqual(ask["answers"][0].keys(), {"answer", "line"})

    def complaint_fields(self, anchor: str) -> set[str]:
        # The fields a complaint row of the spec's hand-off tables declares.
        row = re.search(rf'<tr data-anchor="{anchor}"[^>]*>(.*?)</tr>', SPEC.read_text(encoding="utf-8"))
        self.assertIsNotNone(row, f"{anchor} row is missing")
        return set(re.findall(r"<code>(\w+)</code>", row.group(1).split("</td>", 2)[2]))

    def test_worker_last_report_answers_the_annoyance_question(self) -> None:
        # spec #roles-complaint, #acceptance-complaint-worker, #acceptance-complaint-none:
        # each worker asks itself the one question in its last step and, on yes
        # only, ends its last report with one Annoyed: line; the owner turns that
        # line into one complaint line naming the worker, its session, its sentence.
        # Every contract but the owner's and the fleet operator's, which answer
        # at their own close (tests below), derived so a new role cannot slip.
        for role in sorted({p.stem for p in ROOT.glob("agents/*.md")} - {"orchestrator", "meta-operator"}):
            output = (ROOT / f"agents/{role}.md").read_text(encoding="utf-8").split("## Output", 1)[1]
            self.assertIn(
                "Before your last report, answer one question: did anything about the system annoy you? "
                "On yes, end the report with one line, `Annoyed: <what, in one sentence>`; on no, add nothing "
                "(spec `#roles-complaint`).",
                output,
                role,
            )
            self.assertLess(output.index("Annoyed:"), output.index("Last step"), role)
        owner = " ".join((ROOT / "agents/orchestrator.md").read_text(encoding="utf-8").split())
        self.assertIn("a worker's last report may end with one line `Annoyed: <sentence>`. Consuming it, append one "
                      "complaint line to that file", owner)
        self.assertIn("a report with no such line gets none", owner)
        line = json.loads(re.search(r'`(\{"at": [^`]*"kind": "complaint"[^`]*\})`', owner).group(1))
        self.assertRegex(line["at"], UTC)
        self.assertEqual(set(line) - {"at", "kind"}, {"name", "session", "text"})
        self.assertLessEqual(set(line) - {"at", "kind"}, self.complaint_fields("handoff-kind-complaint"))
        self.assertRegex(line["name"], r"^implementer-")
        # Its session is read as the parked line reads one: Claude's sessionId.
        self.assertIn("`session` read with `herdr-claude-session <its pane> | jq -r .sessionId` before you close it",
                      owner)
        self.assertIn("session: .sessionId", (ROOT / "skills/herdr-comms/assets/herdr-close").read_text(encoding="utf-8"))

    def test_operator_records_its_complaint_before_each_reload(self) -> None:
        # spec #roles-complaint, #handoff-operator-complaint,
        # #acceptance-complaint-operator: the reload's last message asks the
        # question, and the operator's own line names no agent and carries its session.
        text = " ".join(OPERATOR.read_text(encoding="utf-8").split())
        self.assertIn("`Reload for <change>: write $(octo-lite-state)/operator.brief.md, your brief, and answer the "
                      "annoyance question (Write surface), then end your turn.`", text)
        self.assertIn("Its `complaint` lines (spec `#handoff-operator-complaint`): before each reload, as it writes "
                      "its brief, it answers `Did anything about the system annoy you?` (spec `#roles-complaint`), on "
                      "yes appending one with no `name`, `session` its own "
                      "(`herdr-claude-session \"$HERDR_PANE_ID\" | jq -r .sessionId`), on no nothing", text)
        self.assertLessEqual({"name", "session", "issue", "repository"},
                             self.complaint_fields("handoff-operator-complaint"))

    def test_operator_gives_complaints_when_the_human_asks(self) -> None:
        # spec #roles-complaint, #roles-operator-writes, #acceptance-complaint-relay:
        # at a lane's close the operator reads its archived log's complaint lines,
        # taking up a box problem; it gives each, its own log's too, as one plain
        # line naming the agent and its sentence only when the human asks.
        text = " ".join(OPERATOR.read_text(encoding="utf-8").split())
        self.assertIn("Complaints (spec `#roles-complaint`): when a lane closes, read the `complaint` lines of its log, "
                      "`<lane name>.handoffs.jsonl` in "
                      "`$(octo-lite-state)/lanes/archive/`, or in `$(octo-lite-state)/lanes/` when you closed it in "
                      "its owner's place, and take up one naming a problem of the box as that problem.", text)
        self.assertIn("When the human asks for complaints, give each of your own log's (Write surface) and of each "
                      "closed lane's log as one plain line naming its agent (its `name`, else the lane's owner) and its "
                      "sentence.", text)
        self.assertNotIn("in your message telling of that close", text)
        # The operator's close in the owner's place touches no record, so that log stays unarchived.
        self.assertIn("when you close it in its owner's place", text)
        self.assertIn("Touch no record: its owner archived it.", text)

    def test_health_pass_message_carries_its_complaint(self) -> None:
        # spec #roles-complaint, #health-pass: the pass agent runs under the
        # code-reviewer contract, so the repo-health Pass message it sends keeps
        # any Annoyed: line beside the ticket keys, and the operator relays it.
        reviewer = " ".join((ROOT / "agents/code-reviewer.md").read_text(encoding="utf-8").split())
        self.assertIn("the `repo-health` Pass message (ticket keys only, and any `Annoyed:` line)", reviewer)
        skill = " ".join((ROOT / "skills/repo-health/SKILL.md").read_text(encoding="utf-8").split("## Pass", 1)[1].split())
        self.assertIn("each ticket key filed, commented on, or closed, and any `Annoyed:` line. Then stop.", skill)
        # The operator records that complaint, keeping it until the human asks (#roles-complaint).
        self.assertIn("Answer the human who asked with the ticket keys its one message names, nothing else, record "
                      "its complaint (Write surface)", " ".join(OPERATOR.read_text(encoding="utf-8").split()))

    def test_a_complaint_sends_no_message_and_files_nothing(self) -> None:
        # spec #roles-complaint, #acceptance-complaint-quiet: a complaint is no
        # report, note, or ticket.
        owner = " ".join((ROOT / "agents/orchestrator.md").read_text(encoding="utf-8").split())
        self.assertIn("A complaint is no report, note, or ticket: send no one a message for it and file nothing", owner)
        self.assertIn("A complaint never becomes a message to an agent or an issue.",
                      " ".join(OPERATOR.read_text(encoding="utf-8").split()))

    def test_operator_reloads_itself_from_its_brief(self) -> None:
        # spec #roles-contract-change, #roles-operator-brief, #roles-standing-rule,
        # #acceptance-contract-change-operator(-dialogue, -brief),
        # herdr-transport spec #transport-reload.
        text = " ".join(OPERATOR.read_text(encoding="utf-8").split())
        self.assertIn("Before each reload (Behavior) it writes `$(octo-lite-state)/operator.brief.md`, its brief", text)
        self.assertIn("reads the brief first, waits again on each owner it names", text)
        self.assertIn("It is no rules store: a standing direction", text)
        self.assertIn("It reaches the rest, and you, once that change merges, as a contract change", text)

    def test_owner_challenges_the_asked_frame_once_in_its_first_review_link(self) -> None:
        # spec #delivery-challenge, #acceptance-challenge-said,
        # #acceptance-challenge-silent: at its shaping step the owner names a
        # simpler or sturdier way once, in its first review link's message, and
        # asks nothing when the asked way is the best path.
        shape = [line for line in (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8").splitlines()
                 if line.startswith("- Shape with `spec-chat-shape`")]
        self.assertEqual(len(shape), 1, shape)
        self.assertIn("Before non-trivial work, when a simpler or sturdier way exists than the one asked, say so once, "
                      "up front, in the first review link's message, as \"Are you sure you want X? Y is simpler "
                      "because Z\", challenging the frame, not only the details, then go the way the human chooses; "
                      "say nothing when you checked and the asked way is the best path (spec `#delivery-challenge`).",
                      shape[0])

    def test_reviewer_runs_what_it_judges_from_a_throwaway_clone(self) -> None:
        # spec #delivery-review, #acceptance-review-ran, #acceptance-review-fix-test,
        # #acceptance-review-checkout: the reviewer runs each check itself, never
        # through a review it forks, from a clone of its own in its TMPDIR that
        # adds no worktree or branch, and proves each fix test fails on the last
        # reviewed head and passes on the batch head.
        reviewer = " ".join((ROOT / "agents/code-reviewer.md").read_text(encoding="utf-8").split())
        clone = re.search(r"`(src=[^`]*git clone [^`]*)`", reviewer).group(1)
        swap = re.search(r"`(git checkout <batch head> -- <test file>)`", reviewer).group(1)

        with tempfile.TemporaryDirectory() as tmp:
            repo, lane, scratch = (Path(tmp, name) for name in ("repo", "lane", "scratch"))
            scratch.mkdir()

            def git(cwd: Path, *args: str) -> str:
                return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                                      check=True, capture_output=True, text=True).stdout.strip()

            def run(cwd: Path, command: str) -> int:
                return subprocess.run(command, shell=True, cwd=cwd, capture_output=True,
                                      env={**os.environ, "TMPDIR": str(scratch)}).returncode

            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            (repo / "f").write_text("1\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "reviewed head")
            git(repo, "worktree", "add", "-q", "-b", "lane", str(lane))
            reviewed = git(lane, "rev-parse", "HEAD")
            (lane / "f").write_text("2\n", encoding="utf-8")
            (lane / "t.sh").write_text('test "$(cat f)" = 2\n', encoding="utf-8")
            git(lane, "add", "-A")
            git(lane, "commit", "-qm", "fix batch")
            batch = git(lane, "rev-parse", "HEAD")
            before = (git(repo, "worktree", "list", "--porcelain"), git(repo, "branch", "-a"),
                      git(lane, "status", "--porcelain"))
            self.assertEqual(run(repo, clone.replace("<any checkout of the repo>", str(lane))
                                 .replace("<name>", "review").replace("<commit>", reviewed)), 0)
            review = scratch / "review"
            self.assertEqual(git(review, "rev-parse", "HEAD"), reviewed)
            self.assertEqual(run(review, swap.replace("<batch head>", batch).replace("<test file>", "t.sh")), 0)
            self.assertNotEqual(run(review, "sh t.sh"), 0)
            git(review, "checkout", "-q", "--detach", batch)
            self.assertEqual(run(review, "sh t.sh"), 0)
            self.assertEqual((git(repo, "worktree", "list", "--porcelain"), git(repo, "branch", "-a"),
                              git(lane, "status", "--porcelain")), before)

    def test_reviewer_blocks_a_part_its_design_system_shares(self) -> None:
        # spec #roles-design-system, #delivery-review, #acceptance-design-review-hand,
        # #acceptance-design-review-copy, #acceptance-design-review-new-part.
        reviewer = " ".join((ROOT / "agents/code-reviewer.md").read_text(encoding="utf-8").split())
        self.assertIn("Read the design system's one source the target root `AGENTS.md` names (spec "
                      "`#roles-design-system`). A part the diff draws by hand, or as a near copy, where a shared part "
                      "draws it is a blocker naming that shared part; a shared part the diff adds without its entry in "
                      "that source stating its convention, or without its code check, is a blocker naming what is "
                      "missing.", reviewer)

    def test_prototype_worker_imports_shared_parts_and_passes_design_checks(self) -> None:
        # spec #delivery-prototype, #delivery-implement, #acceptance-design-prototype-checks.
        worker = " ".join((ROOT / "agents/implementer.md").read_text(encoding="utf-8").split())
        self.assertIn("imported or copied, never redrawn, a shared part of the design system the target root "
                      "`AGENTS.md` names always imported, never copied", worker)
        checks = ("run the project's type check, lint, and tests of the prototype and the code checks its design system "
                  "names, and show each fix the same way")
        self.assertIn(checks, worker)
        # spec #delivery-show-first, #acceptance-show-first-(small, checked): shown and sent before any check starts.
        # Each publish replaces the whole folder, so every one holds the lane branch's fixes.
        steps = ("answer small notes first, each on its own", "commit it, merge the lane branch in",
                 "build that commit, load its route afresh from the build with no error, publish the built folder",
                 "send the owner the SHA", "Once the last note is shown", checks)
        self.assertEqual(sorted(steps, key=worker.index), list(steps))
        # #acceptance-show-first-checked: one commit, holding every worker's fixes, is published, checked, and recorded.
        for phrase in ("run from your worktree on the mockup file in the lane worktree",
                       "when the owner says yours is the last worker, close the round. Merge the lane branch in, then "
                       "publish, check as above, and record that one commit, skipping only what last ran on that same "
                       "prototype code, again after any fix, then send its SHA"):
            self.assertIn(phrase, worker)
        self.assertIn("Repo tests run in delivery, never during shaping, but for the checks a prototype round runs "
                      "(spec `#delivery-show-first`).",
                      " ".join((ROOT / "skills/implement-spec/SKILL.md").read_text(encoding="utf-8").split()))

    def test_owner_shows_a_prototype_before_its_video_and_publishes_only_the_build(self) -> None:
        # spec #delivery-prototype, #delivery-show-first, #acceptance-prototype-stays, #acceptance-show-first-video: the
        # copy the review service keeps outlives every process of the lane, and all of it is public.
        raw = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        rounds = raw.split("\n- **Prototypes & UI previews**", 1)[1].split("\n- ", 1)[0]
        for phrase in ("--prototype-dir <built folder> <spec path in the lane worktree>`",
                       "never a source folder: every file in it is public",
                       "No review link or reply waits on a video or a check",
                       "register `--prototype <address>` in place of `--prototype-dir`, again after each merge, once it answers",
                       "spawn a recording worker, another `implementer` in its own worktree",
                       "and the mockup file's path in the lane worktree",
                       "every other prototype worker is closed, its last commit merged, tell it that it is the last",
                       "all stand on the one commit you name, whose prototype code is the lane head's",
                       "close a recording worker still at work"):
            self.assertIn(phrase, rounds)
        self.assertIn("remove review rows, which ends the published prototype, stop any prototype you run, and close "
                      "workers, in that order (`#roles-teardown`", raw)

    def test_prototype_data_comes_from_the_products_read(self) -> None:
        # spec #delivery-prototype-data, #acceptance-prototype-read, -read-check, -read-review.
        worker = (ROOT / "agents/implementer.md").read_text(encoding="utf-8")
        for phrase in ("never write by hand what a read returns, and add a read the product lacks to its read code",
                       "names no prototype check, add one: it fails naming each prototype file that writes what a read returns"):
            self.assertIn(phrase, worker)
        self.assertIn("A prototype file that writes by hand what the product's read returns is a blocker naming that file "
                      "and that read (`#delivery-prototype-data`).",
                      (ROOT / "agents/code-reviewer.md").read_text(encoding="utf-8"))

    def test_integrator_works_in_the_lane_worktree_holding_its_branch(self) -> None:
        # ANN-2144 item 5: a branch is checked out in one worktree, so the
        # integrator works where the lane worktree holds it, and the owner writes
        # nothing there while it runs.
        skill = " ".join((ROOT / "skills/implement-spec/SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn("1. Spawn an integrator through `herdr-comms` with `--role integrator` in the lane worktree "
                      "when it holds the integration branch, else in a clean integration worktree. While it runs, "
                      "write nothing in its worktree.", skill)
        self.assertIn("Each writer has a distinct worktree, the integrator the lane worktree when it holds the "
                      "integration branch (step 1)", skill)
        self.assertIn("in the worktree you were spawned in: the lane worktree when it holds the integration branch, "
                      "which you alone write while you run, else a clean integration worktree",
                      " ".join((ROOT / "agents/integrator.md").read_text(encoding="utf-8").split()))

    def test_owner_reports_each_box_problem_to_operator_once(self) -> None:
        # spec #roles-box-problem, #acceptance-box-problem-owner: the owner reports
        # each problem of the box once, apart from the review link that also says it.
        owner = " ".join((ROOT / "agents/orchestrator.md").read_text(encoding="utf-8").split())
        self.assertIn("- Box problems (spec `#roles-box-problem`): a part of the box you or a worker works without "
                      "because it is missing or out of date, such as Stageshow not installed", owner)
        self.assertIn("The first time you meet one, in a worker's report or a step of your own, report it to the "
                      "operator once in its own message, naming the problem and the step that fixes it", owner)
        self.assertIn("besides saying so where this contract says its fallback is said", owner)

    def test_operator_starts_each_lane_under_an_unused_name(self) -> None:
        # spec #lane-record: a lane record's name is never reused, archived included.
        self.assertIn(
            "pick a lane name no open or archived record has (no `<lane name>.toml` in `$(octo-lite-state)/lanes/` "
            "or its `archive/`), so one name is one lane (spec `#lane-record`); `octo-lite-start",
            " ".join(OPERATOR.read_text(encoding="utf-8").split()),
        )

    def test_owner_logs_attempt_line_on_consuming_worker_result(self) -> None:
        # spec #acceptance-lane-log: consuming a worker's result appends one
        # attempt line naming the worker's role, ticket, pane, and commit.
        html = SPEC.read_text(encoding="utf-8")
        row = re.search(
            r'<tr data-anchor="handoff-kind-attempt"><td><code>attempt</code></td>'
            r"<td>(.*?)</td><td>(.*?)</td></tr>",
            html,
        )
        self.assertIsNotNone(row, "attempt row is missing")
        self.assertEqual(unescape(row.group(1)), "A worker's result is consumed.")
        for field in ("<code>role</code>", "<code>ticket</code>", "<code>worker</code> (pane)", "<code>commit</code>"):
            self.assertIn(field, row.group(2))
        owner = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        self.assertRegex(
            owner,
            r"At each hand-off moment, append one line to `<lane record name>\.handoffs\.jsonl`"
            r"\s+beside it, per spec `#handoff-fields`",
        )

    def gate_examples(self) -> dict[str, dict]:
        # The owner's gate lines, read against the spec's gate row and its
        # decision context: every example uses only the gates, verbs, and
        # fields those declare, says why it asks, and gives each answer a line.
        html = unescape(SPEC.read_text(encoding="utf-8"))
        row = re.search(r'<tr data-anchor="handoff-kind-gate">(.*?)</tr>', html, flags=re.DOTALL)
        self.assertIsNotNone(row, "gate row is missing")
        context = re.search(r'<p data-anchor="handoff-gate-context".*?</p>', html, flags=re.DOTALL)
        self.assertIsNotNone(context, "gate decision context is missing")
        fields = {"at", "kind"} | set(re.findall(r"<code>(\w+)</code>", row.group(1) + context.group(0)))
        # The row names each gate value by the human gate it asks at:
        # "<a, or b> for shaping, ..., and <c> for QA approval".
        named = re.search(r'<code>gate</code>, naming one of the two <a href="#gates-list">human gates</a>: '
                          r"(.*?) for shaping, .*?, and (.*?) for QA approval;", row.group(1))
        self.assertIsNotNone(named, "gate row names no gate values")
        gates = {*named.group(1).split(" or "), named.group(2)}
        verbs = re.search(r"<code>verb</code>, the one action \((.*?)\)", row.group(1)).group(1)
        verbs = set(verbs.split(", "))
        owner = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        block = re.search(r"```jsonl\n(.*?)```", owner, flags=re.DOTALL)
        self.assertIsNotNone(block, "gate line example is missing")
        lines = [json.loads(line) for line in block.group(1).splitlines() if line.strip()]
        for line in lines:
            self.assertRegex(line["at"], UTC)
            self.assertEqual((line["kind"], line["event"]), ("gate", "asked"))
            self.assertIn(line["gate"], gates)
            self.assertIn(line["verb"], verbs)
            self.assertTrue(line["link"])
            self.assertLessEqual(set(line), fields)
            self.assertTrue(line["why"])
            for choice in line.get("answers", []):
                self.assertEqual(set(choice), {"answer", "line"})
                self.assertTrue(choice["answer"] and choice["line"])
        return {line["gate"]: line for line in lines}

    def test_owner_makes_each_ask_through_herdr_ask(self) -> None:
        # spec/domains/herdr-transport.spec.html#transport-ask, octo-lite
        # #acceptance-gate-asked-sent-only: the owner makes each ask of the
        # human through herdr-ask, natively first then --sent, else with the
        # message, and appends no asked line by hand; each example names its
        # send; the operator has an owner whose line is missing append it the
        # same way.
        owner = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        self.assertIn(ASK_SEND, owner)
        self.assertNotIn("appended before the ask goes out", owner)
        for line in self.gate_examples().values():
            self.assertRegex(line["sent"], r"^(native|herdr-say) w\d+:p")
        self.assertIn("tell that owner to append the line with `herdr-ask --sent <lane> <fields>`",
                      OPERATOR.read_text(encoding="utf-8"))
        skill = (ROOT / "skills/herdr-comms/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("\n## Make an ask of the human\n", skill)
        self.assertIn("herdr-ask --sent LANE FIELDS", skill)

    def test_owner_writes_one_gate_line_per_ask(self) -> None:
        # spec #acceptance-lane-gate, #handoff-kind-gate: a review link for a
        # choice to answer goes out with one gate line asked: gate answer,
        # verb Answer.
        answer = self.gate_examples()["answer"]
        self.assertEqual(answer["verb"], "Answer")
        self.assertNotIn("qa", answer)

    def test_merge_ask_gate_line_carries_qa_bundle_and_qa_call(self) -> None:
        # spec #acceptance-lane-gate-merge, #handoff-kind-gate: a merge ask for a
        # PR whose QA published its bundle goes out with one gate line asked:
        # gate merge, verb Accept and merge, the QA bundle as its link, never a
        # PR, its QA call in words; a QA-skipped PR has no merge ask (#gates-fix).
        merge = self.gate_examples()["merge"]
        self.assertEqual(merge["verb"], "Accept and merge")
        self.assertIn("QA bundle", merge["link"])
        for line in self.gate_examples().values():
            self.assertNotRegex(json.dumps(line), r"/pull/|/commit/|/compare/")
        self.assertTrue(merge["qa"])
        self.assertNotIn("skipped", merge["qa"])
        self.assertRegex(
            (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8"),
            r"on a merge `qa`, the QA call the merge ask states, in words",
        )
        skill = " ".join((ROOT / "skills/implement-spec/SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn(
            "one merge ask that carries the review result, the PR body's Changelog line, that evidence, and its QA call, "
            "and goes out with its gate line (`agents/orchestrator.md`",
            skill,
        )

    def test_merge_ask_carries_see_it_lines(self) -> None:
        # spec #delivery-see-it, #acceptance-see-it-ask, -open, -pr, -unnamed,
        # -relay, -no-gate: the implementer names each changed screen and
        # state, the owner writes one See it line each after the PR link, the
        # operator relays them, and no reviewer judges them.
        def read(path: str) -> str:
            return " ".join((ROOT / path).read_text(encoding="utf-8").split())

        orchestrator = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        self.assertRegex(orchestrator, r"Approve: <link to the QA bundle>\n  See it: <screen and state, in plain words> "
                                       r"-> <link>\n  ```")
        orchestrator = read("agents/orchestrator.md")
        for phrase in (
            "the PR body and merge ask carry one `See it: <label> -> <link>` line per screen or state it changes",
            "in what the target root `AGENTS.md` says a See it link opens",
            "When it names none, say in plain words where the change can be seen, in place of the link.",
            "A See it line never gates",
        ):
            self.assertIn(phrase, orchestrator)
        self.assertIn("for a ticket that changes a screen, each screen and state it changes, in plain words",
                      read("agents/implementer.md"))
        self.assertIn("A merge ask you relay keeps every See it line the owner sent, without the human asking",
                      read("agents/meta-operator.md"))
        self.assertIn("then the link to its QA bundle, then the PR body's See it lines",
                      read("skills/implement-spec/SKILL.md"))
        self.assertNotIn("See it", read("agents/code-reviewer.md"))

    def test_fix_cycle_one_writer_staying_reviewer_reviewer_starts_merge(self) -> None:
        # spec #delivery-one-writer, #delivery-path, #delivery-review, #delivery-green,
        # #delivery-main-moved, #delivery-single-ticket, #health-notes, #gates-fix,
        # #acceptance-fix-one-writer, #acceptance-fix-batch-pushed, #acceptance-fix-reviewer-stays,
        # #acceptance-fix-delta-direct, #acceptance-fix-reviewer-merges, #acceptance-main-moved-notice; herdr-transport
        # #roles-park; disk #close-worktree-consume: the lane's one writer pushes its own
        # commit, the candidate's reviewer stays through the rounds and starts the merge it
        # clears, the owner closes a worker on its last result, and a merge tells the lanes
        # it puts in conflict.
        def read(path: str) -> str:
            return " ".join((ROOT / path).read_text(encoding="utf-8").split())

        worker = read("agents/implementer.md")
        self.assertIn("Briefed as the lane's one writer, the implementer of a one-ticket lane or of a fix batch (spec "
                      "`#delivery-one-writer`): once your tests pass on your commit, push it onto the lane branch "
                      "yourself as a fast-forward, `git push origin HEAD:<lane branch>`", worker)
        self.assertIn("In a one-ticket lane, first merge main into your branch, the lane's one main merge, so your "
                      "push is the lane's candidate, and mark the PR ready as you push, `gh pr ready <pr>`", worker)
        self.assertIn("A fix batch's implementer sends the pushed commit to the lane's reviewer too", worker)
        self.assertIn("except as the lane's one writer (Rules)", worker.split("## Never", 1)[1])
        self.assertIn("a one-ticket lane's implementer and a fix batch's push their own commit, with no integrator "
                      "(spec `#delivery-one-writer`)", read("agents/integrator.md"))
        reviewer = read("agents/code-reviewer.md")
        for phrase in ("You are the lane's reviewer through its PR's rounds (spec `#delivery-review`)",
                       "its implementer sends you the batch's pushed commit, with no owner between, and you review "
                       "that delta yourself",
                       "A verdict that sends the PR back is no last report (herdr-transport spec `#roles-park`)",
                       "Never write a fix, since you judge no work you produced.",
                       "With the verdict that leaves nothing to fix, when your brief says the PR merges with no merge "
                       "ask and the target's CI runs on it and no capture runs before its merge, start its merge "
                       "yourself, pinned to the head you judged, [set to run once its checks pass]"
                       "(../skills/octo-lite-github/SKILL.md#merge-and-linear-sync)",
                       "otherwise the owner starts it",
                       "- Edit, commit, or push; merge, but by the pinned merge you start (Rules)."):
            self.assertIn(phrase, reviewer)
        skill = read("skills/implement-spec/SKILL.md")
        self.assertIn("one implementer in its own worktree, the lane's one writer, which pushes its own commit", skill)
        integrate = skill[skill.index("## Integrate and advance"):skill.index("## Validation")]
        for phrase in ("An integrator runs only where writers run side by side (spec `#delivery-one-writer`)",
                       "pushes its own commit onto the lane branch as a fast-forward once its tests pass, with no "
                       "integrator and no owner between",
                       "marks the PR ready as it pushes, so its push is the lane's candidate (spec `#delivery-path`)",
                       "Where the lane may not push, fast-forward the lane branch to its commit yourself, "
                       "`git merge --ff-only <commit>` in the lane worktree",
                       "In a lane of several tickets, when an implementer completes:",
                       "4. In the turn the ticket's commit is on the lane branch, by the integrator's report or the "
                       "one writer's own push, close the ticket's implementer"):
            self.assertIn(phrase, integrate)
        finish = skill[skill.index("## Review and finish"):]
        for phrase in ("which a one-ticket lane's implementer makes before its push",
                       "since that reviewer starts the merge where it may (step 3), and its goal covers the PR's "
                       "rounds: it stays the lane's reviewer through them (step 2)",
                       "that start is the lane's reviewer's, with the verdict that leaves nothing to fix, pinned to "
                       "the head it judged and named in that verdict (`agents/code-reviewer.md`, spec "
                       "`#delivery-green`): start none yourself",
                       "4. Close each worker in the turn you take its last result in "
                       "(`spec/domains/disk.spec.html#close-worktree-consume`)",
                       "the lane's reviewer's is the verdict that leaves nothing to fix, once that head's checks have "
                       "passed and the merge it started on it, if any, has ended",
                       "a delta after its close, such as a conflict's resolution, gets a fresh reviewer",
                       "A conflict notice from another lane's owner (spec `#delivery-main-moved`) is such a conflict",
                       "send each conflict notice your merge calls for, to the owner of each other open PR of the "
                       "repository, out of draft, that now conflicts with main, naming your merged PR and the "
                       "conflicting files"):
            self.assertIn(phrase, finish)
        for gone in ("one Herdr integrator", "one integrator", "consumed worker"):
            self.assertNotIn(gone, skill)
        self.assertIn("a code reviewer's verdict that sends its PR back is no last result, since it stays for the "
                      "fix's delta (`spec/domains/herdr-transport.spec.html#roles-park`)",
                      read("skills/herdr-comms/SKILL.md"))

    def test_merge_ask_template_follows_the_spec_example_linking_no_pr(self) -> None:
        # spec #delivery-merge-ask, #delivery-merge-ask-example,
        # #acceptance-merge-ask-summary: the template's lines are the example's,
        # in its order, its approve link the QA bundle, and it links no PR.
        example = unescape(re.search(r'<pre data-anchor="delivery-merge-ask-example"><code>(.*?)</code></pre>',
                                     SPEC.read_text(encoding="utf-8"), flags=re.DOTALL).group(1))
        orchestrator = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        template = re.search(r"- Send the merge ask in this template .*?```text\n(.*?)\n  ```", orchestrator,
                             flags=re.DOTALL).group(1)
        label = lambda text: [line.strip().split(":")[0] for line in text.splitlines()]
        self.assertEqual(label(template), label(example))
        self.assertNotRegex(template, r"https?://|pull/")
        self.assertIn("It links no PR, diff, or commit, naming its PR by number and its head by full sha on the Checks "
                      "line, the head the operator's merge pins to (Merge).", " ".join(orchestrator.split()))

    def test_question_gate_line_carries_why_evidence_and_each_answer(self) -> None:
        # spec #acceptance-lane-gate-answers, #handoff-gate-context: a question
        # with two answers goes out with one gate line asked carrying why it
        # asks, its evidence, and both answers, each with its own line.
        self.assertRegex(
            (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8"),
            r"`why` with every ask, `evidence` when something backs it, and `answers`, one to four, when the human "
            r"answers by choosing, each with its `line` \(spec `#handoff-gate-context`\)",
        )
        answer = self.gate_examples()["answer"]
        self.assertTrue(answer["evidence"])
        self.assertEqual(len(answer["answers"]), 2)

    def test_merge_ask_gate_line_offers_accept_and_merge(self) -> None:
        # spec #acceptance-lane-gate-merge-answer: a merge ask's gate line
        # carries why it asks, its evidence, and the answer Accept and merge
        # with its own line.
        merge = self.gate_examples()["merge"]
        self.assertTrue(merge["evidence"])
        self.assertEqual([choice["answer"] for choice in merge["answers"]], ["Accept and merge"])

    def test_spec_review_gate_line_offers_accept_spec(self) -> None:
        # spec #acceptance-lane-gate-spec-answer: a spec review link goes out
        # with one gate line asked carrying why it asks and the answer Accept
        # spec with its own line.
        spec = self.gate_examples()["spec review"]
        self.assertEqual(spec["verb"], "Review")
        self.assertEqual([choice["answer"] for choice in spec["answers"]], ["Accept spec"])

    def test_operator_forwards_a_worker_result_to_its_owners_lane(self) -> None:
        # spec/domains/herdr-transport.spec.html#acceptance-worker-owner-gone: the
        # operator forwards a worker result to its unreachable owner pane's lane by
        # name and relaunches only a gone, unparked owner.
        self.assertRegex(
            OPERATOR.read_text(encoding="utf-8"),
            r"A worker result sent to you names its unreachable owner pane.*"
            r"forward it with `herdr-say <lane name> <result>`, the lane whose record's `owner` is that pane.*; "
            r"only when no live or parked owner has that name, relaunch fresh.*"
            r"`#roles-park`\), then forward\.",
        )

    def test_owner_and_operator_report_natively_first(self) -> None:
        # spec/domains/herdr-transport.spec.html#transport-native,
        # #acceptance-native-owner-report: the lane owner and the fleet operator
        # report as workers do, natively first, herdr-say only as its fallback
        # under the same confirm and resend rule, never as a choice of the two.
        output = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8").split("\n## Output\n", 1)[1]
        self.assertIn(
            "sent to its recipient as a [report](../skills/herdr-comms/SKILL.md#send-a-report), natively when you run on "
            "Claude and the recipient's pane has a live Claude session, else with `herdr-say`. " + REPORT_ADDRESS + " "
            + REPORT_CONFIRM,
            output)
        self.assertIn(
            "Send an owner your own reports the same way, natively when you run on Claude and that owner's pane has a "
            "live Claude session, else with `herdr-say`. " + REPORT_ADDRESS + " " + REPORT_CONFIRM,
            OPERATOR.read_text(encoding="utf-8"))
        for path in ROOT.glob("agents/*.md"):
            self.assertNotIn("natively or by", path.read_text(encoding="utf-8"), path.name)

    def test_owner_status_carries_its_eta_and_resends_it_when_it_slips(self) -> None:
        # spec #roles-eta, #acceptance-eta-report, #acceptance-eta-slip: every
        # status the owner sends names its next ask of the human as a UTC time
        # with the time from now, how sure, and what could slip it; a later time
        # goes out at once with what moved it.
        output = " ".join((ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
                          .split("\n## Output\n", 1)[1].split())
        self.assertIn("Concise status with exact gate, health, material change, blocker, next action, and ETA (spec "
                      "`#roles-eta`): the time you expect your next ask of the human (review link, answer, or merge "
                      "ask) as a UTC time with the time from now, such as `19:40 UTC, in about 2 h`, how sure you "
                      "are, and what could slip it, most likely first.", output)
        self.assertIn("When that time moves later than the one you last sent, send a report with the new time and "
                      "what moved it.", output)

    def test_claude_roles_report_natively_to_the_pane_session(self) -> None:
        # spec/domains/herdr-transport.spec.html#transport-native: every Claude role
        # contract allows the native send, and the one recipe addresses the target
        # pane's Claude session (#transport-claude-session), never a box-wide name,
        # falling back to herdr-say; every report line points at that recipe.
        # #acceptance-native-timeout: a timed-out send counts as sent, never sent
        # again; its backstop (#roles-goal) is the sender's pane, read when the wait ends.
        # Each states, where it reports, the one step from the target's pane id to that address.
        for path in ROOT.glob("agents/*.md"):
            tools = re.search(r"^tools: (\[.*\])$", path.read_text(encoding="utf-8"), flags=re.MULTILINE)
            self.assertIn("SendMessage", json.loads(tools.group(1)), path.name)
            self.assertIn(REPORT_ADDRESS, path.read_text(encoding="utf-8"), path.name)
        recipe = (ROOT / "skills/herdr-comms/SKILL.md").read_text(encoding="utf-8")
        recipe = recipe.split("\n## Send a report\n", 1)[1].split("\n## ", 1)[0]
        for token in ("herdr-claude-session PANE | jq -r '.messagingSocketPath // empty'", "`uds:<that path>`", "`herdr-say PANE REPORT`",
                      "It counts as sent once Claude reports it delivered to the receiver's inbox or reports it timed out",
                      "a lost result is read from the sender's pane when the owner's wait on it ends"):
            self.assertIn(token, " ".join(recipe.split()))
        for doc in ("agents/orchestrator.md", "agents/meta-operator.md", "skills/implement-spec/SKILL.md", "skills/repo-health/SKILL.md"):
            self.assertIn("herdr-comms/SKILL.md#send-a-report)", (ROOT / doc).read_text(encoding="utf-8"), doc)

    def test_waiter_keeps_one_herdr_wait_on_each_agent_it_sets_to_work(self) -> None:
        # spec/domains/herdr-transport.spec.html#roles-goal, #transport-await,
        # #acceptance-worker-ended,
        # #acceptance-codex-owner-worker-ended, #acceptance-pi-owner-worker-ended,
        # #acceptance-worker-api-error(-resumed), #acceptance-owner-api-error-resumed,
        # #acceptance-worker-moved-unseen: the owner (orchestrator, implement-spec)
        # and the fleet operator send work with herdr-await and link the one wait
        # recipe herdr-comms states (#roles-goal, last sentence): read the screen
        # by name, resume an API-error turn, re-wait --since on one still at its
        # task; no role runs herdr agent wait or a get-based check-in poll.
        recipe = (ROOT / "skills/herdr-comms/SKILL.md").read_text(encoding="utf-8")
        recipe = recipe.split("\n## Wait on an agent\n", 1)[1].split("\n## ", 1)[0]
        for token in ("`herdr agent read <name>`", "`herdr-await <name> continue`", "`stop=send-failed`", "--since <seq>",
                      "on Claude in the background"):
            self.assertIn(token, recipe)
        callers = {
            "orchestrator": (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8"),
            "implement-spec": (ROOT / "skills/implement-spec/SKILL.md").read_text(encoding="utf-8"),
            "meta-operator": OPERATOR.read_text(encoding="utf-8"),
        }
        for path, text in callers.items():
            self.assertIn("herdr-comms/SKILL.md#wait-on-an-agent)", text, path)
            self.assertIn("`herdr-await <", text, path)
            self.assertNotIn("herdr agent get", text, path)
            self.assertNotRegex(text, r"check-in,? reads?", path)
            self.assertNotRegex(text, r"herdr agent wait <", path)
        self.assertIn("never a standing wait on every owner", callers["meta-operator"])
        # #acceptance-await-notice, #acceptance-await-human-typing: an owner on
        # Claude waits by its own task, asking for nothing: its pane decides.
        for path in ("orchestrator", "implement-spec"):
            self.assertIn("on Claude run in the background", " ".join(callers[path].split()), path)
        for path, text in {**callers, "herdr-comms": recipe}.items():
            self.assertNotIn("--notice", text, path)

    def test_the_wait_clause_has_one_source(self) -> None:
        # spec/domains/herdr-transport.spec.html#roles-goal-wait: herdr-comms'
        # spawn order states the clause; each spawner that sends a /goal links it.
        for path in ("agents/meta-operator.md", "agents/orchestrator.md", "skills/implement-spec/SKILL.md",
                     "agents/scientist.md", "skills/herdr-comms/SKILL.md"):
            text = (ROOT / path).read_text(encoding="utf-8")
            self.assertEqual(text.count("whom it waits on"), int(path == "skills/herdr-comms/SKILL.md"), path)

    def test_steward_owns_a_self_improvement_lane_and_directs_no_research(self) -> None:
        # spec #self-improvement-steward, -team, -messages (steward and operator
        # rows), -spend, -cap, -stop, -finish, #acceptance-self-improvement-(owner,
        # no-direction, no-gain, human-stop, status, ask-spend, merge-ask,
        # spec-change, no-keep): the lane owner's steward rule.
        raw = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        owner = " ".join(raw.split())
        steward = " ".join(raw.split("\n- Steward (spec `#self-improvement-steward`", 1)[1].split("\n- ", 1)[0].split())
        for phrase in (
            "shape no spec, file no ticket graph, run no experiment, and never name a hypothesis or an experiment "
            "to a scientist",
            "spawn three scientists, `--role scientist`",
            "`scientist1-<issue key>` to `scientist3-<issue key>` lowercase",
            "each in its own worktree and branch off the lane branch",
            # herdr-transport spec #acceptance-pane-for-life-rule: a live pane is recovered in place.
            "one whose pane is still open you recover in that pane, never a new one",
            "`git merge --ff-only <commit>`",
            "worklane-provider.spec.html#spend)",
            "`GET <the box's evidence address>/lanes`",
            "name the spend so far in every report and every ask you send",
            "No budget caps it",
            "a round ending with no keep",
            "the human's stop the operator relays",
            "`Stop: record the running experiment and start none.`",
            "[Review and finish](../skills/implement-spec/SKILL.md#review-and-finish)",
            "the main number at the baseline and at the champion on the dev and held-out splits, each keep with its "
            "gain and what made it win, and the spend",
            "before the merge ask",
            "close the PR unmerged",
            "naming no PR to merge",
        ):
            self.assertIn(phrase, steward)
        # The stop line it appends carries the spec's stop fields and nothing else.
        line = json.loads(re.search(r'`(\{"at": [^`]*"kind": "stop"[^`]*\})`', steward).group(1))
        row = re.search(r'<tr data-anchor="self-improvement-log-stop">.*?</td><td>.*?</td><td>(.*?)</td></tr>',
                        SPEC.read_text(encoding="utf-8")).group(1)
        self.assertEqual(set(line) - {"at", "by", "kind"}, set(re.findall(r"<code>(\w+)</code>", row)))
        self.assertIn(line["reason"], {"no gain", "human"})
        # Before the finish the scientists make every change; the steward writes only keeps.
        self.assertIn("On a self-improvement lane (Steward) the scientists make every change until the finish", owner)

    def test_steward_opens_the_pr_at_the_first_commit_and_scores_held_out_at_the_finish(self) -> None:
        # spec #self-improvement-finish, -eval, -team, #roles-load,
        # #acceptance-self-improvement-(merge-ask, spec-change, no-keep): the draft
        # PR waits for a commit past main, the champion's held-out number is scored
        # before the PR body, and a spec-altering keep carries its scientist's edit.
        raw = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        steward = raw.split("\n- Steward (spec `#self-improvement-steward`", 1)[1].split("\n- ", 1)[0]
        bullet = lambda name: " ".join(steward.split(f"\n  - {name} (spec ", 1)[1].split("\n  - ", 1)[0].split())
        html = SPEC.read_text(encoding="utf-8")
        finish_spec = " ".join(re.search(r'<p data-anchor="self-improvement-finish"[^>]*>(.*?)</p>', html,
                                         flags=re.DOTALL).group(1).split())
        # A fresh lane branch has no commit past main, so no PR opens on the eval line alone.
        self.assertIn("once the branch holds its first commit past main", finish_spec)
        keeps = bullet("Keeps")
        self.assertIn("Once the lane branch holds its first commit past main, the check the team writes, "
                      "else its first keep, push it and open the draft PR, then push at every keep", keeps)
        self.assertNotIn("Once the log holds its `eval` line, push", keeps)
        finish = bullet("Finish")
        self.assertIn("closes its PR unmerged, if one is open", finish_spec)
        self.assertIn("close the PR unmerged, if one is open", finish)
        # The held-out split is scored at the finish, by the eval's own command, before the PR body.
        self.assertIn("at the finish", html.split('data-anchor="self-improvement-eval"', 1)[1].split("</p>", 1)[0])
        eval_row = re.search(r'<tr data-anchor="self-improvement-log-eval">.*?</tr>', html).group(0)
        self.assertIn("<code>command</code>", eval_row)
        score = ("score the lane branch head on the held-out split with the latest `eval` line's `command`, "
                 "`octo-lite-lock <command>` in the lane worktree")
        self.assertIn(score, finish)
        self.assertLess(finish.index(score), finish.index("Its PR body gives"))
        # A spec-altering keep carries its scientist's edit; the steward sends its review link.
        self.assertIn("carries that spec's edit in the keep's commit, written by its scientist", finish_spec)
        self.assertIn("carries that spec's edit in its commit, written by its scientist", finish)
        self.assertIn("send that spec's review link for acceptance before the merge ask", finish)
        scientist = " ".join((ROOT / "agents/scientist.md").read_text(encoding="utf-8").split())
        self.assertIn("when its change alters a behavior or value a spec of the goal's repository states, "
                      "amend its commit with that spec's edit, written by you", scientist)
        # Each scientist is briefed with the spawn name its log lines, ids, and lookup key on.
        inputs = scientist.split("## Required inputs", 1)[1].split("## Rules", 1)[0]
        self.assertIn("your spawn name, which your log lines' `by`, your ids, and your teammate lookup key on", inputs)

    def test_steward_writes_the_lane_report_and_links_it(self) -> None:
        # spec #self-improvement-report, -finish, -stop, -log-kinds,
        # #acceptance-self-improvement-(report, no-keep, merge-ask): the steward
        # writes the lane's report with the report skill, from the log, and the
        # merge ask, PR body, and close report link it, a PR by its Proof path only.
        raw = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        owner = " ".join(raw.split())
        steward = raw.split("\n- Steward (spec `#self-improvement-steward`", 1)[1].split("\n- ", 1)[0]
        bullet = lambda name: " ".join(steward.split(f"\n  - {name} (spec ", 1)[1].split("\n  - ", 1)[0].split())
        report = bullet("Report")
        # The skill's lane folder and address, its question the fixed one of the lane's report.
        skill = " ".join((ROOT / "skills/report/SKILL.md").read_text(encoding="utf-8").split())
        address = "`<Proof's address>/reports/<lane record name>/<question>/`"
        self.assertIn(address, skill)
        self.assertIn(address.replace("<question>", "self-improvement"), report)
        self.assertIn("`reports/self-improvement/`", report)
        # Written as the owner-side rule says, never restated: one scope-row recipe in the contract.
        self.assertIn("as Research says for a report you write yourself", report)
        self.assertEqual(owner.count("review-host register --slug <issue key, lowercase, hyphen removed>"), 1)
        for phrase in ("once the log holds its `eval` line", "at every keep", "before the stop report",
                       "before the merge ask", "`experiments.jsonl`", "leads with the gain",
                       "`data-answers=\"Let it run, Stop\"`", "is the human's stop",
                       "every report and ask you send links its address",
                       "only its Proof path, `/reports/<lane record name>/self-improvement/`, never the evidence address"):
            self.assertIn(phrase, report)
        # Every log kind and field it reads from is one the spec's log table names.
        html = SPEC.read_text(encoding="utf-8")
        rows = dict(re.findall(r'<tr data-anchor="self-improvement-log-\w+"><td><code>(\w+)</code></td><td>.*?</td>'
                               r'<td>(.*?)</td></tr>', html))
        fields = {f for row in rows.values() for f in re.findall(r"<code>(\w+)</code>", row)}
        for kind in ("eval", "hypothesis", "proposal", "result"):
            self.assertIn(kind, rows)
            self.assertIn(f"`{kind}`", report)
        for field in ("noise", "taught", "unreached"):
            self.assertIn(field, fields)
            self.assertIn(f"`{field}`", report)
        # The human's stop may come on the report; the PR body and close report link it.
        self.assertIn("or a hand-off on the lane's report gives", bullet("Stop"))
        finish = bullet("Finish")
        self.assertIn("and the spend, and links the lane's report", finish)
        self.assertIn("your close report linking the lane's report and naming no PR to merge", finish)

    def test_operator_launches_a_self_improvement_lane_only_on_a_named_goal(self) -> None:
        # spec #self-improvement-what, -goal, -goal-where, -why, -messages (operator
        # row), #acceptance-self-improvement-(launch, no-goal, workbench-goal,
        # human-stop): the human names the goal; the operator launches the lane as
        # any lane, in the goal's repository, asks which goal when none is named,
        # and relays the human's stop to the steward.
        raw = OPERATOR.read_text(encoding="utf-8")
        operator = " ".join(raw.split())
        launch = " ".join(raw.split("\nSelf-improvement lane (spec `#self-improvement-what`", 1)[1].split("\n\n", 1)[0].split())
        for phrase in (
            "only when the human asks you to launch a self improvement lane on a goal it names",
            "never on your own, never on a goal you choose, and never again when one ends, so none is a standing loop",
            "by Lane start in the goal's repository",
            "its brief naming it a self-improvement lane, its goal, and the goal's repository",
            "one question to the human, a shaping ask (spec `#gates-list`), before any lane starts, asking which goal",
            "the goals that repository's `AGENTS.md` declares under `Goals:`",
            "your pick marked",
            "The human's stop goes to its steward by `herdr-say <lane name> <stop>`",
        ):
            self.assertIn(phrase, launch)
        # Lane start is the one launch: no second recipe for this lane kind.
        self.assertEqual(operator.count("octo-lite-start --cwd"), 1)
        # The goals list it offers is the one the spec places in AGENTS.md.
        self.assertIn("under <code>Goals:</code>", SPEC.read_text(encoding="utf-8"))
        # The steward works that goal in that repository, its scientists there too.
        raw = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        steward = raw.split("\n- Steward (spec `#self-improvement-steward`", 1)[1].split("\n- ", 1)[0]
        head = " ".join(steward.split("\n  - ", 1)[0].split())
        self.assertIn("on a lane your brief names a self-improvement lane, its goal, and the goal's repository", head)
        self.assertIn("work that goal in that repository and never another (spec `#self-improvement-goal`)", head)
        team = " ".join(steward.split("\n  - Team (spec ", 1)[1].split("\n  - ", 1)[0].split())
        self.assertIn("each in its own worktree and branch off the lane branch in the goal's repository", team)
        self.assertIn("each briefed with your brief's goal and its repository", team)

    def test_every_skill_a_contract_lists_exists(self) -> None:
        # Each skill in a contract's front matter is octo-lite's own, pinned in
        # the Skillfile, or Spec Chat's, the peer whose skills carry its name.
        pinned = re.findall(r"^github\s+skill\s+(\S+)", (ROOT / "Skillfile").read_text(encoding="utf-8"),
                            flags=re.MULTILINE)
        for path in ROOT.glob("agents/*.md"):
            front = path.read_text(encoding="utf-8").split("---", 2)[1]
            for name in json.loads(re.search(r"^skills: (\[.*\])$", front, flags=re.MULTILINE).group(1)):
                self.assertTrue((ROOT / "skills" / name / "SKILL.md").is_file() or name in pinned
                                or name.startswith("spec-chat-"), f"{path.name}: {name}")

    def test_report_skill_states_the_folder_other_lanes_read(self) -> None:
        # spec #roles-report, #boundary-report, #delivery-notes, #store-research:
        # one folder per question, in the lane's notes or a research folder, its
        # latest pair on top and earlier rounds under round-<n>; the owner and
        # the fleet operator load the skill and spawn the researcher; Proof
        # serves it at /reports/<lane>/<question>/ or /research/<name>/.
        skill = " ".join((ROOT / "skills/report/SKILL.md").read_text(encoding="utf-8").split())
        for token in ("`$(octo-lite-state)/lanes/<lane record name>-notes/reports/<question>/`",
                      "`$(octo-lite-state)/research/<name>/`", "`summary.html`", "`findings.html`",
                      "`round-<n>/summary.html`", 'data-anchor="<id>"', 'data-answers="A, B, C"',
                      "`findings.html#<id>`", "no `data-comment-*` attribute", "slug `operator`",
                      "`<Proof's address>/reports/<lane record name>/<question>/`",
                      "`<Proof's address>/research/<name>/`", "prefers-color-scheme", "no dotfiles"):
            self.assertIn(token, skill)
        researcher = (ROOT / "agents/researcher.md").read_text(encoding="utf-8")
        skills = json.loads(re.search(r"^skills: (\[.*\])$", researcher, flags=re.MULTILINE).group(1))
        self.assertIn("report", skills)
        tools = json.loads(re.search(r"^tools: (\[.*\])$", researcher, flags=re.MULTILINE).group(1))
        self.assertLessEqual({"WebSearch", "WebFetch"}, set(tools))
        for role in ("orchestrator", "meta-operator"):
            text = (ROOT / f"agents/{role}.md").read_text(encoding="utf-8")
            self.assertIn('"report"', text.split("---", 2)[1], role)
            self.assertIn("researcher", text, role)
        self.assertIn("--role researcher --cwd <target main checkout>", OPERATOR.read_text(encoding="utf-8"))

    def test_every_role_part_states_the_two_gates_second(self) -> None:
        # herdr-transport spec #roles-every-role, spec #gates-list,
        # #acceptance-gates-every-role: the every-role part's rules come in the
        # order #roles-every-role links them, the two gates second, from one
        # file no role contract or skill copies.
        html = (ROOT / "spec/domains/herdr-transport.spec.html").read_text(encoding="utf-8")
        order = re.findall(r'href="[^"]*#([\w-]+)"',
                           re.search(r'<p data-anchor="roles-every-role".*?</p>', html, flags=re.DOTALL).group(0)
                           .split("\n")[0])  # its first sentence lists the rules
        rules = (ROOT / "agents/parts/every-role.md").read_text(encoding="utf-8").split("\n\n")[1:]
        self.assertEqual([re.search(r"spec `#([\w-]+)`", rule).group(1) for rule in rules], order)
        self.assertEqual(order[1], "gates-list")
        gates = rules[1].split(" (octo-lite spec")[0]
        for path in [*ROOT.glob("agents/*.md"), *ROOT.glob("skills/*/SKILL.md")]:
            self.assertNotIn(gates, path.read_text(encoding="utf-8"), path)

    def test_burst_offload_rule_and_tracked_operating_model_stay_lean_and_linked(self) -> None:
        # spec #roles-burst-offload, #acceptance-burst-offload-every-role:
        # every-role part, implementer, orchestrator, implement-spec, and the
        # repo-tracked burst-first operating model carry the burst offload
        # rules, link the owning anchor, sit outside agents/*.md role contracts,
        # and contain no em or en dashes.
        spec = SPEC.read_text(encoding="utf-8")
        self.assertIn('data-anchor="roles-burst-offload"', spec)
        part = (ROOT / "agents/parts/every-role.md").read_text(encoding="utf-8")
        self.assertIn("`#roles-burst-offload`", part)
        self.assertIn("`cp -al`", part)
        self.assertIn("0.75 * c", part)
        self.assertIn("`~/.config/annotateanything/qa-runner.toml`", part)
        for rel in ("agents/implementer.md", "agents/orchestrator.md", "skills/implement-spec/SKILL.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("`#roles-burst-offload`", text, rel)
            self.assertNotIn("—", text, rel)
            self.assertNotIn("–", text, rel)
        model = ROOT / "agents/operating-models/burst-first.md"
        self.assertTrue(model.is_file())
        self.assertNotIn(model, list(ROOT.glob("agents/*.md")))
        model_text = model.read_text(encoding="utf-8")
        for token in ("#roles-burst-offload", "fast-worktree", "nm-cas", "cp -al", "qa-runner.toml", "Draft PR",
                      "outlier", "climbing"):
            self.assertIn(token, model_text)
        self.assertNotIn("—", model_text)
        self.assertNotIn("–", model_text)
        self.assertNotIn("—", part)
        self.assertNotIn("–", part)

    def test_pre_ping_video_rule_and_agy_runtime_stay_linked_and_dash_free(self) -> None:
        spec = SPEC.read_text(encoding="utf-8")
        self.assertIn('data-anchor="delivery-pre-ping-video"', spec)
        self.assertIn("&lt;12s", spec)
        transport = (ROOT / "spec/domains/herdr-transport.spec.html").read_text(encoding="utf-8")
        self.assertIn("<code>agy</code>", transport)
        for rel in ("agents/implementer.md", "agents/orchestrator.md", "agents/operating-models/burst-first.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("#delivery-pre-ping-video", text, rel)
            self.assertIn("`<12s`", text, rel)
            self.assertNotIn("—", text, rel)
            self.assertNotIn("–", text, rel)

    def test_operator_launch_example_writes_started_at(self) -> None:
        text = OPERATOR.read_text(encoding="utf-8")
        match = re.search(r"```toml\n(# herdr-spawn printed: .*?)```", text, flags=re.DOTALL)
        self.assertIsNotNone(match, "operator launch example is missing")
        record = tomllib.loads(match.group(1))
        self.assertRegex(record["started_at"], UTC)
        self.assertIn("operator.toml", text)

    def test_production_reality_check_and_live_readback_stay_linked_and_dash_free(self) -> None:
        # spec #delivery-production-reality, #delivery-live-readback:
        # parallel 5-question production-reality check during Draft CI with zero
        # nitpicking, and live post-promote readback gate before closing prod fixes.
        spec = SPEC.read_text(encoding="utf-8")
        self.assertIn('data-anchor="delivery-production-reality"', spec)
        self.assertIn('data-anchor="delivery-live-readback"', spec)
        for rel in (
            "agents/code-reviewer.md",
            "agents/implementer.md",
            "agents/orchestrator.md",
            "agents/parts/every-role.md",
        ):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("#delivery-production-reality", text, rel)
            self.assertNotIn("—", text, rel)
            self.assertNotIn("–", text, rel)
        reviewer = (ROOT / "agents/code-reviewer.md").read_text(encoding="utf-8")
        for token in (
            "new Map()",
            "pg_advisory_lock",
            "SET LOCAL",
            ":6432",
            "unmocked default wiring",
            "100% surface coverage",
            "promote/WIF",
            "Repo-wide invariants",
        ):
            self.assertIn(token, reviewer)
        for rel in ("agents/implementer.md", "agents/orchestrator.md", "agents/meta-operator.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("#delivery-live-readback", text, rel)
            self.assertIn("merged, awaiting live promote readback", text, rel)
            self.assertIn("/api/health", text, rel)
            self.assertIn("usage_events", text, rel)
            self.assertNotIn("—", text, rel)
            self.assertNotIn("–", text, rel)
        self.assertTrue((ROOT / "scripts/octo-canary-drift-sweep").is_file())
        self.assertTrue((ROOT / "systemd/octo-canary-drift-sweep.service").is_file())
        self.assertTrue((ROOT / "systemd/octo-canary-drift-sweep.timer").is_file())

    def test_operator_laws_model_tiering_spaces_hygiene_and_prototype_fidelity_stay_linked(self) -> None:
        spec = SPEC.read_text(encoding="utf-8")
        transport = (ROOT / "spec/domains/herdr-transport.spec.html").read_text(encoding="utf-8")
        self.assertIn('data-anchor="roles-operator-turn"', spec)
        self.assertIn("pure swarm coordinator", spec)
        self.assertIn("never flat hand-rolled HTML", spec)
        self.assertIn("Notes Triage Desk", spec)
        self.assertIn('data-anchor="transport-model-tiering"', transport)
        self.assertIn("gemini-4-neon-high", transport)
        self.assertIn("gemini-4-carbon-high", transport)
        self.assertIn("1 Lane = 1 Space", transport)
        self.assertIn("trustedWorkspaces", transport)

        operator = OPERATOR.read_text(encoding="utf-8")
        for token in (
            "pure swarm coordinator",
            "Never execute hands-on work yourself",
            "strictly 1 pane",
            "gemini-4-neon-high",
            "gemini-4-carbon-high",
            "herdr workspace create",
        ):
            self.assertIn(token, operator)
        self.assertNotIn('--role helper` in `--workspace "$HERDR_WORKSPACE_ID"`', operator)

        orchestrator = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        for token in (
            "1 Lane = 1 Space",
            "Tab 2",
            "real shipped app shell and design system",
            "never flat hand-rolled HTML",
            "Notes Triage Desk",
        ):
            self.assertIn(token, orchestrator)

        reviewer = (ROOT / "agents/code-reviewer.md").read_text(encoding="utf-8")
        self.assertIn("Notes Triage Desk", reviewer)
        self.assertIn("keep PRs unblocked on architectural/cleanliness nits", reviewer)
        self.assertIn("total peak concurrency", reviewer)

        implementer = (ROOT / "agents/implementer.md").read_text(encoding="utf-8")
        self.assertIn("real shipped app shell and design system", implementer)
        self.assertIn("never flat hand-rolled HTML", implementer)
        self.assertIn("<=700", implementer)
        self.assertIn("<3s", implementer)
        self.assertIn("gh pr merge --auto", implementer)
        self.assertTrue((ROOT / "scripts/octo-friction-triage").is_file())
        self.assertTrue((ROOT / "systemd/octo-friction-triage.service").is_file())
        self.assertTrue((ROOT / "systemd/octo-friction-triage.timer").is_file())

        part = (ROOT / "agents/parts/every-role.md").read_text(encoding="utf-8")
        for token in (
            "#roles-operator-turn",
            "#transport-model-tiering",
            "gemini-4-neon-high",
            "gemini-4-carbon-high",
            "#delivery-prototype",
            "never flat hand-rolled HTML",
            "Notes Triage Desk",
            "#roles-complaint",
            "Annoyed:",
        ):
            self.assertIn(token, part)

        for rel in ("agents/implementer.md", "agents/scientist.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("Annoyed: <what, in one sentence>", text, rel)
            self.assertIn("never a form", text, rel)
            self.assertNotIn("—", text, rel)
            self.assertNotIn("–", text, rel)

        comms = (ROOT / "skills/herdr-comms/SKILL.md").read_text(encoding="utf-8")
        for token in ("1 Lane = 1 Space", "gemini-4-neon-high", "gemini-4-carbon-high", "trustedWorkspaces"):
            self.assertIn(token, comms)

        for rel in (
            "agents/code-reviewer.md",
            "agents/meta-operator.md",
            "agents/orchestrator.md",
            "agents/implementer.md",
            "agents/parts/every-role.md",
            "skills/herdr-comms/SKILL.md",
            "spec/domains/octo-lite.spec.html",
            "spec/domains/herdr-transport.spec.html",
        ):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("—", text, rel)
            self.assertNotIn("–", text, rel)


if __name__ == "__main__":
    unittest.main()
