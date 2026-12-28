# octo-lite

octo-lite is a local Codex personalization for Linear-first product and
development work, with GitHub used primarily for pull requests and code review.
It is not a service, daemon, CLI, or project dependency. It installs into the
user's Codex profile and operates on target repositories through normal Linear
issues, GitHub pull requests, specs, ADRs, and repo instructions.

This repository contains general-purpose development workflows and tooling
maintained as reusable personal/background IP. It is not specific to any one
client, product, or engagement.

## What It Provides

- Spec Chat shaping that produces an accepted canonical spec and its issue.
- Explicit `$implement-spec` delivery that files the dependency-linked ticket
  graph after acceptance, fills the ready ticket frontier with
  parallel Herdr workers, integrates onto one branch, and runs review and fix
  rounds until review is clear
  ([review](spec/domains/octo-lite.spec.html#delivery-review)). A fix or
  QA-skipped PR then merges with no human step
  ([fix PR](spec/domains/octo-lite.spec.html#gates-fix)); any other waits on
  the human's QA approval
  ([human gates](spec/domains/octo-lite.spec.html#gates-list)).
- Research reports: a `researcher` answers a question for a human as an
  executive summary and its research findings, the `report` skill's two pages,
  which any agent loads to answer in writing and Proof publishes for comments.
- Short operator turns: the fleet operator hands an investigation or a fix of
  more than one step to a `helper` and answers the human at once
  ([operator turn](spec/domains/octo-lite.spec.html#roles-operator-turn)).
- Self-improvement lanes: on a goal the human names, a steward and three
  `scientist`s set the goal's check, run critiqued experiments from one shared
  log, and keep only what the check shows better, on one PR.
- Templates bundled inside skills, not copied as top-level target repo
  template files.

## Installed Surfaces

Source-controlled files live in this repo. `scripts/install-octo-lite` links
them into the Claude and Codex profiles:

```text
~/.{codex,claude}/agents/<role>.md      -> agents/<role>.md
~/.{codex,claude,agents}/skills/<skill> -> skills/<skill>, agents/skills/{tdd,stageshow}
~/.local/bin/<helper>                   -> scripts/*, skills/herdr-comms/assets/*,
                                           skills/implement-spec/assets/prototype-video/prototype-video
```

Each peer links only what it owns (ADR-004); Spec Chat's installer links its
own skills.

tdd and Stageshow are third-party skills pinned in `Skillfile`. tdd is
committed; Stageshow never is: the installer fetches it at its pin with
`skillfile install`, its filming dependencies with `npm ci`, and the Chromium
its browser driver installs, which octo-lite's one patch to it films in on a
box without Chrome. When the fetch fails it links everything else, then exits
non-zero, its last line `Stageshow not installed` naming why and the step that
fixes it.

The round video recorder, `prototype-video`, installs the same way: `npm ci`
at the clone root, never inside a skill folder, fetches the browser driver it
pins, which then installs its browser. When that fails the installer links
everything else, then exits non-zero, printing `prototype-video not installed`
naming why and the step that fixes it.

Prerequisite: `skillfile` ([github.com/eljulians/skillfile](https://github.com/eljulians/skillfile))
on `PATH`; without it Stageshow is not installed. Install it with:

```bash
curl -fsSL https://github.com/eljulians/skillfile/releases/latest/download/install.sh | sh
```

Prerequisite for [Aside's rails](#aside): Aside's command-line tool, `aside`,
on `PATH`; the installer never installs it. Install it with:

```bash
curl -fsSL https://releases.aside.com/install.sh | bash
```

Install or verify all links:

```bash
scripts/install-octo-lite
scripts/install-octo-lite --check
scripts/install-octo-lite --after-pull
scripts/install-octo-lite --move-aside PATH
scripts/install-octo-lite --clear-operating-model
```

`--check` reads the box, changes nothing, and names every problem it finds,
never stopping at the first: a link missing or wrong, a leftover link of an
earlier install, a pinned skill not installed or linked from two clones,
missing hook entries, a version floor not met, a stale project skill link, a
[key](#onboarding) missing or refused, a part of [Aside's rails](#aside)
missing, a part of octo-lite's [restart in Herdr](spec/domains/install.spec.html#install-herdr-restore)
missing, an open lane's repository left to
[another repository's default operating model](spec/domains/install.spec.html#install-operating-model-check),
or a recorded operating model whose file is gone.
Each is one stderr line, the problem then `; fix: ` and the step that fixes it, and the check exits non-zero
when it finds any. Where one command fixes it, the step is that command alone,
between backticks, quoted so a host can run it with no shell; any other step is
words, each command in it between backticks. Every installer command a line
names runs the `install-octo-lite` of the checkout the check ran from, with the
roots and project of the [after-pull step](#onboarding); the published `check`
runs from the main checkout. Every stderr line is such a problem:
what is not, such as another owner's link left untouched, goes to stdout.
Version floors cover each
tool octo-lite uses at runtime (git, herdr, jq, gh, node, python3, and at least
one of claude or codex): stdout gets the version found when it meets its floor;
a tool missing or too old is a problem whose fix is its upgrade source.

Install never overwrites someone else's file or link at a path it links: it
skips it, and `--check` names it with the fix `--move-aside PATH`, which moves
what is there, whole, into `octo-lite/aside/` in the state home, says where,
then installs as a plain run does. Its owner removes it from there. It moves
only a path octo-lite links, and names any other as a problem.

`--after-pull` installs as a plain run does, asking nothing, then verifies as
`--check` does, all but keys and the
[operating model check](spec/domains/install.spec.html#install-operating-model-check),
and exits non-zero when the verification fails, naming each problem with its fix as the check does. A host runs it after
fast-forwarding this clone: every install publishes it as `after_pull` in the
[onboarding file](#onboarding).
When no host did, `herdr-spawn`, which `octo-lite-start` also runs, runs it
before it starts the next agent, once per move of the clone: a failing step is
printed and the spawn goes on.

Every install also registers octo-lite's command-time hook,
`octo-lite-command-time` through its `~/.local/bin` link, in each agent CLI's
hook settings: `~/.claude/settings.json` (`PostToolUse` and
`PostToolUseFailure`) and `~/.codex/hooks.json` (`PreToolUse` and
`PostToolUse`), matcher `Bash`, beside the other hooks there, which stay
unchanged. After each shell command the agent is told how long it took, any
box lock wait (`octo-lite-lock CMD`) told apart, and a warning when it reruns a
slow command after an edit
([Command time](spec/domains/command-time.spec.html)). Claude's settings also
get `StopFailure`, no matcher: a lane agent whose turn an API error ended, with
no `herdr-await` on it, is told to the session's operator with the step that
resumes it
([stall report](spec/domains/herdr-transport.spec.html#transport-stall-report)),
and `SessionStart`, no matcher: the fleet operator is handed its
[product invariants](spec/domains/octo-lite.spec.html#roles-operator-invariants)
at each start and compaction. After its commands the hook also warns it of
[hands-on work](spec/domains/octo-lite.spec.html#roles-operator-hands-on) and of an
[ask missing from its queue](spec/domains/octo-lite.spec.html#roles-operator-asks). The hook only informs:
it never blocks or changes a command. A file it cannot read as settings, or
write, is left untouched and reported. `--check` fails naming the settings file
that lacks the hook, and `--undo` removes only octo-lite's entries.

Claude's settings also get the auto mode allow rules octo-lite's role contracts
need, each starting `octo-lite: `, beside Claude's built-in rules and yours
([auto mode rules](spec/domains/install.spec.html#install-auto-mode)).

On a box with Herdr, every install also links octo-lite's Herdr plugin and
turns off Herdr's own resume of agents on restart, so a box restart brings
agents back through octo-lite
([restart in Herdr](spec/domains/install.spec.html#install-herdr-restore)).

Codex runs a new or changed hook only once you trust it, one time, in Codex
(`/hooks`). The installer says so and never records that trust for you. Until
then Codex agents are not told command times, and no command is affected; an
unattended `codex exec` still starts and runs.

`--project CHECKOUT` also links the skills a project declares on its
`AGENTS.md` [`Repo skills:` line](#repo-skills) from that checkout, the
project's live main clone, into the same skill directories, each under its
directory name. An existing link at one of those names that resolves anywhere
else is stale: install warns, naming the link and where it points, leaves it
untouched, and continues; `--check` and `--after-pull` name it as a problem
whose fix moves it aside with `--move-aside`. Nothing repairs it.

## Onboarding

```bash
scripts/install-octo-lite --onboard
octo-lite-start --cwd WORKTREE [--name LANE] [--runtime claude|codex|pi] [--operating-model FILE]
```

octo-lite asks no consent question: agents push, open pull requests, and file
issues as the target repository's own instructions say
([publishing](spec/domains/octo-lite.spec.html#delivery-publish)). Every install
publishes octo-lite's one onboarding file,
`${XDG_STATE_HOME:-~/.local/state}/octo-lite/onboarding.toml`: `status`,
which reads `done`, and `doc`, a link here
([onboarding](spec/domains/install.spec.html#install-onboarding)).
`after_pull` is the argument list a host runs, with no shell, after
fast-forwarding this clone: `install-octo-lite --after-pull` in the clone's
main checkout, whichever checkout the last install ran from, with the
`--prefix`, `--state-home`, and `--project` that install resolved, each in full,
so a lane worktree's teardown leaves it working and a host with another `HOME`
or `XDG_STATE_HOME` runs it on the same box. Every run but `--check`, `--undo`,
`--operating-model`, and `--clear-operating-model` rewrites it, so the step a
host runs next is the pulled clone's, and records beside it as `commit` the clone's commit it ran at;
`herdr-spawn` runs the step when the clone's commit differs. It also records as
`checkouts` every checkout an install ran from that is still there, its own
included, so a later run prunes a link into one once it is removed, such as a
lane worktree. `check` is the
argument list a host runs, with no shell, to learn octo-lite's setup problems:
`install-octo-lite --check` with the same checkout, roots, and project.
`doctor` is the argument list a host runs, with no shell, to read how the
[box lock's queue](spec/domains/box-lock.spec.html#lock-queue) stands:
`octo-lite-lock --queue` with the same checkout and state home.
`set_operating_model` is the argument list a host runs, with no shell and a
file's path appended, to record that file as the operating model of the
repository whose clone holds it, in the `operating_models` table beside
`operating_model`, the box's default
([operating model](spec/domains/install.spec.html#install-operating-model)),
which only `install-octo-lite --clear-operating-model` writes, removing it;
`--check` names each open lane's repository left to another repository's
default, and each recorded model whose file is gone
([check](spec/domains/install.spec.html#install-operating-model-check)).
Each run that rewrites `after_pull` rewrites each beside it; `--check` and
`--undo` leave the onboarding file as it is.

`--onboard` asks for each key an octo-lite feature needs, today the X
token researchers search X with, kept as `X_BEARER_TOKEN=<token>` in
`~/.config/workbench/x.env`, mode 0600. It adopts a file already there and
never overwrites it, takes the key from its variable (`X_BEARER_TOKEN`) when
set, and else asks only at a terminal, so a line a host pipes in is never read
as a key; skipping writes nothing. `--check` proves each key with the cheapest
call that uses it, for X one recent search through `x-search`: a missing or
refused key is a problem, X's 429 or X not answering a stdout line. `--undo`
leaves each key's file: the box owner deletes it.

### Aside

On a box with Aside's tool, `--onboard` sets the box up for the human's
browser agent Aside ([Aside](spec/domains/aside.spec.html),
[install](spec/domains/install.spec.html#install-aside)). Unless the box is
signed in, it asks for the Aside account's email (`ASIDE_EMAIL` when set, else
only at a terminal) and runs `aside login`, whose code the human confirms in
Aside on the Mac: Settings > Account > Devices. It picks the Mac the route
reaches, the one Aside lists or, of several, the one named at the terminal,
and records it with this box's door address (`ASIDE_DOOR` when set, else the
box user at the address the box reaches the internet from) as the `[aside]`
table of the onboarding file. It links the route,
[`octo-lite-aside-route`](scripts/octo-lite-aside-route), at the browser-job
path, `${XDG_STATE_HOME:-~/.local/state}/octo-lite/browser-job`, unless another
browser agent's route is there, then sends Aside a setup task that makes the
door key on the Mac, `~/.ssh/octo-lite-door`, one for every box, and answers
with its public half. That key goes into `~/.ssh/authorized_keys` as one line
octo-lite adds, `restrict,command="<home>/.local/bin/octo-lite-aside-door"`,
beside every other line, unchanged, and into the signers file,
`decision-signers` beside the onboarding file. A box set up already is asked
nothing and sends no task.

The Mac needs Aside on a plan with Remote Control, Allow remote sessions on,
and Aside open while it is awake; nothing else runs there.

A lane owner or the fleet operator sends Aside a job or a message with the job
on the route's standard input. It prints `aside session <id>` on stderr once
the task starts, and Aside's answer on stdout once it ends, exiting 0 when
Aside's last line is `Done`, 1 when not, and 75 when Aside was not reached
within its bound, 12 hours, a sleeping Mac included. Each task's header names
its sender, `<Herdr session>/<agent name>`, its lane, and the box. After it
come [Aside's standing rules](spec/domains/aside.spec.html#aside-rules),
[`agents/parts/aside.md`](agents/parts/aside.md), then the
[box's entries](spec/domains/aside.spec.html#aside-rules-entries): the section
of the sender's operating model, as `main` last fetched holds it, under the Markdown heading reading
`Browser agent`, at any level, through the next heading of its level or above;
with no such section, one line saying the box names none. Then the job, written
as the [browser job](spec/domains/octo-lite.spec.html#gates-browser-job) rule
says. An answer that continues a task carries neither again. A last line
`Question: ...` ends the report with the route command, `--answer <id>`, that
continues that task with the sender's answer. A
[box service](spec/domains/aside.spec.html#aside-service), a program no agent
runs, sends a job the human started himself at his Mac with `--service <name>`:
the header names the service and the box in place of an agent and the door,
Aside asks the human in the task and waits while he takes each step only he
can take, a `Question:` ends the route as stopped with no `--answer` command,
and a decision he makes in the task that the job asks Aside to keep comes back
signed as `octo-lite decision: service <name> <what it decides>: "<his words>"
(<date>)`, no go at any human gate. Aside answers a box through its
door, [`octo-lite-aside-door`](scripts/octo-lite-aside-door): the agent's name
as the connection's command, or none for the fleet operator, and the message
on its input, handed to that agent stamped
`From Aside, through this box's door (<UTC time>):`. Before acting on a
decision Aside relayed, an agent checks its signature with
[`octo-lite-decision-check`](scripts/octo-lite-decision-check)
`[--pr N | --spec PATH]` on the receipt or answer.

`--check` proves the sign-in with `aside host list` and names each part of the
rails missing with its fix; a Mac asleep is a stdout line. `--after-pull` and a
plain install set up nothing for Aside and verify none of it, so an update
leaves a box never set up as it was. `--undo` removes the route, the door
line, and the signers file, and keeps the sign-in.

`x-search '<query>'`, also on `PATH`, is the one X API v2 recent search
researchers run: it reads the X token from `~/.config/workbench/x.env` itself
before each search, so no command an agent runs names the file or holds the
token, and prints X's answer, up to 100 posts, each whole in its `text`, with
their dates and authors.
When it cannot search, its error line and exit status say why
([scripts/x-search](scripts/x-search)).

`octo-lite-start`, installed on `PATH`, creates a Herdr space labelled with the
lane name and starts the lane's orchestrator alone in it at the worktree,
printing `workspace=` beside `pane=`. It is the published start command; callers never use
`herdr-spawn` inside the clone.

`octo-lite-state`, also on `PATH`, prints the caller's Herdr session state
directory: `${XDG_STATE_HOME:-~/.local/state}/octo-lite` in the default session,
its `sessions/<name>` in a named one. Lane records, their hand-off logs, and
`operator.toml` live there, so each session sees only its own lanes; the
onboarding file stays box-wide.

`octo-lite-lock [--cores N] CMD`, also on `PATH` as `box-heavy`, runs a heavy
job, such as a full test suite, a QA capture, a build, an install, or a
recording, under the box-wide [box lock](spec/domains/box-lock.spec.html): it
waits in line for N of the box's CPUs (4 by default, every CPU on a smaller
box), and for its share of the box's memory free, the part its CPUs are of the
box's, while other heavy jobs hold CPUs, prints its wait on a line of its own,
names the commit its folder is at as it starts, runs the job on those CPUs
only, telling it their count in `BOX_HEAVY_CORES`, and ends as the job did.
The job runs held to a [memory limit](spec/domains/box-lock.spec.html#lock-limit).
A [stop](spec/domains/box-lock.spec.html#lock-stop) sent to it once the job runs is the job's.
While it waits it names its place in line, the jobs ahead of it, and what it
waits on. A short job, such as one test file, a browser check, a recording, an
install, or a build of one package, asks `--short` and never lines up: it runs
at once beside the jobs holding the CPUs, at most one for each CPU of the box
([short jobs](spec/domains/box-lock.spec.html#lock-light)). It holds the CPUs
itself, so a server or browser the job leaves running holds none. A heavy job
inside a heavy job runs at once on the outer job's CPUs. `--cap RESOURCE=N`
also caps how many jobs naming that resource run at once, and `--merge` lines a
job a merge waits on up ahead of every other waiting job. A ticket's own tests,
a server, or a watcher never take it. `octo-lite-lock --queue` writes how its
[queue](spec/domains/box-lock.spec.html#lock-queue) stands, as doctor lines.

With Herdr on the box, every install registers `herdr-wake` as Spec Chat's
`wake` provider by writing
`${XDG_STATE_HOME:-~/.local/state}/spec-chat/hosting/default/providers/wake.toml`
atomically, in the format Spec Chat owns. `herdr-wake check OWNER` exits 0 when
the pane resolves; `herdr-wake send OWNER ARTIFACT MESSAGE` exits 0 sent, 75
deferred, other failed. It also finds Herdr in `~/.local/bin`, so a review
service started by any launcher (user service, cron, shell) wakes owners, and a
failed check or send writes a one-line reason to stderr: Herdr not found, owner
pane not found in its session, or Herdr's error. Install never replaces a `wake.toml` it did not
write, and `--undo` deletes that file only while it is unchanged.

`--prefix PATH` is the one root for everything install writes: links, and the
state and config above under `PATH/.local/state` and `PATH/.config`, ignoring
`XDG_*`.

`agents/*.md` are hand-written role contracts. Workers load them from
`herdr-spawn --role ROLE -- claude|codex|pi`: Claude through `--agent ROLE`,
Codex as developer instructions, pi as an appended system prompt. Spawn bare; the brief follows by `herdr-say`.
`agents/parts/every-role.md` holds the rules every role follows, which
`herdr-spawn` hands every agent beside any operating model; it is no agent of
its own.
`herdr-close TAB` tears a worker down, detached processes
included; `herdr-close --leftovers`
[ends what earlier closes left running](spec/domains/herdr-transport.spec.html#transport-close-leftovers);
`herdr-close SPACE` tears down a lane space the lane owns alone, else
the operator closes only the owner's tab; `herdr-close --replace PANE -- RUNTIME`
[moves an agent to another runtime](spec/domains/herdr-transport.spec.html#transport-replace)
in its pane. The meta-operator is a persistent Herdr pane, first started in a
session with `herdr-spawn --role meta-operator -- claude`; there is no supervised sweep. From then on it
changes hands one way, the [operator reset](spec/domains/herdr-transport.spec.html#transport-operator-reset):
`octo-lite-start --reload-operator --now`, typed in a shell of the box or run by its browser agent, restarts
it, and it reloads itself the same way, naming the change, when the
[change notice](spec/domains/octo-lite.spec.html#roles-contract-notice) tells it of a change to
what it loads at start.

## Workflow

Shape first, then implement the accepted spec.

```text
idea or rough Linear/GitHub issue
  -> $spec-chat-shape
  -> accepted spec + spec issue
  -> $implement-spec files blocking-linked tickets
  -> parallel Herdr implementers on ready tickets
  -> serialized Herdr integrators onto one PR branch
  -> independent review + fix rounds until review is clear
  -> merge: a fix or QA-skipped PR at once, any other on the human's QA approval
```

Linear remains current for issue and ticket identity, scope, dependencies, and
state. Specs own detailed behavior.

## Target Repositories

octo-lite product files are not copied into target repos. A target repo may
contain ordinary project artifacts created or maintained by octo-lite:

```text
README.md
AGENTS.md
spec/index.md
spec/domains/
spec/adr/
.octo-lite/drafts/   # ignored
```

`README.md` is human/product-facing. `AGENTS.md` is Codex-facing and records
repo-specific conventions that can diverge from the initial octo-lite scaffold.

### Spec format capability

octo-lite itself declares `Spec format: spec-chat`; its canonical spec
and ADRs live under `spec/` as `*.spec.html`.

Target repos declare their canonical spec format in `AGENTS.md` with the exact
signal `Spec format: spec-chat`. Repos without that signal, or with
`Spec format: markdown`, continue to use the existing Markdown layout and
templates unchanged.

Spec-chat repos keep `*.spec.html` as the only canonical spec source under the
declared `spec/` root. Each document uses one sentence per prose line, a stable
`data-anchor` on every meaningful block, and pretty-printed JSON semantic
islands for charts or other visual state. They commit a shared `.viz/` runtime
with vendored libraries so rendering works offline, ignore `*.review/` event
spools, and run the browser review loop during shaping: serve, annotate, hand
off, drain, edit, and reply.

The shaper and worker skills read this signal before touching a spec. They
preserve the repo's declared format, and spec-chat work never regenerates a
Markdown counterpart.

### Repo skills

Target repos declare their own skills in root `AGENTS.md` with one line,
`Repo skills:` followed by comma-separated repository-relative paths to skill
directories, for example `Repo skills: skills/ui-rules, tools/house-style`.
`install-octo-lite --project CHECKOUT` links them; implementers load the ones
their ticket needs by name. octo-lite names no project skill.

## Trackers And GitHub

Linear is the default source of truth for issue identity, product/dev scope,
status, and dependencies. GitHub issues are used only for GitHub-first repos or
explicit operator requests.

octo-lite uses the GitHub CLI for pull requests and code review. The shaper or
implementer verifies GitHub auth and repo identity when GitHub operations are
needed:

```bash
gh auth status
gh repo view
```

GitHub issue mutations happen only after explicit operator approval.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
