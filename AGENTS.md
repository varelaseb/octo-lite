# Agent Instructions

## Repository Role

This repository is the source of octo-lite: agent roles, skills, and commands
installed into the user's Claude and Codex profiles, which operate on separate
target repositories.

## Design Frame (operator ruling 2026-07-27)

Every octo-lite issue STARTS from the elegant-lean frame: build the smallest
mechanism that makes the failure visible or the behavior correct. No machinery
for hypothetical edge cases - an edge case earns code only with a failing test
that proves real cost. Prefer deletion over guard. One bound over layered
bounds. Derivation over declaration. Recorded-not-implemented is the default
disposition for reviewer findings beyond the elegant minimum. Precedents:
gh#28 (-380 lines deletion-only), gh#34 (envelope deleted, not simplified),
gh#31 (one age bound, dropped lock/TOCTOU armor).

Shared lifecycle and lane rules live in the installed global operating
model (`~/.codex/AGENTS.md`, `~/.claude/CLAUDE.md`).

## Durable Sources

- `README.md` explains the product and install shape.
- `agents/*.md` are the sole canonical role contracts. They are hand-written,
  and pin no model so each CLI applies its own default.
- `agents/parts/every-role.md` is the every-role part, the rules every role
  follows, which `herdr-spawn` hands every agent
  (`spec/domains/herdr-transport.spec.html#roles-every-role`). It sits outside
  `agents/*.md`, which the installer links as agents.
- `agents/operating-models/burst-first.md` is octo-lite's repo-tracked
  burst-first operating model (`spec/domains/octo-lite.spec.html#roles-burst-offload`),
  sitting outside `agents/*.md` and registered for a repository with
  `scripts/install-octo-lite --operating-model` (`spec/domains/install.spec.html#install-operating-model`).
- `skills/implement-spec/` owns post-shaping delivery. Its Herdr workers run
  under the `implementer`, `integrator`, and `code-reviewer` contracts, which
  declare the skills available to them, so no prose list has to be kept in
  step by hand.
- `skills/report/` owns each report's design, its executive summary and
  research findings; any agent loads it, and the `researcher` contract answers
  a research question with it.
- `skills/` contains reusable octo-lite skills authored locally and their
  bundled templates.
- `Skillfile`, `Skillfile.lock`, and `.skillfile/patches/` are the skillfile
  (eljulians/skillfile) manifest, lockfile, and pinned patches that manage
  skills (`spec/adr/0006-tdd-skill-vendoring.spec.html`): they pin tdd and
  Stageshow at exact SHAs and carry one patch for each across upstream
  updates, tdd's seam gate and Stageshow's Chromium fallback. tdd is
  committed; Stageshow never is:
  `scripts/install-octo-lite` fetches it at its pin with `skillfile install`,
  then `npm ci` and its driver's Chromium in its folder.
- `agents/` contains the hand-written Claude role contracts plus the managed
  skillfile install target `agents/skills/`. Never hand-edit `agents/skills/`; it is
  materialized by skillfile from the `Skillfile`, and `scripts/install-octo-lite
  --check` verifies its mirror invariant
  (`spec/domains/install.spec.html#install-peers`). OpenAI roles use a direct
  `codex exec` relay with no generated Codex custom-agent file.

## Target Spec Format Capability

- Spec format: spec-chat
- Canonical spec paths: spec/domains/octo-lite.spec.html, spec/domains/herdr-transport.spec.html, spec/domains/install.spec.html, spec/domains/command-time.spec.html, spec/domains/box-lock.spec.html, spec/domains/disk.spec.html, spec/domains/memory.spec.html, spec/domains/aside.spec.html
- Canonical ADR paths: spec/adr/0006-tdd-skill-vendoring.spec.html, spec/adr/0007-herdr-ticket-graph-delivery.spec.html
- octo-lite's own canonical specifications and ADRs use native spec-chat
  `*.spec.html` documents under `spec/`.
- A target repo may opt into native spec-chat documents by declaring the exact
  signal `Spec format: spec-chat` in its `AGENTS.md`.
- An absent signal, or `Spec format: markdown`, keeps Markdown specs as the
  backward-compatible default.
- In a spec-chat repo, `*.spec.html` files are canonical under the repo's
  declared spec root, with one sentence per prose line, stable `data-anchor`
  attributes on every meaningful block, and pretty-printed semantic-island
  JSON for visual state.
- The shared `.viz/` runtime and vendored libraries are committed for offline
  rendering, `*.review/` spools are ignored, and shaping includes the
  serve/annotate/hand-off/drain/edit/reply review loop before readiness.
- Agents must follow the target repo's declared format and must not generate a
  Markdown counterpart for a spec-chat canonical document.

## Local Workflow

- Do not add a CLI, daemon, polling service, or runtime stack for v1.
- Keep templates inside the relevant skill `assets/` directory.
- Do not copy octo-lite skills, agents, or templates into target repos.
- Install profile, role contracts, skills, and helpers by symlink.

## Validation

- Check Markdown and TOML syntax after edits.
- Run `python3 -m unittest tests.test_herdr` after changing the Herdr wrappers.
- The full suite is CI's, once, on the PR. Where CI does not run, it runs on the
  box in a clone at the head, as a heavy job
  (`spec/domains/octo-lite.spec.html#roles-load`), by the steps of
  `.github/workflows/ci.yml`:
  `sh -c 'scripts/install-octo-lite --prefix "$(mktemp -d)" && python3 -m unittest discover -s tests'`.
- Tests wait on state, never the clock:
  `spec/domains/octo-lite.spec.html#acceptance-test-wait-rule`.
- The suite drives the round video recorder in a browser: once per clone, run
  `npm ci && PLAYWRIGHT_SKIP_BROWSER_GC=1 npx playwright-core install chromium`
  at the clone root; the variable keeps every browser already on the box,
  which another lane may use. `tests/test_stageshow_film.py` films only in a
  clone the installer fetched Stageshow into, as CI's is.
- Verify skill symlinks point at this source repo when installing locally.
- Run `scripts/install-octo-lite --check` after installed-surface changes.

## Conventions

- Prefer concise skills with progressive disclosure.
- Use target repo `AGENTS.md` files only for target repo conventions.
- Use skills for reusable octo-lite procedure.
