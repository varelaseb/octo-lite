---
name: herdr-comms
description: Spawn Herdr agents and send them messages, over native Herdr.
---

# herdr-comms

Thin wrappers over native Herdr. Herdr itself owns the transport; these
exist only for the failure modes it leaves to the caller, for parking an
idle Claude agent so it holds no memory while it waits, for replacing an agent
with one on another runtime, and for reloading a running Claude agent, each in
its own pane.

Every wrapper acts only in the caller's Herdr session,
`${HERDR_SESSION:-default}`: pane, tab, and space ids repeat across sessions.
`octo-lite-state` prints the caller's session state directory, holding `lanes/`
(lane records, hand-off logs, notes, `archive/`), `operator.toml`, and
`operator.handoffs.jsonl` (`spec/domains/herdr-transport.spec.html#session-state`).

## Spawn an agent

```
herdr-spawn --workspace ID --name NAME --label LABEL --cwd DIR --role ROLE \
  -- claude    # default
herdr-spawn --workspace ID --name NAME --label LABEL --cwd DIR --role ROLE \
  -- agy       # Antigravity CLI (Neon High for meta-operator; Carbon High for peers; --agy-model for light work, below)
herdr-spawn --workspace ID --name NAME --label LABEL --cwd DIR --role ROLE \
  -- codex     # non-default alternative
herdr-spawn --workspace ID --name NAME --label LABEL --cwd DIR --role ROLE \
  -- pi        # non-default alternative
```

Spaces follow `1 Lane = 1 Space` (`spec/domains/herdr-transport.spec.html#transport-lane-space`): the operator workspace (`wD`) holds strictly 1 pane, and every new lane gets its own dedicated workspace (`octo-lite-start` or `herdr workspace create --label "<short lane name>" --no-focus`, closing the empty seed tab and tearing down via `herdr-close <workspace>`). A lane worker spawns into `--workspace "$HERDR_WORKSPACE_ID"` named `<role>-<ticket>` lowercase (`implementer-ann-64`; Draft PR reviewer as Tab 2; numbered `scientist1-ann-64` when several share a role, dropping the number for `--role`). A pane never moves between spaces: Herdr rewrites its ids.

Spawn bare, then send the brief, then its `/goal`
(`spec/domains/herdr-transport.spec.html#transport-spawn-bare`): the brief with
`herdr-say`, then `/goal GOAL` with `herdr-await` when you wait on the agent
(below), else `herdr-say`. Claude takes the goal in while it works on the
brief, as AGY does with its `/goal` command, so it never acts on its goal
before it has read its brief, and your wait starts with the goal. An agent
given no `/goal`, as a Codex or pi agent with none, gets its brief with
`herdr-await` when you wait on it, else `herdr-say`.
Nothing follows the runtime: with an inline prompt, `herdr agent start` times
out waiting for readiness.

Every `/goal` ends with this wait clause, verbatim, so a rightful wait meets it
(`spec/domains/herdr-transport.spec.html#roles-goal-wait`): Claude's goal check
reads only the condition and the conversation.

```
; or met at a stop whose last message names whom it waits on and for what: the human on an ask it sent, the operator, another lane, or for a worker its owner or a teammate; never at a stop while a worker of its own works unawaited
```

One tab, one pane, one agent, at an explicit worktree. Prints:

```
name= role= tab= pane= cwd= contract= provider_session_id= operating_model= [model=]
```

The runtime comes from the agent definition and each CLI's own defaults, except on `agy` (`spec/domains/herdr-transport.spec.html#transport-model-tiering`), where `herdr-spawn` and `octo-lite-start` pin `--model gemini-4-neon-high` for `meta-operator` and `--model gemini-4-carbon-high` for every peer unless `--agy-model MODEL` names another: light work may run on Gemini Helium by `--agy-model` without asking the human, any other model only on human request. `herdr-spawn` registers a Helium name `agy` does not list, so name it and nothing else (`#transport-model-unlisted`).
A Claude resume runs on the box's model setting, given as `--model`, which
`model=` names (`spec/domains/herdr-transport.spec.html#transport-resume`).

