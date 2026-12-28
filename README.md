# octo-lite

octo-lite is a set of agent roles, skills, and commands for Linear-first product
and development work, with GitHub used primarily for pull requests and code
review. It installs into the user's Claude and Codex profiles and `~/.local/bin`,
and operates on target repositories through normal Linear issues, GitHub pull
requests, specs, ADRs, and repo instructions. It is not a project dependency.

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

What it links, and what it does at a path already taken, is in the
[install spec](spec/domains/install.spec.html#install), with the two skills it
[pins](spec/domains/install.spec.html#install-peers) and the
[round video recorder](spec/domains/install.spec.html#install-recorder).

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

Install or verify:

```bash
scripts/install-octo-lite
scripts/install-octo-lite --check
scripts/install-octo-lite --after-pull
scripts/install-octo-lite --move-aside PATH
scripts/install-octo-lite --clear-operating-model
scripts/install-octo-lite --undo
```

- [`--check`](spec/domains/install.spec.html#install-check) names every setup
  problem with its fix and changes nothing.
- [`--after-pull`](spec/domains/install.spec.html#install-after-pull) brings the
  box onto a pulled clone.
- [`--move-aside`](spec/domains/install.spec.html#install-collision) frees a path
  someone else's file or link holds.
- [`--clear-operating-model`](spec/domains/install.spec.html#install-operating-model)
  removes the box's default operating model.
- `--project CHECKOUT` also links that project's
  [declared skills](spec/domains/install.spec.html#install-repo-skills).
- `--prefix PATH` is the one root for everything install writes, state and config
  under it included, ignoring `XDG_*`.

An install also registers the
[command-time hook](spec/domains/install.spec.html#install-hooks)
([what it tells](spec/domains/command-time.spec.html)),
[auto mode rules](spec/domains/install.spec.html#install-auto-mode), and, with
Herdr on the box, the [restart of agents](spec/domains/install.spec.html#install-herdr-restore)
and Spec Chat's [wake provider](spec/domains/install.spec.html#install-wake).
Trust the hook in Codex once, with `/hooks`; an unattended `codex exec` starts
and runs without it.

## Onboarding

```bash
scripts/install-octo-lite --onboard
octo-lite-start --cwd WORKTREE [--name LANE] [--runtime claude|codex|pi] [--operating-model FILE]
```

An install publishes the box's
[onboarding file](spec/domains/install.spec.html#install-onboarding), and
`--onboard` asks for each [key](spec/domains/install.spec.html#install-keys) a
feature needs, today the [X token](spec/domains/install.spec.html#install-x-token).

### Aside

With Aside's tool on the box, `--onboard` also
[sets the box up](spec/domains/install.spec.html#install-aside) for the human's
browser agent Aside. He confirms its code in Aside on the Mac: Settings >
Account > Devices. How a box and Aside reach each other is in the
[Aside spec](spec/domains/aside.spec.html), with
[what the Mac needs](spec/domains/aside.spec.html#aside-mac-needs).

### Commands

Each is on `PATH`, its usage in its header:

- [`octo-lite-start`](scripts/octo-lite-start) starts a lane's orchestrator in a
  Herdr space of its own; callers never use `herdr-spawn` inside the clone.
- [`octo-lite-state`](scripts/octo-lite-state) prints the caller's
  [session state directory](spec/domains/herdr-transport.spec.html#session-state).
- [`octo-lite-lock`](scripts/octo-lite-lock), also `box-heavy`, runs a heavy job
  under the [box lock](spec/domains/box-lock.spec.html).
- [`x-search`](scripts/x-search) searches X for researchers.
- [`octo-lite-aside-route`](scripts/octo-lite-aside-route),
  [`octo-lite-aside-door`](scripts/octo-lite-aside-door), and
  [`octo-lite-decision-check`](scripts/octo-lite-decision-check) are Aside's.
- [`herdr-wake`](skills/herdr-comms/assets/herdr-wake) wakes a review's owner for
  Spec Chat.

### Roles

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
