---
name: octo-lite-github
description: Use GitHub PRs, branches, reviews, and explicitly requested GitHub issue operations in octo-lite workflows, while respecting Linear-first tracking when the target repo is Linear-tracked.
---

# octo-lite GitHub

## Communication Style

Be extremely concise. Sacrifice grammar for the sake of concision.
No em-dashes or en-dashes. Ever.

Use this skill whenever an octo-lite role needs branch, PR, review, comment, or
explicit GitHub issue context.

## Source Of Truth

- In Linear-first target repos, Linear is the source of truth for product/dev
  scope, status, dependencies, and issue identity. Start from the Linear issue
  key and treat GitHub issues as read-only context unless the operator
  explicitly asks for a GitHub issue operation.
- During Linear-first shaping, `.octo-lite/drafts/<slug>.md` is only a local
  working artifact until its final text goes to Linear and specs, as the
  target's instructions allow (octo-lite spec `#delivery-publish`).
- In GitHub-first target repos, `.octo-lite/drafts/<slug>.md` is canonical until
  its final text goes to GitHub, as the target's instructions allow; after that, the
  GitHub issue body and `octo-lite:ready` label are the issue source of truth.
- The evolving draft PR is the durable shaping and delivery surface.
- Specs under `spec/` own behavior and ADRs under `spec/adr/` own decisions;
  both outrank stale Linear, GitHub issue, or PR text.

## Required Reads

Use `gh` for PR context. Use `gh issue view` only when the operator explicitly
names a GitHub issue or the repo is GitHub-first:

```sh
gh auth status
gh repo view
gh issue view <issue> --json number,title,labels,url,body,state
gh pr view <pr> --json number,title,url,body,state,headRefName,baseRefName,files,reviews,comments
```

Read target repo `AGENTS.md`, its declared canonical index (`spec/index.md` or
`spec/index.spec.html`), relevant specs, ADRs, and repo docs before changing
durable workflow artifacts.

## Shaping Mutations

For Linear-first work, do not create, update, close, label, or comment on GitHub
issues unless the operator explicitly asks for that exact GitHub issue mutation.
Update Linear and specs instead.

For GitHub-first work, mutate GitHub during shaping only once the draft is
final, and only as the target's instructions allow, with no ask of the human
(octo-lite spec `#gates-list`). Then:

1. Create or update exactly one GitHub issue with the approved draft body.
2. Create `octo-lite:ready` if missing.
3. Apply `octo-lite:ready`.
4. Delete the local draft.

Do not create extra workflow labels unless the operator explicitly asks.

## Implementer Mutations

- Work on one branch for the tracked unit of work. For Linear-first work, prefer
  the target repo's existing branch convention or
  `octo-lite/<linear-key-lower>-<slug>`. For GitHub-first work, use
  `octo-lite/<issue-number>-<slug>`.
- Continue the shaped unit's existing draft PR. Open it only when shaping did
  not already create it. Never create a second implementation PR for the unit.
- For Linear-first work, the PR body starts with `Closes <LINEAR-KEY>` lines,
  one for the spec issue and each implementation ticket, as implement-spec
  puts them, and includes `## Summary` and `## Validation`.
- For GitHub-first work, the PR body starts with `Closes #<issue-number>` and
  includes `## Summary` and `## Validation`.
- Post or update a compact `## octo-lite handoff` PR comment.
- Do not merge.
- Do not approve as the human reviewer.

## Verdict Mutations

- The reviewer returns a clear or blocking finding set for the diff.
- A deterministic helper creates or updates one machine-readable PR verdict
  comment for code review.
- The comment records inputs, findings, and reviewer receipt.
- Do not depend on the formal Review API, reviewer identity, checks, or labels.
- Never approve as the human reviewer; a code reviewer merges only as Merge And
  Linear Sync says it starts a fix PR's merge.

## Merge And Linear Sync

- A merge to the main branch is the step of the agent that records its go, in
  one chain with the receipt (spec `#gates-merge-check`): the lane owner's on
  an Accept and merge hand-off, the fleet operator's on a go in chat or by a
  standing acceptance; every other merge on a go is the lane owner's. No agent
  decides acceptance of delivered work, of a spec only the fleet operator where
  spec `#gates-judgement` lets it, and no agent merges unaccepted work. Which
  PRs wait on the human is octo-lite spec `#gates-list` alone: a fix PR, or one
  whose QA the target's QA rules skip, merges once its review is clear and its
  required checks pass on its head, with no receipt, by a merge its code
  reviewer or the lane owner starts (below), and the owner reports the merge
  after (spec `#gates-fix`); every other PR merges only on its delivered-work
  receipt on the PR, never on a message's words (spec `#acceptance-receipt`).
  Required failed checks remain blockers until fixed or durably waived through
  a repository-approved path.
