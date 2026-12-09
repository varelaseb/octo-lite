---
name: push
description: Push the current octo-lite branch and create or update the linked GitHub PR using the target repo's conventions and validation evidence.
---

# Push

## Communication Style

Be extremely concise. Sacrifice grammar for the sake of concision.
No em-dashes or en-dashes. Ever.

Use this skill when an implementer needs to publish branch changes and open or
update the PR for shaped Linear-first work or an explicitly GitHub-first issue.

## Prerequisites

- Push and open a PR only as [consent](../octo-lite-github/SKILL.md#consent) allows. Otherwise stop at local commits and report.
- `gh auth status` succeeds.
- `git remote -v` shows the intended target repo.
- Target repo validation has run or the failure is recorded with rationale.

## Workflow

1. Identify the branch with `git branch --show-current`.
2. Verify the branch matches the target repo convention. For Linear-first work,
   prefer the repo's existing branch convention or
   `octo-lite/<linear-key-lower>-<slug>`; for GitHub-first work, use
   `octo-lite/<issue-number>-<slug>`.
3. Push with upstream tracking, naming the branch, as its own command (never
   `HEAD`, never chained): `git push -u origin <branch>`.
4. If push is rejected because the branch is stale, use the `pull` skill,
   which reruns validation, then push again. Never force-push,
   `--force-with-lease` included: a pushed branch is never rebased or
   force-pushed.
5. Prove each commit you will report (spec `#gates-push-proof`):
   `git fetch origin <branch>`, then
   `git merge-base --is-ancestor <commit> origin/<branch>` per commit. One that
   fails, such as one made on a worktree that left its branch, goes onto the
   branch (merge it, keeping its id) and is pushed first, then proved again.
6. Create or update exactly one PR for the issue.
7. PR title should match the Linear issue or GitHub issue title unless the
   target repo has a stronger convention.
8. For Linear-first work, PR body must start with `Closes <LINEAR-KEY>` lines,
   one for the spec issue and each implementation ticket, as implement-spec
   puts them, and include `## Summary` and `## Validation`. For GitHub-first
   work, PR body must start with `Closes #<issue-number>` and include those
   sections.
9. Return the PR URL.

Do not merge. Surface auth, permissions, branch protection, and workflow errors
directly instead of changing remotes or bypassing policy.
