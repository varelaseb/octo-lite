---
name: frontend-design
description: Design a screen from a brief of who uses it and what they must see first, lead with the decision, compose it, and check it in order. Use when shaping, prototyping, building, or reworking any user or admin screen, such as a page, flow, dashboard, admin panel, or report summary, or when work touches UI, styling, interaction, or visual polish.
---

# Frontend Design

## Communication Style

Be extremely concise. Sacrifice grammar for the sake of concision.
No em-dashes or en-dashes. Ever.

When the target has a domain-specific UI skill or design constitution, load it
before making visual or interaction decisions. That source supplies the local
language and outranks this skill only where it states its own rule; this skill
supplies the general frontend practice, which still holds wherever that source
is silent.

## Accepted mockup

A screen the brief names an accepted mockup for is built from that mockup, not
from judgment, and checked against each of its frames at that frame's width, as
`agents/implementer.md` states (spec `#delivery-mockup`). The practice below
fills only what no mockup draws and never overrides one.

## Screen brief

Before any mockup, direction, or code of a new or reworked screen (spec
`#roles-screen-brief`). Build to the spec's brief for it; where the spec has
none, write it first: in the spec when you shape, else in your report. A change
that leaves the screen's job and order alone, such as a padding fix, needs none.

State it as fact, from the stories, product, and data, and find out what you do
not know. Never ask the human for a part of it or offer him a default to
confirm. A few lines, each choice with its why in everyday words:

- Job: who uses it, what they are there to get done, the moment that succeeds.
- Order: what they see first, second, third.
- Left out: what the screen does not carry.

No type, spacing, color, or motion: the design system holds those.

> Job: a new owner invites a few colleagues and sees who has not joined. Why: a
> workspace of one rarely lasts.
> Order: the invite field and its button, the people and their status, roles.
> Why: inviting is why they came.
> Left out: a separate copy-link section. Why: it competes with the invite.

## Decision first

A screen leads with what its brief puts first. On one someone decides from, a
dashboard, admin panel, or report summary, that is the decision (spec
`#roles-decision-first`):

- Lead with the outcome that changed or what needs action, and the act to take.
- Put the breakdown, the method, and rare controls one press deeper. Never tuck
  away a fact that would change the decision.
- Group and name parts by the jobs their users do, never by the services,
  tables, or vendors behind them.
- Show a before and after also as bars in proportion and a status color, so
  direction and size read before the words. The design system holds the color
  values; color is never the only cue.

## Composing

- Pick the pattern from the job: find or review many, a list with filters and a
  detail view; watch and act, what needs attention then its detail; create or
  edit one, a one-column form with one save; a process, short steps with
  progress; nothing yet, an empty state offering the first act.
- One main action per screen; the rest look quieter.
- Let the layout do the explaining: grouping, order, alignment, and spacing show
  what each part is and how the parts relate. Group with space before boxes or
  dividers. Add a caption, helper line, or subtitle only where the layout cannot
  show it.
- Fill it with real content: long names, real numbers, a real count of rows.
- For every user-facing string and number, load `clean-copy`.

## Check order

Look at the rendered screen against its brief, in this order. Fix the first
level that fails before you look at the next.

1. Job: it gets the brief's job done.
2. Flow: no going back, nothing to remember from the last screen.
3. Eye: it lands first, second, third where the brief says.
4. Main action: unmistakable, and what can be pressed looks it.
5. Consistency: with itself, the design system, the product.
6. Craft: alignment, spacing, contrast, every state, narrow widths.

## Taste words

A taste word names a problem on the screen. Find its mechanism, fix that, and
say what you read it as and what changed (spec `#delivery-note-problem`):

- Clean: too many parts. Remove, then space the groups.
- Premium: too much shouts. Fewer colors, more space, surer type.
- Make it pop: the main thing is not winning. Quiet what surrounds it.

## Scope

- Respect existing design systems, component libraries, tokens, and patterns.
- Build the actual requested interface, not a marketing placeholder.
- Keep layouts responsive, readable, and free of text overlap.
- Use target repo assets and UI libraries before inventing new ones.
- Use icons for common tool actions when the project has an icon library.
- Validate through the target repo's normal checks and browser/screenshot
  evidence when the issue or repo convention calls for it, each check and
  server as the every-role part (`agents/parts/every-role.md`) runs one.

## Boundaries

- Do not redesign unrelated surfaces.
- Do not introduce a new design system unless the issue explicitly asks.
- Do not hide incomplete behavior behind decorative UI.
- Stop for shaping (octo-lite spec `#gates-list`) when visual requirements,
  brand constraints, or acceptance evidence are ambiguous. A missing screen
  brief is never such a stop: write it.
- Where no mockup draws the screen, treat design guidance as agent judgment.
  Do not turn it into product code, lint gates, or new enforcement machinery
  unless the issue explicitly asks.

Brief, composing, check order, and taste words adapted from "Design
articulation" by Chris Halaska, Halaska Studio.