- The receipt: for an Accept and merge hand-off on its QA evidence the lane
  owner records it; a go given the fleet operator in chat or by a standing
  acceptance the fleet operator records, then merges on in the same chain, its
  wake naming the owner the receipt and the merge's result (spec
  `#gates-chat-acceptance`). Written first with your file tool to
  `<receipt file>` in your scratch folder, `<accepted sha>` the head the merge
  ask named:

```text
Acceptance receipt: human "<words>" (<date>) accepts and merges PR #<pr> at <accepted sha>. Recorded by <agent name>.
```

- Merge check (spec `#gates-merge-check`): a receipt naming a decision relayed
  by Aside has a signature that checks,
  `gh pr view <pr> --json comments -q '[.comments[].body | select(startswith("Acceptance receipt:") and contains("Relayed by Aside"))] | last' | octo-lite-decision-check --pr <pr>`
  exiting zero, the commit it prints the accepted commit; on non-zero merge
  nothing and send the operator its reason (aside spec `#aside-signed-check`,
  `#aside-signed-fail`); the PR head is the accepted
  commit, or adds to it only main merges, commits that only rename or
  renumber, and fix batches whose review is clear; required checks pass on that
  head; every receipt the merge needs, an addendum receipt included, is on the
  PR. Then merge pinned to that head at once, never merging main first (spec
  `#delivery-path`); a repo with a merge queue takes the merge as a queue entry.
  A receipt you record runs in one chain before it, so a receipt that cannot
  be recorded means no merge; report why:

```sh
gh pr comment <pr> --body-file <receipt file> && gh pr merge <pr> --merge --match-head-commit <head sha>
```

- The go covers the PR, not one head: the head changes only when the merge or
  queue refuses it, for a conflict (main goes in) or a failure on the combined
  build (a fix batch), and the head that leaves merges under the same go, with
  no fresh ask. A mechanical update onto main (merge main in, never rebase or
  force-push) changes no behavior or scope.
- `<head sha>` is the full sha of the head you checked. A merge set to run once
  checks pass is that merge in one chain after them, never `--auto`, so a commit
  the go does not cover, pushed after it, is never merged; a pinned merge that
  finds a moved head does not happen, and you report it. Start the chain from
  your worktree by its own record, the every-role part's recipe, so a park keeps
  it (spec `#gates-merge-check`), on Claude as a background task of your own.
  Where the target's CI runs on the PR:

```sh
mkdir -p "$(git rev-parse --git-dir)/pids" && setsid -w sh -c 'echo $$ > "$(git rev-parse --git-dir)/pids/merge-<pr>"; exec timeout -k 10s <limit> sh -c "gh pr checks <pr> --watch --fail-fast && gh pr merge <pr> --merge --match-head-commit <head sha>"'
```

  Where it does not, the box's suite and the merge, from a checkout of
  `<head sha>`, `SUITE` the suite's command alone, its lock asks in `[asks]`,
  in a script when it holds quotes:

```sh
mkdir -p "$(git rev-parse --git-dir)/pids" && setsid -w sh -c 'echo $$ > "$(git rev-parse --git-dir)/pids/merge-<pr>"; exec octo-lite-lock --merge [asks] timeout -k 10s <limit> sh -c "SUITE && gh pr merge <pr> --merge --match-head-commit <head sha>"'
```

- When a merge set to run once checks pass starts: for a fix PR, or one whose QA the target's QA rules skip, it starts the moment its last
  other step ends, its review clear, so it merges or queues the moment checks
  pass: its code reviewer starts it with the verdict that leaves nothing to
  fix, on the head that verdict judged, where the target's CI runs on the PR
  and no capture runs before its merge; else the lane owner (spec
  `#delivery-green`).
- The merge completes the worklane only once `gh pr view <pr> --json state`
  reads `MERGED`, a queue entry watched until it merges or the queue refuses
  it (the head then changes, as above). Move the primary Linear issue to Done, the
  team's completed state, and stop the lane. Do not assume deployment-named
  states exist.
- Verify the state change landed, whether performed by repository automation
  or by the owning agent. Do not claim a hook succeeded without readback.
- Record merge and deployment evidence separately. A completion state does
  not establish which environment serves the code. Do not regress completed
  issues or create workflow states merely to match stale instructions.

## Boundaries

- Do not create, update, close, label, or comment on GitHub issues for
  Linear-first work unless the operator explicitly asks.
- Do not create workflow labels beyond `octo-lite:ready` in GitHub-first work
  unless the operator explicitly asks.
- Do not create extra PRs for the same issue.
- No agent approves as the human reviewer.
- Who merges is Merge And Linear Sync above: the agent that records a go, the
  lane owner, or a fix PR's code reviewer starting its merge; no other role.
