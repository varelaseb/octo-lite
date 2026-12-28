---
name: implement-spec
description: Dispatch delivery of an accepted spec, or one ticket the existing spec already states, through Herdr workers to one PR. The lane owner's route for every repo change.
disable-model-invocation: false
---

# Implement Spec

Be extremely concise. Sacrifice grammar for the sake of concision.
No em-dashes or en-dashes. Ever.

The owner dispatches; it never edits repo files itself. Deliver the complete
spec or ticket on one branch and one PR, to its merge ask, or to its merge
when it needs none (spec `#gates-fix`). Workers
load their `agents/*.md` role contracts and use octo-lite skills as guidance.
Workers are the whole mechanism: no role resolver, loop workflow, journal, or
exact-role gate sits on top of them.

## Inputs

Require:

- canonical spec
- spec issue
- target root `AGENTS.md`

A ticket whose behavior the existing spec on main already states needs no
shaping or new acceptance: that spec's commit on main stands as its accepted
commit, in place of a new receipt, and the ticket is the spec issue (a spec
change goes back to shaping; spec `#delivery-single-ticket`).
The primary issue is the one-node graph: Start step 1 files nothing, and only
filing is skipped. Every worker step still runs: one implementer in its own
worktree, the lane's one writer, which pushes its own commit ([Integrate and
advance](#integrate-and-advance)), and one reviewer. The primary issue stays
open until merge.

In a repo whose specs are Spec Chat's, a ticket that changes a screen its
spec's mockup set does not draw goes back to shaping, which draws it and
returns the spec to review, before any implementer starts. A screen that must
differ from its accepted mockup goes back the same way before the build
differs (spec `#delivery-mockup`).

A processed human **spec acceptance** (page action **Accept spec**, formerly
called Finish review) permits implementation dispatch under the reviewed
canonical spec. Follow `spec-chat/skill/review-spec/SKILL.md` under
`## Remote hosting lifecycle` for review resource lifetime. It does not accept
the implementation PR or approve its merge (spec `#gates-list`).

The tickets are a task graph, not ordered steps. The ready frontier contains
every incomplete ticket whose blockers are complete. Keep Linear titles,
descriptions, relations, assignees, and states aligned with reality throughout.
Send essential absolute source paths in the message body; artifact metadata
alone is insufficient.

The lane owner keeps its lane record current as the lane-record hook in `agents/orchestrator.md` and `spec/domains/octo-lite.spec.html#lane-record` define.

## Start

1. After spec acceptance, file the dependency-linked tickets under the spec
   issue as the target's instructions allow (spec `#delivery-publish`), else keep
   the graph in the local brief: one outcome each, spec anchors, real blockers
   only. Before filing, read the target's changelog convention (file,
   format, which changes get an entry, by default every change its users can
   see) from its `AGENTS.md` or `CLAUDE.md`, or a rule file one of them points
   to; octo-lite names no changelog path or format. When the lane makes a
   change it logs, give the entry to one ticket (spec `#delivery-changelog`).
2. Read the spec, issue, and enough of the graph to identify the first
   frontier.
3. When exploration would remove duplicated implementation work, spawn one
   optional exploration agent through `herdr-comms`. Give it write access only
   to the lane's notes directory, `$(octo-lite-state)/lanes/<lane record name>-notes/`
   (spec `#delivery-notes`). Its deliverable is concise Markdown notes there,
   linked from the relevant tickets.
4. Continue the draft PR the orchestrator opened while shaping, else create the
   integration branch from the target base and open one draft PR early, before
   worker waves push checkpoints, so cloud runners offload static gates, builds,
   and affected tests from the coordinator box (spec `#roles-burst-offload`).
   Push, open PRs, and file issues as the target's instructions allow
   (spec `#delivery-publish`); otherwise the lane stays on local branches and
   ends at a local integration head.
   Put `Closes <issue-key>` lines in the PR body for the spec issue and every
   implementation ticket, and one changelog line: `Changelog: <entry title>`,
   or `Changelog: none: <reason>` when the lane makes no change the
   convention logs or the target declares no convention.