`--role` is not just a label. A Claude agent loads its own contract through
`--agent ROLE`, which `herdr-spawn` passes with `--name NAME`, so Claude's own
session list names it as Herdr does. An AGY agent pre-registers `--cwd` in
`~/.gemini/antigravity-cli/settings.json` (`trustedWorkspaces`) and loads a
generated custom
main-agent file in `~/.gemini/config/agents/` carrying `every-role.md`, its
scratch path, any operating model, and the role contract body stripped of
Claude frontmatter, launched with `--dangerously-skip-permissions --model ... --agent`.
Codex has no custom-agent file, so the contract at `~/.claude/agents/ROLE.md`
is the `developer_instructions` of a profile of the agent's own, generated as
AGY's file is, `~/.codex/octo-lite-SESSION-NAME.config.toml`, launched with
`-p octo-lite-SESSION-NAME`. It binds at the developer layer and the agent waits for its brief; a contract sent as a prompt is worked as a
task. Pi has neither, so it gets the contract file through
`--append-system-prompt FILE`. The output reports `contract=` so a silent miss
is visible.

Every start, resume, and reload, under any role or none, also hands the agent
octo-lite's every-role part, `agents/parts/every-role.md` in the clone
`herdr-spawn` runs from (`spec/domains/herdr-transport.spec.html#roles-every-role`),
ahead of any operating model and by the same hand-over: Claude first in its one
temporary `--append-system-prompt-file`, Codex first in its profile's
`developer_instructions`, pi as the first `--append-system-prompt FILE`.

`--operating-model FILE` is optional: which model the spawn hands, and which
given file it keeps, follow
[operating model](../../spec/domains/herdr-transport.spec.html#roles-operating-model).
The agent gets the file's text as origin's `main` holds it now, fetched by the
spawn; stderr says when that fetch fails, when the file is handed as its clone
changed it, and when no model is handed, with the command that records one.
Claude gets it after the part in that one file, Codex gets it ahead of the
contract in its profile, pi gets `--append-system-prompt FILE`, a
copy in its scratch folder, ahead of the contract's. The output's `operating_model=` names the one handed,
or `none`.

A `--cwd` checked out on `main` that lacks commits its origin has, or holds
uncommitted changes, is named on stderr with the `fast-worktree` command that
gives the agent a current one
(`spec/domains/herdr-transport.spec.html#transport-spawn-stale`).

A new tab gets the Herdr server's environment, so the spawn always exports the
caller's `HOME` into it. The agent and every child it spawns keep the caller's
home: git identity and sessions.

Each start, resume, and reload gives the agent its
[scratch folder](../../spec/domains/disk.spec.html#scratch-folder).

Codex runs with `--no-daemon`, so its thread and commands live in the tab's own
process tree, not the shared app-server that outlives the tab.

It wraps `herdr tab create` and `herdr agent start`, and handles three things
those leave to the caller:

- A freshly created pane is not yet at a shell prompt. Herdr reports
  `agent_pane_busy`; only that code is retried, with backoff.
- An agent that opens its trusted-folder dialog makes `agent start` report
  `agent_not_ready`. That is a started agent waiting on a keystroke, not a
  failure.
- The dialog is answered at the **pane**, never blindly. A blocked agent refuses
  agent-level input, and the highlighted row may be `No, exit`, where a bare
  Enter kills the agent being spawned. The selection is moved onto the trust
  option and verified before confirming. Codex's review of new or changed hooks
  is answered only by going on without trusting them, else the spawn fails
  naming it (`spec/domains/herdr-transport.spec.html#transport-spawn-fail`).

Any failure closes the tab, so a failed spawn never leaves an orphan.

`--resume SESSION` (Claude only) resumes a parked agent by
`spec/domains/herdr-transport.spec.html#transport-resume`; its argv is
`assets/herdr-spawn`'s:

```
herdr-spawn --pane PANE --name NAME [--role ROLE] [--operating-model FILE] --resume SESSION -- claude
```

`--pane PANE` starts the agent in that pane, at its shell prompt, in place of
a new tab: no tab; it clears the pane's screen first and answers a dialog
there only until the agent reports its status
(`spec/domains/herdr-transport.spec.html#transport-spawn-fail`). A pane still
holding a Claude, running or stopped, is refused, naming that Claude's process
and state (`#transport-resume`). The pane, its tab, and its space keep their ids, so
the lane record, review rows, and briefs naming it still reach the agent. Only
one whose pane Herdr no longer has, as when its tab was closed, resumes in a
new place: an owner through `octo-lite-start --cwd WORKTREE --name LANE
--resume SESSION`, in a new lane space, a worker through `herdr-spawn
--resume` in the caller's space. `herdr-say` does all of it for you; see below.

After a box restart, `octo-lite-start --restore`, which octo-lite's Herdr
plugin runs, resumes in its pane each Claude agent `herdr-spawn` started that
`herdr-close` neither closed nor parked, each with the operating model it ran
with (`spec/domains/herdr-transport.spec.html#transport-restart`).

## Close an agent or a lane space

```
herdr-close TAB
herdr-close SPACE
herdr-close --leftovers
```

The teardown step. An id with a colon (`w5:t2`) is a tab, one without (`w5`) is
a space. Closes it, then sends TERM to every process its agents started,
detached ones and those whose environ names no tab included, proven as
`spec/domains/herdr-transport.spec.html#transport-close-own` says, never one
another agent or the box started, and ends whole each
`herdr-await` of the caller's own pane on an agent in it, by name or pane id,
read from `herdr agent list` before the close, sending no message (a Claude
caller's wait prints `closed by its caller`): you closed it, so no stop reads
as news of an agent spawned again under the same name
(`spec/domains/herdr-transport.spec.html#transport-close-waits`).
Then it removes the scratch folder of each agent in it, a parked one's
included, the TMPDIR of each process it tags, read before the close, each one
`spec/domains/disk.spec.html#scratch-end` does not keep. Ids repeat across
sessions and that read takes every session's processes, so it also reads the
folder of another session's agent under the same ids, whose own folder that
agent keeps; an agent spawned again under the name of one whose tab is still
open shares the folder, as the Herdr server may, and keeps it too. One it
closed still running at 5s keeps none.
An agent spawned before scratch folders has none, so its close removes nothing
(`spec/domains/disk.spec.html#scratch-end`, `#acceptance-disk-own-only-rule`).
It also removes the worktree each pane in it works in, a parked agent's
included, by the working folder `herdr pane list` gives the pane before the
close, with `git worktree remove`, never forced. Which worktrees it keeps:
`spec/domains/disk.spec.html#close-worktree`.
Another caller's wait on it ends as gone at its bound. Parking (below) closes
nothing. Run it from outside
what it closes: the spawner closes a tab, the operator closes a finished lane's
own space, or only its owner tab when the lane started in a shared space.
Prints one closed hand-off line (`at kind tab|space close_rc killed removed
kept`, the last two the worktrees it removed and kept;
`spec/domains/herdr-transport.spec.html#transport-close-line`) and exits with
the close status. An owner closes a worker in the turn it takes in the
worker's last result, never parking it; a code reviewer's verdict that sends
its PR back is no last result, since it stays for the fix's delta
(`spec/domains/herdr-transport.spec.html#roles-park`). Closing it, the owner
appends that line to the lane's hand-off log and reads it itself,
`herdr-close TAB | tee -a "$(octo-lite-state)/lanes/<lane>.handoffs.jsonl"`, so
a worktree its own close removed never reads as vanished
(`spec/domains/disk.spec.html#close-worktree-line`).

A close or a park also starts, apart, the age-out of your own scratch folder,
your `TMPDIR` when that is one: each folder or file at its top unchanged for 2
days that no live process has, or a folder under it, as its working folder or
`TMPDIR`, goes whole. It never delays the close or adds to its output
(`spec/domains/disk.spec.html#scratch-age`).

`herdr-close --leftovers` ends what agents closed earlier left running, by the
same proof, in every session, a parked agent's processes kept
(`spec/domains/herdr-transport.spec.html#transport-close-leftovers`). Prints
`<pid> <scratch folder> <command>` for each process it ended; closes no tab,
removes no file. Exit 69: Herdr did not say which agents are open, nothing
ended. Exit 71: one it names on stderr outlived its kill.

## Park an idle agent

```
herdr-close --park PANE >>"$lanes/<lane>.handoffs.jsonl"
```

`$lanes` is `$(octo-lite-state)/lanes`
(`spec/domains/herdr-transport.spec.html#transport-park`). Reads the Claude
session of PANE, a pane of the caller's session, by `herdr-claude-session`
(below), ends that Claude and every process under the pane's shell (its
`shell_pid` from `herdr pane process-info`): what the agent ran in its
terminal, its waits among them, but its recorded runs. The caller's own waits
on it end first, sending no message. Its recorded runs, each one it started by
its own record (the every-role part's recipe) and still waits on, a test, a box
lock job in line, or a [merge set to run once checks
pass](../octo-lite-github/SKILL.md#merge-and-linear-sync), run on with all
under them, a job in line keeping its place. Once
one ends, the park's teller sends PANE, by `herdr-say`, one message naming its
command, its folder, and its output file, which resumes the agent while
parked (`spec/domains/herdr-transport.spec.html#transport-park-test`); closing
the tab ends the runs and the teller and sends nothing. It closes nothing: the pane stays at its shell prompt in
its tab and space under its id, the agent's scratch folder stays, and what the
agent started apart from its terminal, as the every-role part starts a
server, runs on until the tab closes. Herdr then lists no agent in
the pane. Prints one parked line
(`spec/domains/octo-lite.spec.html#handoff-kind-parked`) on
stdout and nothing else. The role is the session record's, else the one a
worker's spawn name `<role>-<ticket>` carries, a numbered one's with its number
dropped (`scientist1-ann-64`: `scientist`). The parker appends the line: the
operator for an owner, the owner for a worker. An agent Herdr does not report
idle is refused with exit 75, a Codex or pi agent (no Claude session file) with
65; nothing is ended. A Claude still alive, running or stopped, after the
park's kill fails the park with exit 71 naming PANE and no parked line
(`spec/domains/herdr-transport.spec.html#transport-park`).

A park also frees the installed packages of the agent's own lane worktree:
the `node_modules` folders Git ignores in the worktree it works in, only when
that is a Git linked worktree, off its repository's main branch (the one
`origin/HEAD` names, else `main`), that no live process but the pane's shell
has, or a folder under it, as its working folder or `TMPDIR` once the agent
has ended. A main checkout, an install clone, and a
worktree another agent, a server the parked one left running, or a run it
kept works in keep theirs, and every other file stays. The resumed agent links main's again or
installs its own, as the every-role part's packages rule says
(`spec/domains/disk.spec.html#park-resume`).

## Replace an agent

```
herdr-close --replace PANE [--name NAME] [--role ROLE] [--cwd DIR] \
  [--operating-model FILE] [--agy-model MODEL] -- claude|codex|pi|agy
```

Moves a lane agent, idle, out of quota, stopped, or exited, to another runtime
or model in its own pane
(`spec/domains/herdr-transport.spec.html#transport-replace`). Never close its
tab for that: a close removes its worktree. Prints `herdr-spawn`'s line; then
send the brief, then the goal, as after any spawn. A working agent is refused
with exit 75; the caller's own pane, an agent with no name or role on
record or given, or a name Herdr would not take, with 65; nothing is ended. After a failed start, run it again.

## Reload an agent

```
herdr-spawn [--cwd DIR] [--operating-model FILE] --reload [--now] PANE LAST FIRST
```

Replaces a running Claude agent with a fresh session in its own pane
(`spec/domains/herdr-transport.spec.html#transport-reload`), as the operator
reset (below) does for the fleet operator. An agent runs it on its own pane,
`"$HERDR_PANE_ID"`, as the last step of a turn: it returns at once and goes on in a session of its own, so it outlives
the Claude it ends. Once the agent has gone quiet, idle for ten minutes at one
Herdr state with nothing typed into its prompt, it sends LAST, which asks for
the hand-over, by `herdr-say`. Any message the agent is sent, or text typed into
its prompt, starts the ten minutes again, so it never starts while a human is
in dialogue with it; Claude's own suggestion, drawn dim, is nothing typed. When
the agent took anything in after LAST, a peer's message or a background task's
notice included, as its transcript shows, or, for AGY, Herdr's number of its
last change of state, LAST is sent again. Once
the agent is idle again with nothing typed, it ends that Claude at once (TERM
to the pid of the pane's Claude session), so nothing reaches it after that
check to be lost with it; until the fresh start, a send to the pane fails at
its sender. It then goes on as a spawn into the pane in place of a new tab: it
waits up to a minute until Herdr, which holds an ended agent's name a while,
finds no agent in the pane, brings the box current (the after-pull step), and
starts Claude fresh there under the name it settled before it returned, the
role (its transcript's latest `agent-setting`), and goal (its
latest `goal_status`; none once met or failed), then sends FIRST, then
`/goal GOAL`. That name, printed as `reload name= pane=`, is Herdr's own for the
agent, else one Herdr accepts and no other agent holds, given to the running
agent at once; which one, and what role an operator with none gets:
`#transport-reload`. A start that fails once that Claude has ended resumes the
old conversation in the pane and tells it why; with no agent back there, it
tells the fleet operator, else shows a Herdr notification. The
pane keeps its id, so no record naming it changes. The old session's
background tasks, its waits included, end with it, and its conversation stays
in its transcript, unread by the fresh session. A pane with no Claude session
(Codex, pi) is refused with exit 65, nothing ended. A LAST send that does not
exit 0 ends the reload, the agent kept as it was.

`--now` is for a reload a human asks for, run from any shell of the box: it
waits only until the agent is idle with nothing typed into its prompt, never
the ten quiet minutes. A pane whose Claude sent its conversation to a
background session is brought home first: the reload stops that background
session, its conversation kept, ends the pane's Claude, and resumes that
conversation in the pane, so the hand-over comes from the conversation that
ran.

The fresh session's operating model is the file `--operating-model` names,
else the old Claude's, read from its process before it ends, never the
caller's (`spec/domains/herdr-transport.spec.html#transport-reload`,
`#roles-operating-model`), so a reload run from a shell carrying none keeps
the agent's.

```
octo-lite-start --reload-operator [--now] [--operating-model FILE] [CHANGE]
```

The operator reset (`spec/domains/herdr-transport.spec.html#transport-operator-reset`).

## Find a pane's Claude session

```
herdr-claude-session PANE
```

The one lookup every reader of a pane's Claude session shares, listed once in
`spec/domains/herdr-transport.spec.html#transport-claude-session`.
Prints one JSON line: Claude's own record
`~/.claude/sessions/<pid>.json` plus `transcript`, the path of
`~/.claude/projects/*/<sessionId>.jsonl`, `null` before its first message.
Exits 1 when no record counts. A record counts when its live process carries
`HERDR_PANE_ID=PANE` and the caller's `HERDR_SESSION`, its `entrypoint` is no
one-shot `sdk-*` (a `claude -p` a command of the pane's agent started, as a QA
capture starts its judge), its `kind` is no background session's `bg`, and its
`procStart` is that process's start time, so a record left
at a reused pid is never read. Of those, the one whose transcript holds the
latest reply (an assistant record off any sidechain) wins.

## Send a message

```
herdr-say TARGET MESSAGE
```

Wraps `herdr agent prompt TARGET TEXT --wait --until working --until idle`.

Exit codes are the contract:

| code | meaning |
|---|---|
| 0 | delivered: Herdr observed the agent change state, a Claude agent's transcript shows a stalled prompt taken in, or an AGY agent's screen shows it queued behind its running turn (`spec/domains/herdr-transport.spec.html#transport-say-stalled`); a Claude agent also processed it |
| 69 | not processed: a Claude agent's turn died on an API rate limit at every send for about two hours; stderr names the target, the number of sends, and the last API error; every re-send is already spent, so never send it again |
| 75 | target is blocked on interactive input, or its prompt held unsent text for about two hours; stderr says which; retry when it frees or its prompt is clear |
| other | anything else; 1 for a message never taken in, stderr naming the target |

There is no acknowledgement step. `--wait --until` returns only on a state
change Herdr observed itself, which is stronger evidence than an agent
reporting on its own behalf. There is no deferred inbox and no drain: a message
is either delivered now or reported as not delivered.

Native Herdr refuses to prompt a blocked agent, so an open dialog is never
typed into. Nor is a Claude, Codex, or AGY prompt that holds unsent text, where
a human may be typing: before every send `herdr-say` reads it, and holds the
message until it is clear, stderr saying so at once
(`spec/domains/herdr-transport.spec.html#transport-say-typing`).

A Claude agent whose turn dies at once on an API rate limit (credentials
cooling down) has not processed the message, though Herdr saw it work
(`spec/domains/herdr-transport.spec.html#transport-say-rate-limit`).
After each send, the transcript of the pane's
Claude session (`herdr-claude-session`) decides: processed unless the
message's own reply, within a few seconds, is a rate-limit error. Its own reply
is the first reply after the record carrying it, a slash command's as Claude
records it, its name and args: Herdr does not track turns, so for a target
already working, the state change and the reply after it are the running
turn's. A message enqueued behind a running turn waits until taken in, however
long that turn runs; one still not taken in once that turn has ended or Claude
has exited never reached the agent, and `herdr-say` exits 1. Otherwise
`herdr-say` sends the same message again, waits doubling from a minute,
capped, until processed (exit 0) or about two hours pass (exit 69). The retry
lives in that one send, so a caller bounded tighter does not hold it in the
foreground. Codex, pi, and AGY keep no Claude session: the state change alone
confirms.

A target Herdr does not find may be parked. The latest parked line naming it,
by pane or name, in any lane hand-off log in `$lanes` decides: a live agent
under the line's name gets the message; otherwise the agent is resumed under
the line's name, role, and operating model
(`spec/domains/herdr-transport.spec.html#transport-resume`), each none when it
names none, in the line's pane while
Herdr still has it (`herdr pane get`), else as when its tab was closed (an
owner, the line named after its log, in a new lane space; a worker in the
caller's `$HERDR_WORKSPACE_ID`), `herdr-say` appends its resumed line
(`spec/domains/octo-lite.spec.html#handoff-kind-resumed`) to that log, naming
on stderr one it cannot write, it gets the message, and `herdr-say` prints its
`pane=` and the `model=` it came back on; then the agent gets its goal back
(`spec/domains/herdr-transport.spec.html#transport-wake-parked`). The message
it resumed on ends with what it no longer has, when anything: each folder whose
packages are not installed, and each scratch entry its next `herdr-close` ages
out, past 10 their count and a file in its scratch folder listing them,
`next-close-removes.txt`, written anew at each resume; after a slash command,
that comes as a message of its own. A resume
that fails exits 1, its error output naming the target and the failed
resume, never 69, so its sender sends it again. A target whose Claude is
stopped, which Herdr reports not ready or no longer finds, gets no message:
the send exits 1 naming its pane, that Claude's process, that it is stopped,
and the `kill -KILL` that ends it. Every re-send does
the same, so a target parked during a wait is resumed. `herdr-say --parked
TARGET` prints that line, or exits 1. A log line that is not one JSON object
is skipped and named once on stderr by its log and line number (spec
`#handoff-lines-json`).
`herdr-wake check` counts a parked owner as present, so a spec review hand-off
resumes it. `herdr-wake send` runs `herdr-say` in a session of its own, so a
send outliving Spec Chat's send bound (a resume, a rate-limit wait) keeps
delivering after Spec Chat counts it sent. Spec Chat then no longer waits on
it, so when it ends deferred or failed, `herdr-wake` sends its one-line reason,
naming the owner, once to the operator pane (`pane` in
`$(octo-lite-state)/operator.toml` of the owner's session). Within the bound
the reason goes to Spec Chat, which retries.

The review service may run in another Herdr session, so register a review row
with `--owner "${HERDR_SESSION:-default}/$HERDR_PANE_ID"`: `herdr-wake` checks
and wakes a `SESSION/PANE` owner in that session, a bare pane in its caller's.

## Send a report

Reports go natively; work goes by `herdr-say`
(`spec/domains/herdr-transport.spec.html#transport-native`). A report (a
status, result, or blocker) goes Claude to Claude by Claude's own messaging.
Work (a brief, a resume, a repair, or a human's answer the operator relays)
goes by `herdr-say` or `herdr-await`, since a wait starts from a send Herdr saw
taken in and a relayed answer must read as the human's. Only a Claude turn
sends natively: a Codex or pi agent and every shell sender (`herdr-wake`,
`herdr-await`) send by `herdr-say`.

A native report is recorded as a peer's message from the sender's name: a
message `herdr-say` types is recorded as the operator's input. Address the
target pane's Claude session, never a box-wide name, so it never reaches
another Herdr session:

```
herdr-claude-session PANE | jq -r '.messagingSocketPath // empty'
```

then `SendMessage` with `to` set to `uds:<that path>`. Look it up at each
send, just before it, never reusing one from an earlier send: a resumed or
reloaded Claude listens at a new path, and an old one reaches nothing. It
counts as sent once Claude reports it delivered to the receiver's inbox or
reports it timed out: a timed-out send may still have been delivered, so it is
no failure. Send it with
`herdr-say PANE REPORT` instead, under its exit codes, only when the lookup
exits 1 or prints nothing (a parked, closed, Codex, or pi agent; `herdr-say`
resumes a parked one), when Claude reports it undelivered (as when the receiver
refuses it), or when a later `[Cross-session delivery notice]` says it was
denied or expired. A native send counted as sent is sent again only on
such a later notice, so no report arrives twice. One a notice says is held
waits at the receiver for approval: never send it again while it is held. If it is lost anyway (timed
out and never delivered, unread by a receiver that exits, or spent by a turn
that dies on a rate limit), a lost result is read from the sender's pane when the owner's wait on it ends
(`spec/domains/herdr-transport.spec.html#roles-goal`).

Where a report to the fleet operator goes:
`spec/domains/herdr-transport.spec.html#transport-operator-reset`.

## Make an ask of the human

```
herdr-ask LANE FIELDS MESSAGE
herdr-ask --sent LANE FIELDS
```

The one step that makes a lane's ask of the human
(`spec/domains/herdr-transport.spec.html#transport-ask`): it sends the ask to
the fleet operator and appends the lane's asked gate line
(`spec/domains/octo-lite.spec.html#handoff-kind-gate`) from the same fields,
so the line records only a send that went out. `LANE` is the lane record's
name; `FIELDS` one JSON object with `gate`, `link`, and `verb` and the line's
other fields as given (`why`, `evidence`, `answers`, on a merge `qa`:
`spec/domains/octo-lite.spec.html#handoff-gate-context`); `MESSAGE` the ask,
carrying the link.

The first form sends `MESSAGE` to the operator's pane (`pane` in
`$(octo-lite-state)/operator.toml`) with `herdr-say` and, on its exit 0,
appends one line to `$(octo-lite-state)/lanes/LANE.handoffs.jsonl`: `FIELDS`
plus `at`, `kind` `gate`, `event` `asked`, and `sent` `herdr-say <pane>`. On a
question, `gate` `answer`, the line also gets `ask`, a new id its answered line
copies; to send the same question again, give its `ask` in `FIELDS`. The
second form appends the same line with `sent` `native <pane>` and sends
nothing: a Claude sender runs it once its native send
([Send a report](#send-a-report)) counts as sent. So an ask goes natively
first, then `herdr-ask --sent`; with no live Claude session at the operator's
pane, or a native send that failed, `herdr-ask` with the message.

Exit codes are `herdr-say`'s ([Send a message](#send-a-message)) plus one:

| code | meaning |
|---|---|
| 0 | sent, and the line appended |
| 64 | refused, nothing sent or written: usage, `FIELDS` not one JSON object or without `gate`, `link`, or `verb`, or `MESSAGE` not carrying the link |
| other | `herdr-say`'s code: not sent, nothing written, stderr naming the ask as not sent; a failed send under Send a report's rule, so a code but 69 is sent again |

## Wait on an agent

```
herdr-await [--since SEQ] NAME [MESSAGE]
```

The one wait on a lane agent (`spec/domains/herdr-transport.spec.html#transport-await`):
never run `herdr agent wait` yourself. It sends MESSAGE to NAME with
`herdr-say` when given, then
waits until NAME is idle, done, or blocked on interactive input, in one long
turn, or gone: its agent exited, its tab closed, or no agent has that name. Its end is one stop
line naming NAME and the stop:

```
herdr-await: NAME stop=STATE seq=N                     stopped in STATE at Herdr's state_change_seq N
herdr-await: NAME stop=stalled (ERROR: TEXT)           its turn ended on an API error
herdr-await: NAME stop=long-turn (STATE for N min) seq=N   still in one state, for an hour or more
herdr-await: NAME stop=blocked (message not yet taken in) seq=N   on interactive input, MESSAGE still queued
herdr-await: NAME stop=gone (REASON)                   Herdr's error code, or the wait's exit
herdr-await: NAME stop=send-failed (herdr-say exit RC: ERROR)   the send did not exit 0; no wait ran
```

Herdr reports a Claude turn an API error ended, a dropped connection as much
as a rate limit, as idle or done, as if it had finished: a stop whose last
reply in the [Claude session](#find-a-panes-claude-session) of NAME's pane is
an API error is `stalled`, naming that error. A stop not stalled at which that
session's record reads `status: shell`, a background command of NAME's own
still running, is no stop: that command's end starts NAME's next turn, so the
wait goes on until NAME has worked and stopped again, as if given that stop's
`seq` as `--since`. So is a stop of an AGY agent whose screen shows a
background task or subagent of its own running, or a message queued behind its
running turn. A Herdr wait its server is too
loaded to answer (`server_unavailable`) is no stop: it waits again a second
later, so only an agent that exited or a tab that closed ends it as gone.

An agent working, or going on by itself as above, that stays in one state for
an hour (`HERDR_AWAIT_LONG_TURN`, seconds, sets another bound) ends the wait as
`long-turn`, touching nothing of the agent's. A MESSAGE still queued behind
that turn, or behind the interactive input NAME is blocked on, is named on the
line, `message not yet taken in`, and still goes in once NAME takes it; a send
that fails after that is told to you as a message, `stop=send-failed`, on
Claude too.

A Claude caller runs it with its Bash tool in the background
(`run_in_background`), its description naming NAME, and asks for nothing
else: its pane (`$HERDR_PANE_ID`) holds a live Claude session
(`herdr-claude-session`), so the wait holds that task, prints the stop line as
its output, and exits 0. The task's end is your wake, never text typed into
your prompt, where a human may be typing and your conversation would record it
as the operator's. Any other caller, Codex, pi, or AGY, returns at once: the
wait runs apart from it and sends its pane the stop line as a message, again
until it lands while it is blocked or its prompt holds unsent text. Either way
a send that waits out a rate limit holds no caller in the foreground. Given
`--since SEQ`, the `seq` of the stop the caller last read, the wait ends only
once NAME has changed state since that stop and stopped again, or is gone: a
re-wait on an agent still at its task never wakes its caller before it moves,
and one that works and stops before the wait starts still ends it at once.
Wait by agent name: a parked worker whose pane was gone resumes in a new pane,
never under a new name. Each Herdr wait it runs
is bounded, and at the bound it waits again, given `--since` reading the stop
first, so it ends within the bound once the agent is gone, its tab closed
however it closed (Herdr leaves its own wait running), or has worked and
stopped between two waits. The wait keeps the caller's environ, so
`herdr-close` of the caller's tab, parking included, ends it with the caller's
other processes, waking no one; a wait whose caller is gone otherwise ends at
its bound, waking no one. `herdr-close` of the agent by the caller, parking
included, ends the caller's waits on it, sending no message; a Claude caller's
wait so ended prints `herdr-await: NAME closed by its caller`, never a stop: you
closed it, so nothing to do.

The wait recipe (`spec/domains/herdr-transport.spec.html#roles-goal`), for an
owner on each worker it sets to
work and the operator on an owner it awaits a reply from. Run every
`herdr-await` here as above, on Claude in the background. The
wait's end is your only wake: no timer or poll. It goes on past a stop on the
agent's own background work, so end your turn while it runs, never waiting
on it in the foreground. When relaunched from a park,
run `herdr-await <name>`, sending nothing, on each agent you still await: your
earlier waits ended with your process. When a wait ends on a stop for an agent
whose result or reply you still await, read its stop line (on Claude, the
task's output), then its screen with `herdr agent read <name>`.

- A finished result or reply there is its report: consume it.
- `stop=stalled`, a turn ended on an API error: resume it with
  `herdr-await <name> continue`, which sends again while a rate limit lasts;
  its `stop=send-failed` means it is blocked.
- `stop=long-turn`: read its screen. Real work, such as a suite, a lock queue,
  or a long read: `herdr-await --since <seq> <name>`, a whole new bound. Hung on
  a dead command: recover it as your role contract says.
- `message not yet taken in` on the line: never send that message again.
- Still at its task: `herdr-await --since <seq> <name>`, `<seq>` the one the
  stop line named, so you wake only once it has worked and stopped again, even
  if it did so before that wait starts.
- Otherwise it is blocked: recover it as your role contract says.

Except for a worker still at its task, an owner tells the operator which
worker ended without reporting and what it did: the result consumed, the
worker resumed, or the worker started in its place.

## Reading a pane

`herdr pane read` returns raw text. `herdr agent get` returns JSON. Use the
agent view for state and the pane view only for what is literally on screen.

## Never submit text you did not write

A `❯` line in a pane may be the CLI's own suggestion, not something a human
typed. Only a real message, or text the operator explicitly quoted, authorizes
submitting anything on someone's behalf.