5. Before dispatch, run the spec validator,
   `python3 <spec-chat-shape>/scripts/validate-style.py <repository> <spec-html> <base>`
   ([shape-spec](https://github.com/0xTomDaniel/spec-chat/blob/main/skill/shape-spec/SKILL.md#shape)
   step 5), `<base>` the lane branch's merge-base with main. Repo tests run in delivery, never during shaping, but for the design system's checks a prototype round runs (spec `#delivery-implement`). Run one short cross-source conflict check: does the spec
   contradict another canonical spec, merged main, or an open PR?

## Herdr workers

Use the verified launch path from `herdr-comms`; inspect help only when that
invocation is unknown or changed. Spawn every exploration,
implementation, merge, review-fix worker through Herdr. Prefer background tabs
and fill available capacity from the current frontier.

Spawn every worker into the owner's space, `--workspace "$HERDR_WORKSPACE_ID"`,
named `<role>-<ticket>` lowercase (`implementer-ann-64`; a lane-wide worker such
as the integrator carries the primary issue key), per
`spec/domains/herdr-transport.spec.html#transport-spawn-name`. Close a worker
before reusing its name. Herdr owns session selection. Spawn workers on the session's active runtime
(`runtime` in `$(octo-lite-state)/operator.toml` when set, such as `-- agy` or
`-- claude`, else `-- claude`, at its CLI default model; brief, then `/goal`
ending with the wait clause on Claude or AGY, in the [spawn order](../herdr-comms/SKILL.md#spawn-an-agent));
Codex or pi when the operator explicitly selects it. Keep the worker-specific nuance: every writer still
gets its own worktree, and one writer at a time writes the integration branch:
the integrator where writers run side by side, else the lane's one writer
itself (spec `#delivery-one-writer`).

For each ready ticket:

1. Create a dedicated worktree and branch from the current integration branch,
   provisioning tracked `package-lock.json` packages in `<1s` with
   `fast-worktree <worktree-path> <branch> <integration-branch>`
   (`fast-worktree`'s lockfile-SHA256 `cp -al` CAS cache, falling back to clean
   `npm ci` only when `package-lock.json` SHA256 changes; spec
   `#roles-burst-offload`).
2. Mark the Linear ticket In Progress only when its worker starts.
3. Spawn a Herdr implementer in that worktree, under the `implementer` role
   contract. Prompt it with pointers to the ticket, spec, target `AGENTS.md`,
   optional research notes, integration branch, and relevant prior commits.
   Name the remote test runner the target `AGENTS.md` names, or that it names
   none, for the tests the ticket's change affects: the implementer runs them
   there, else on the box outside the box lock, before it reports its commit
   (spec `#roles-affected-run`). Where specs are Spec Chat's, a commit that
   touches a spec or an ADR also gets the validator of [Start](#start) step 5
   on each spec it touches, `<base>` its merge-base with main, an ADR-only one
   on a spec that links the ADR: name the command in the brief.
   Name the accepted mockup of each screen the ticket changes: its file in the
   spec's mockup set at the spec's accepted commit, and for a
   prototyped screen its prototype's components at that commit as where the
   build starts (spec `#delivery-mockup`).
   Cite each repo-wide rule the ticket bears on by its marked criterion's spec
   and anchor (spec `#roles-repo-wide-rule`); an `AGENTS.md` line is only a
   pointer to it. The brief of the ticket that owns the changelog entry names
   the convention's file, so its implementer writes the entry in the same PR.
4. The contract declares the skills available to it and the bounds it works in.
   A Claude worker loads it with `--agent implementer`; an AGY worker loads its
   generated `--agent` definition; a Codex worker gets it as developer
   instructions from `herdr-spawn --role implementer`.

The worker owns only that ticket, validates it, commits it, and returns the
commit plus terse evidence. It does not update unrelated tickets, and merges
main or pushes only as the lane's one writer ([Integrate and
advance](#integrate-and-advance)).

Use `herdr-say` for commands. It returns only once Herdr has observed the
target change state, so delivery needs no separate acknowledgement. Send each
message that sets a worker to work (brief, resume, repair), or the `/goal`
that follows a brief in the [spawn order](../herdr-comms/SKILL.md#spawn-an-agent),
with `herdr-await <name> <message>` instead, by name, on Claude run in the
background, never `herdr agent wait` yourself, and when that wait ends follow
the [wait recipe](../herdr-comms/SKILL.md#wait-on-an-agent)
(`spec/domains/herdr-transport.spec.html#roles-goal`, `#transport-await`).
Keep messages sparse. A status pointer or commit is better than a recap.

## Integrate and advance

An integrator runs only where writers run side by side (spec
`#delivery-one-writer`). The lane's one writer, the implementer of a one-ticket
lane or of a fix batch ([Review and finish](#review-and-finish) step 2), pushes
its own commit onto the lane branch as a fast-forward once its tests pass, with
no integrator and no owner between: its brief says it is the one writer and
names the lane branch, the PR, whether the lane may push (spec
`#delivery-publish`), and, in a one-ticket lane, that it first merges main into
its branch, the lane's one main merge, and marks the PR ready as it pushes, so
its push is the lane's candidate (spec `#delivery-path`). Where the lane may
not push, fast-forward the lane branch to its commit yourself,
`git merge --ff-only <commit>` in the lane worktree. Its result names the
commit pushed, with its proof (spec `#gates-push-proof`): close it in that turn
(step 4), and go on as [Review and finish](#review-and-finish) says on the
candidate it pushed.

In a lane of several tickets, when an implementer completes:

1. Spawn an integrator through `herdr-comms` with `--role integrator` in the
   lane worktree when it holds the integration branch, else in a clean
   integration worktree. While it runs, write nothing in its worktree.
2. Give it the ticket, worker commit, integration branch, and spec pointers.
3. Have it merge or cherry-pick the worker commit, resolve only integration
   conflicts, run proportionate validation, push the integration branch as
   the target's instructions allow, and send the
   resulting commit to the owner pane as a [report](../herdr-comms/SKILL.md#send-a-report).
4. In the turn the ticket's commit is on the lane branch, by the integrator's
   report or the one writer's own push, close the ticket's implementer, and the
   integrator once its report is taken in, each with
   `herdr-close TAB | tee -a $(octo-lite-state)/lanes/<lane record name>.handoffs.jsonl`,
   whose close removes its worktree (`spec/domains/disk.spec.html#close-worktree-consume`):
   read the worktrees removed and kept from the closed line it shows you
   (`spec/domains/disk.spec.html#close-worktree-line`).
5. Mark the ticket Done only after its change is integrated (and pushed when
   the lane may push). If the merge fails or validation is red, reflect that
   truth in Linear and return the ticket to active work.
6. Recompute the frontier and immediately fill newly available capacity.

One writer writes the integration branch at a time: the integrator, in a lane
of several tickets, else the lane's one writer. Implementers may continue
in parallel on independent frontier tickets.
Each writer has a distinct worktree, the integrator the lane worktree when it
holds the integration branch (step 1); a separate tab in the same checkout is
not isolation. Read-only explorers may share source only
when they do not install dependencies, change branches or generate files there.

Consume completed results at the next owner wake, before optional status work,
and continue integration or the next ready task in that turn. Keep one writer
on the lane's integration branch at a time. Every worker brief names the owner by pane and name,
never by a messaging address ([Send a report](../herdr-comms/SKILL.md#send-a-report)).
The owner waits for the worker's result message, or for its one wait on that
worker to end (`agents/orchestrator.md`).
Record one truthful current state, next action and dependency.
Do not end delivery at startup, dispatch, worker completion or review forwarding.

## Validation

Read target `AGENTS.md` and applicable CI commands before broad validation,
including DB isolation, shard/file concurrency, schema and dependencies.
Do not run parallel destructive suites on one shared DB when CI isolates them.
Every heavy job that executes on the box itself (an on-box full suite, on-box
QA capture, build, recording), yours or a
worker's, runs under the box lock whatever the box's load
(`spec/domains/box-lock.spec.html`): `octo-lite-lock [--cores N] CMD`, which
waits for N CPUs (4 by default), prints its wait, names the commit it starts
on, runs the job on them, and ends as the job did; off-box burst runs (remote
test runners, cloud Draft PR checks, and QA captures backed by
`~/.config/annotateanything/qa-runner.toml` or a target burst runner) execute on
scale-to-zero burst VMs and take no box lock (spec `#roles-burst-offload`). A short job, such as one
test file, a browser check, a recording, an install, or a build of one
package, asks `--short`, so it runs at once beside the full suites and
captures holding the box (spec `#roles-load`; box-lock `#lock-light`).
Where the target `AGENTS.md` names, beside the job's command, a resource, its
number, and the CPUs the job asks for, run
`octo-lite-lock --cores C --cap RESOURCE=N CMD`.
A ticket's head, and a fix batch's, gets only the tests its change affects
(spec `#roles-load`); those are no heavy job and never take the lock. Its
implementer, a ticket's or a fix batch's, reports its commit only once those
tests pass on it, run on the remote test runner the target `AGENTS.md` names,
off the box and under no box lock, else on the box outside the lock, and its
report names the run, where it ran, and its result (spec `#roles-affected-run`,
`#delivery-path`). The lane runs the full suite once, on its final candidate
([Review and finish](#review-and-finish) step 3), and the PR body's validation
names the run on the merge ask's head.
That run is what the target's CI runs on the PR wherever it runs, so the box
runs no copy. Only where it does not run (none, or every job refused before it
starts), the full-suite command the target `AGENTS.md` names runs on the box
as a heavy job (spec `#roles-load`), its output to a file in your scratch
folder.
A heavy job on a candidate head, the box's full suite or a capture its merge
ask needs, adds `--merge`, so it runs ahead of every waiting job that is not;
every other heavy job takes the lock without it (spec `#roles-load-merge`).
Such a job reads the lane's head only as it starts, never a commit fixed as it
lined up: run it in the lane's worktree as `octo-lite-lock --merge SUITE`, and
the lock names the head it starts on. A fix batch that moves the head while it
waits leaves it in line, to run on the new head, so never stop it to line up
again; a fix batch landing after it started on the head before, as the lock
named, stops it, since that head will not merge, and the new head runs what
[Review and finish](#review-and-finish) says (spec `#roles-load-merge`).
Every test, server, and watcher, yours or a worker's, runs as the every-role
part (`agents/parts/every-role.md`, spec `#roles-test-run`) runs one, which
says too what a box with no `octo-lite-lock` does.
A server or watcher (prototype server, review service, dev server) runs outside
the lock, since it would hold its CPUs until it stopped and stall the heavy jobs
behind it on the box.
Every worker brief carries that recipe line, naming the jobs that take the lock,
that the ticket's own tests, the tests its change affects, run outside it, and
that the full suite runs once, on the final candidate, never the worker's
(spec `#roles-load`), links the every-role part for how each run goes (spec
`#roles-test-run`), and names the remote test runner the target `AGENTS.md`
names, or that it names none, for the tests the change affects (spec
`#roles-affected-run`).
On topology failures, stop the owned invalid run and diagnose before retrying.
Reuse passing evidence only for unchanged code and compatible environment
when target rules permit; final-head required checks and integration-sensitive
tests remain required. Repeat or broaden tests only for a change, failure,
unresolved risk or explicit required check, not because a handoff occurred.

## Review and finish

Path, every lane (spec `#delivery-path`): build only after spec acceptance (its receipt, spec `#acceptance-receipt`, or a single ticket's accepted commit, `#delivery-single-ticket`), a receipt naming a decision relayed by Aside only once its signature checks, `gh pr view <pr> --json comments -q '[.comments[].body | select(startswith("Spec acceptance receipt:") and contains("Relayed by Aside"))] | last' | octo-lite-decision-check --spec <full repository path>` exiting zero for each spec you build, the commit it prints the accepted one; on non-zero build nothing on it and send the operator its reason as a [report](../herdr-comms/SKILL.md#send-a-report) (aside spec `#aside-signed-check`, `#aside-signed-fail`); then start each check as soon as the input it checks is ready, never waiting on a step it does not read (steps 1 and 2 below). Overlap never skips a gate or lowers a bar: a check whose input an in-flight change would alter waits for that change alone. Before the merge ask: code review clear and its notes ended by the finish rule (spec `#delivery-finish`); the target's required validation passed; any evidence the target's AGENTS.md requires before a merge ask (for example a QA evidence bundle for changes a person can observe); every failed QA criterion triaged by annotateanything's [owner triage rule](https://github.com/varelaseb/annotateanything/blob/main/docs/specs/jev-capture.spec.html#qa-rules-owner-triage), then ended by the finish rule; then, only for a PR that waits on the human's QA approval (spec `#gates-list`), one merge ask that carries the review result, the PR body's Changelog line, that evidence, and its QA call, and goes out with its gate line (`agents/orchestrator.md`, spec `#handoff-kind-gate`), in that contract's merge-ask template: plain summary lines, then the link to its QA bundle, then the PR body's See it lines of a change a user can see (spec `#delivery-see-it`), every detail in the PR body (spec `#delivery-merge-ask`). A fix PR, or one whose QA the target's QA rules skip, gets no merge ask: it merges once review is clear and required checks pass (spec `#gates-fix`, step 3). A merge ask covers its whole issue (spec `#delivery-finish`): in-scope work that cannot be done before merge is named, with why, to the operator pane (`pane` in `$(octo-lite-state)/operator.toml`) as a [report](../herdr-comms/SKILL.md#send-a-report), asking whether to cut it, a shaping ask (spec `#gates-list`), in place of the merge ask. A merge ask never goes out ahead of a step it needs.

As soon as a capture or recapture of the PR publishes its bundle, run `qa down <owner>/<repo>#<n>` before your next step (spec `#delivery-qa-down`); only a recapture brings an environment back, and it goes down again once that recapture publishes its bundle.

The merge ask lists, in its PR body, each failed criterion with the bundle row's `evidence_state`, its `decision_source` and judged head, its triage, by annotateanything's [owner triage rule](https://github.com/varelaseb/annotateanything/blob/main/docs/specs/jev-capture.spec.html#qa-rules-owner-triage), its cause or reason, and its outcome, the end the finish rule gives it (spec `#delivery-qa-triage`); one the rule files is also listed under `## Review notes`, tagged with its category and its consequence as a review note is, so the lane closer files it with its Health label.

1. Once every ticket is integrated, have the integrator merge main into the
   lane branch, the lane's one main merge, which a one-ticket lane's
   implementer makes before its push ([Integrate and advance](#integrate-and-advance)):
   the head that leaves is the candidate. Main goes in earlier only when a conflict with it or a change on
   it blocks a ticket, later only on a conflict with the lane branch
   ([Human acceptance callback](#human-acceptance-callback)). As the first
   candidate starts, mark the PR ready, `gh pr ready <pr>`, so the target's CI
   runs on each candidate what it runs on a PR about to merge (spec
   `#delivery-path`). On the candidate start at once: the target's CI on the
   PR, the target's other required validation ([Validation](#validation)),
   any capture the target requires before a merge ask, and a fresh reviewer
   through `herdr-comms` with `--role code-reviewer`, the lane's one full
   review, briefed with the PR, so it reads the head's checks where CI runs,
   the integration branch, its base, the spec and scope, and
   each changed screen's accepted mockup and prototype components as the
   implementer briefs name them, to send its verdict to the owner pane as a
   [report](../herdr-comms/SKILL.md#send-a-report). The brief names no review
   command or skill: the verdict policy, and how it runs what it judges, is the
   `agents/code-reviewer.md` contract alone. The brief says too whether the PR
   merges with no merge ask (a fix PR, or one whose QA the target's QA rules
   skip, spec `#gates-fix`) and whether a capture runs before its merge, since
   that reviewer starts the merge where it may (step 3), and its goal covers
   the PR's rounds: it stays the lane's reviewer through them (step 2).
   As each candidate head is pushed, start one wait on its checks as a
   background task of your own, `gh pr checks <pr> --watch --fail-fast`, once
   the head's checks are listed; where CI does not run, the box's full suite
   run on the final candidate (step 3) is that wait (spec `#delivery-green`).
   A one-shot run (the box's full suite, QA capture, recording,
   production-size proof) never runs on a head before a candidate (spec
   `#delivery-path`).
2. Every finding on one head, the verdict's blockers and its notes marked
   `Fix in this PR`, the suite's failures, the capture's code faults, and your
   own, goes into one fix batch: one fix branch and worktree, one implementer
   through `herdr-comms` briefed with the accepted spec, the current diff, the
   findings, not the history, its round, and the lane's reviewer's pane, the
   lane's one writer, and one push, its own ([Integrate and advance](#integrate-and-advance)).
   The batch's brief names the remote test runner the target `AGENTS.md`
   names, or that it names none, as every implementer brief does ([Herdr
   workers](#herdr-workers) step 3, spec `#roles-affected-run`).
   Blockers send the PR back for fix rounds until review finds none, with no
   cap, counted over the whole PR, so neither a main merge nor the merge ask
   restarts the count (spec `#delivery-review`): the first a fix batch, the
   second a fresh step-back pass toward the simplest design that meets the
   spec, not another patch, each later one a fix batch, its implementer's
   brief naming its round. With no blocker,
   the notes marked `Fix in this PR` still go in one last batch, which is no
   fix round (spec `#health-notes`). A batch's head, or a later main merge's,
   is a candidate too: the lane's reviewer, or a fresh one once it is closed
   (step 4), reviews only its fix delta or conflict
   resolution (base = the last reviewed head) plus the surface it touches,
   starting as the batch's implementer sends it the pushed commit, with no
   owner between them (spec `#delivery-review`), or as you send it a main
   merge's head, while the target's CI runs on it and the capture as the
   target's QA rules decide; never re-review
   unchanged code. A verdict that sends the PR back is no last result: keep
   your wait on that reviewer, `herdr-await --since <seq> <name>` ([wait
   recipe](../herdr-comms/SKILL.md#wait-on-an-agent)), and close it only as
   step 4 says. A commit that only renames or renumbers, such as a
   migration renumbered after main moved, gets the required checks and no
   review. Only a blocker whose only fix changes the behavior or scope the
   accepted spec states stops the rounds: it goes back to shaping, the spec's
   review link naming that change (spec `#gates-list`); no other blocker goes
   to the human. In-scope work the verdict names as not doable before
   merge gets no fix round: it goes to the ask before it is cut, as the path
   above says. List every other note, tagged as the reviewer
   gave it, in the PR body under `## Review notes`; they are
   filed at lane close by the [filing rule](../repo-health/SKILL.md#filing-rule).
   Never park a confirmed defect or implicitly waive a failed required
   check. If the same attempt makes no progress, diagnose or route the
   concrete unresolved blocker through the repo-approved path while
   independent tasks continue.
3. The full suite checks the head the lane would merge: the box runs it once,
   on the final candidate, the candidate whose review leaves nothing to fix,
   starting as that verdict arrives, never once per fix round (spec
   `#delivery-path`). Where CI runs, that run is CI's on the PR, running
   since the push (step 1); where it does not, start
   `octo-lite-lock --merge SUITE` in the lane worktree ([Validation](#validation))
   as a background task of your own, its output to a file in your scratch
   folder, the head's wait (spec `#delivery-green`).
   Act on a head's checks the moment they end, and only on that head (spec
   `#delivery-green`). A fix PR, or one whose QA the target's QA rules skip:
   as soon as its review is clear and every other step is done, start its
   [merge set to run once checks pass](../octo-lite-github/SKILL.md#merge-and-linear-sync),
   pinned to its head, by the recorded command there, as a background task of
   your own, so it merges or queues the moment they pass, with no receipt, then
   report the merge (spec `#gates-fix`); where CI does not run, that command
   starts the box's run on that head too, one chain, and with that run already
   passed, merge pinned at once. Where the target's CI runs on the PR and no
   capture runs before its merge, that start is the lane's reviewer's, with
   the verdict that leaves nothing to fix, pinned to the head it judged and
   named in that verdict (`agents/code-reviewer.md`, spec `#delivery-green`):
   start none yourself, and once the PR reads merged, report the merge. Every other PR: its merge ask goes only once
   checks passed on the head it names, its PR body naming that run, never
   while they run. A batch pushed later gets its own wait (step 1), and the
   old chain's pinned merge refuses the moved head. Keep the spec
   issue open until human review or repository automation closes it.
4. Close each worker in the turn you take its last result in
   (`spec/domains/disk.spec.html#close-worktree-consume`): an implementer's is
   its commit on the lane branch; the lane's reviewer's is the verdict that
   leaves nothing to fix, once that head's checks have passed and the merge it
   started on it, if any, has ended; a verdict that sends the PR back is no
   last result, since it stays for the fix delta
   (`spec/domains/herdr-transport.spec.html#roles-park`, spec
   `#delivery-review`), and a delta after its close, such as a conflict's
   resolution, gets a fresh reviewer. Close with
   `herdr-close TAB | tee -a $(octo-lite-state)/lanes/<lane record name>.handoffs.jsonl`,
   which also ends its detached processes, removes its worktree, and appends its
   closed line and shows it to you, naming the worktrees it removed and kept
   (`spec/domains/herdr-transport.spec.html#transport-close-line`,
   `spec/domains/disk.spec.html#close-worktree`). A worker you
   would keep idle through a long wait (human gate, another lane) is parked
   instead, never a consumed one:
   `herdr-close --park <pane> >> $(octo-lite-state)/lanes/<lane record name>.handoffs.jsonl`;
   `herdr-say <name>` resumes it.

Return the PR, integrated tickets, validation, review result, and any truthful
remaining blocker.

## Human acceptance callback

A PR that waits on the human's QA approval (spec `#gates-list`) merges on its
delivered-work receipt, never on a message's words (spec `#acceptance-receipt`):
for an Accept and merge hand-off on its QA evidence you record it; a go the
fleet operator relays it records and names to you (spec `#gates-chat-acceptance`).
Load `octo-lite-github` and merge that head at once by its
[merge check](../octo-lite-github/SKILL.md#merge-and-linear-sync), never merging
main first, and verify post-merge Linear sync; a repo with a merge queue takes
the merge as a queue entry. When the merge or queue refuses the head, for a
conflict (main goes in) or a failure on the combined build (a fix batch), the
head that leaves merges under the same go, with no fresh ask (spec
`#gates-merge-check`). A conflict notice from another lane's owner (spec
`#delivery-main-moved`) is such a conflict: have an integrator merge main at
once, its resolution reviewed as a fix delta is ([Review and
finish](#review-and-finish) step 2), under the same go.
Failed required checks still block merge until fixed or durably waived through
a repository-approved path.

The merge completes the worklane only once the PR reads merged, a queue entry
watched until it merges or the queue refuses it (the head then changes, as
above): reconcile the PR and worklane state together,
reconcile the primary Linear issue to Done, send each conflict notice your
merge calls for, to the owner of each other open PR of the repository, out of
draft, that now conflicts with main, naming your merged PR and the conflicting
files, as `agents/orchestrator.md` says where the lane closes (spec
`#delivery-main-moved`), file the PR's review notes by the
[filing rule](../repo-health/SKILL.md#filing-rule), tear down in the close order of
`agents/orchestrator.md` (conflict notices first, review rows before any worker
close, lane record archived last; spec `#roles-teardown`), and stop.
