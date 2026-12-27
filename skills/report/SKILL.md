---
name: report
description: Answer a human a question in writing as a report, an executive summary and its research findings, two self-contained pages per question that Proof publishes for comments. Any agent loads it to write one, a researcher, a lane owner, or the fleet operator.
---

# Report

Be extremely concise. Sacrifice grammar for the sake of concision.
No em-dashes or en-dashes. Ever.

Spec: octo-lite [`spec/domains/octo-lite.spec.html#roles-report`](https://github.com/varelaseb/octo-lite/blob/main/spec/domains/octo-lite.spec.html#roles-report), its [summary](https://github.com/varelaseb/octo-lite/blob/main/spec/domains/octo-lite.spec.html#roles-report-summary), [pictures](https://github.com/varelaseb/octo-lite/blob/main/spec/domains/octo-lite.spec.html#roles-report-visual), [gallery](https://github.com/varelaseb/octo-lite/blob/main/spec/domains/octo-lite.spec.html#roles-report-gallery), and [findings](https://github.com/varelaseb/octo-lite/blob/main/spec/domains/octo-lite.spec.html#roles-report-findings).
A report is an output, never a spec: it is never on a branch.

## Folder

One folder per question, named `<question>` or `<name>`, lowercase `[a-z0-9-]+`, never reused:

- In a lane: `$(octo-lite-state)/lanes/<lane record name>-notes/reports/<question>/`. It moves into the archive with the lane's notes at lane close.
- Outside any lane: `$(octo-lite-state)/research/<name>/`.

Files:

- `summary.html`, the executive summary, and `findings.html`, the research findings: the latest round.
- `round-<n>/summary.html` and `round-<n>/findings.html`, each earlier round, `n` from 1.
- Everything a page shows sits in the folder, linked relatively.
- Every folder and file name in it is `[a-z0-9-]+`, plus `.html` or an asset's extension; no dotfiles.

Each page is self-contained HTML that needs no script: `<!doctype html>`, `<meta name="viewport" content="width=device-width, initial-scale=1">`, its `<title>` the report title, its styles in one `<style>`. Proof's page policy allows only the comment layer it injects, so a page has no `<script>`, form, frame, or plugin: a picture is inline SVG or an image in the folder (Pictures).

## Blocks

- Every block, such as a heading, paragraph, finding, chart, question, or list item, is an element with `data-anchor="<id>"` and the same `id`, unique on its page, so a link's `#<id>` lands on it. Keep a block's id across rounds while the block lives; a new block gets a new id.
- A question block also carries `data-answers="A, B, C"`, your pick first, no comma inside an answer, and shows the pick's reason in one line.
- A claim links the finding behind it: `findings.html#<id>`.
- Load no comment layer and write no `data-comment-*` attribute: Proof injects the layer and sets every comment attribute itself, labelling a block by its own heading, else its text, and offering a question's `data-answers` as starters. A block's thread follows its id across rounds.

## Summary

A reader who is not an engineer takes it in within minutes, on a phone or a desktop. It carries only what bears on the question. [Decision first](../frontend-design/SKILL.md#decision-first) and [`clean-copy`](../clean-copy/SKILL.md), its words and numbers, always apply, whatever the Look.

- Headline: the answer, in one plain sentence. Under it one plain line and at most three numbers that carry it, each beside what it compares to, such as `62% of teams, against 30% a year ago`.
- Each section's heading states its finding as a sentence, never a topic label, and shows that finding as its picture (Pictures), visual first (spec `#roles-report-visual`): prose only where its table leaves it, the headline and its line, each heading, a caption, a question's pick and reason, and the closing line. The findings decide the sections and their pictures; there is no fixed template. A finding that is a change shows before beside after on one scale. A question about how a screen should look or work is a Gallery.
- Each decision it needs is one question block, a shaping ask (octo-lite spec `#gates-list`), naming its answers, your pick first with its one-line reason, where the reader meets the findings it rests on. The comment control offers the answers as starters.
- Every claim links its finding.
- Closing line: how the research was done, what it read and whether it changed anything (`read production without changing it`), what it cost, whose names it shows, and when. A later round links the round before here (Rounds).
- No customer's name or personal data, anywhere.
- Nothing scrolls sideways at a phone's width: stack what a wide table would show.

## Pictures

Spec [`#roles-report-visual`](https://github.com/varelaseb/octo-lite/blob/main/spec/domains/octo-lite.spec.html#roles-report-visual) and its [table](https://github.com/varelaseb/octo-lite/blob/main/spec/domains/octo-lite.spec.html#roles-report-visual-table) say what each kind of finding shows as; this is how each is drawn on a page with no script.

- Every picture is a `<figure data-anchor>` block: the picture itself, an `svg` or `img`, inside `<a href="findings.html#<id>">`, the finding it is drawn from, so a press lands on what it was read from; its `<figcaption>` the caption. It shows only what that finding keeps: no value, part, or screen the findings do not.
- Draw at the phone's width: an SVG `viewBox` 358 wide, its text 13 or larger in those units, and `svg, img { width: 100%; height: auto; display: block }`, so a phone shows it 1:1 and reads without zoom, a desktop larger, never smaller. A picture wider than that stacks its parts down the page.
- Draw in the page's colors: `currentColor` for text and lines, fills from variables the page's `<style>` sets, each with its value under `@media (prefers-color-scheme: dark)`; an image sits in a hairline frame (`border: 1px solid`) so a light screen reads against the dark page.
- Chart, a finding that is data: inline SVG of the real values, each bar or point labelled with its name and value in plain words, the comparison in the same chart as its own bar or a named reference line, the unit named once. A value the headline already shows is not written again on its bar, which keeps its name; every other bar keeps its value.
- Diagram, a finding that is a mechanism: inline SVG of its parts as labelled boxes and their connections as lines with an arrowhead (`<marker>`), each label in the reader's words, flowing down the page so it fits the phone's width.
- Screen, a finding that is how a screen looks or works: a capture of the shipped product from its own page, whole, into `screens/<product>-<what>.png` in the folder, a short browser job by the every-role part (`agents/parts/every-role.md`, `octo-lite-lock --short`):

  ```sh
  node ~/.claude/skills/report/capture.mjs <url> <report folder>/screens/<name>.png [--width 1280] [--dark]
  ```

  The summary shows it as `<img src="screens/<name>.png" alt="<product>: <what>" loading="lazy">`, cropped by CSS to the part its caption is about (`aspect-ratio: 4 / 3; object-fit: cover; object-position: <x> <y>`) when whole is too tall; its finding shows the file whole.
- Options, a finding that is a practice or a choice: the options side by side in a grid (`grid-template-columns: repeat(auto-fit, minmax(150px, 1fr))`), each a block with its real example, a screen or a quote, and who follows it, linking its finding.

## Gallery

Spec [`#roles-report-gallery`](https://github.com/varelaseb/octo-lite/blob/main/spec/domains/octo-lite.spec.html#roles-report-gallery) and its [figure](https://github.com/varelaseb/octo-lite/blob/main/spec/domains/octo-lite.spec.html#roles-report-gallery-figure): the summary of a question about how a screen should look or work. Its layout and marks:

- Under the headline and its line, one `<section data-anchor>` per decision; its `<h2>` the conclusion the screens draw for the reader's use, as a sentence.
- Then its screens, each a Pictures screen, in a grid of `minmax(150px, 1fr)` columns, its caption `<product>: <what it does there>.`, its `img` linking the finding that shows it whole.
- Then its two ideas, each a Pictures figure with class `idea`, the pick also `pick` (a solid accent frame, the other dashed), its `img` the Stageshow still `ideas/<name>.png`, inside the link to its finding (Findings); its caption `<strong>Idea, the pick: <name>.</strong>` then one line, what it takes from which screens, each linking that screen's finding, and why it fits.
- Then the group's question, a question block (Blocks) naming the two ideas as its answers, the pick first: `<p data-anchor="<id>" id="<id>" data-answers="<pick>, <other>">Which: <pick>, <other>.</p>`. The pick's reason is its idea's line, so the question carries nothing more.
- No other prose on the page but the closing line (Summary).
- Each idea is a still drawn with the `stageshow` skill on the reader's product's screen in the product's look (its `references/looks.md`, From a codebase), or, for a question about no product of the reader's, on a screen for that use. Work in a copy of the skill folder in your scratch, never in the skill itself, its packages hard-linked as the every-role part links packages:

  ```sh
  s=$(readlink -f ~/.claude/skills/stageshow); d="$TMPDIR/stageshow"; mkdir -p "$d"
  for f in "$s"/*; do [ "$f" = "$s/node_modules" ] && cp -al "$f" "$d/" || cp -r "$f" "$d/"; done
  ```

  Then follow its `SKILL.md` Workflow for a still in that copy: the closest gold copied into its `examples/<name>/`, the preview served from the copy (`npm run dev` there) as the every-role part runs a server, and the still filmed into the folder, a short browser job, until `--gate` ends `rehearsal passed`:

  ```sh
  node scripts/film.mjs "<preview>/?capture=<name>" --select '#example' --still --gate --out <report folder>/ideas/<name>.png
  ```

  Stageshow missing, no `~/.claude/skills/stageshow/SKILL.md` or its `film.mjs` starting no browser: each idea's figure holds its line alone, and your last report names Stageshow missing, so the report's owner reports it once as a problem of the box (spec `#roles-box-problem`).

## Findings

Every finding the research made, whether or not the summary uses it. In this order:

1. The plan: each answer the question could have and the evidence that would settle it.
2. The findings: one `<article class="finding">` block each, giving the finding in one sentence, its source linked at the exact place (a page's anchor, a post, a file's line at a commit, or a query with what it read, as a file in the folder), the date read as `<time>`, and its trust label as `<span class="trust">`. A finding a picture is drawn from keeps what the spec's [table](https://github.com/varelaseb/octo-lite/blob/main/spec/domains/octo-lite.spec.html#roles-report-visual-table) says, here: a chart's values as a `<table>` in the finding or a file in the folder it links, with the query or page they were read from; a diagram's source linked at the place it states the mechanism; a screen whole, its `<img>` in the finding, with its product, the page it was captured from as the source link, and the date read; an option's example's source; an idea's still whole, its `<img>` in the finding, with what it takes from which screens, each linking that screen's finding as its sources, the date drawn, and `primary`, the writer being its source. Trust labels:
   - `paper`: a peer-reviewed study.
   - `preprint`: a study not yet peer reviewed.
   - `primary`: from the source's own owner, such as a platform's own help page.
   - `practitioner`: a named person's or team's own account of what they do or found, such as an engineering post or a post on X.
   - `vendor`: a seller's claim about itself.
   - `unverified`: from memory, when the source could not be fetched.

   A study's finding names its authors, year, venue, link by DOI or preprint id, what it measured and on how many, and the number the summary uses. A practice's finding names who follows it, when they said so, and any practice it replaced. A post's finding names its author, date, and link. A finding links its source and never restates another finding.
3. Dead ends: each direction tried that came to nothing, such as a search that found nothing, a source that did not hold up, or an answer the evidence ruled out, with what was tried and why it failed.
4. Gaps: each source sought and not read, why, and what that leaves unknown.

## Look

Draw both light and dark, through `@media (prefers-color-scheme: dark)`. Draw in the target product's own design system when its root `AGENTS.md` or `CLAUDE.md` declares one, such as a `DESIGN.md`: its type, colors, and shared parts, their tokens and styles copied into the page's `<style>` and any font file into the folder, so the report reads as the product's own document. With none declared, the look is yours, by `frontend-design`.

## Rounds

A hand-off on either page starts the next round. Before rewriting, move the top-level pair and what only it shows into `round-<n>/`, `n` the round it was, and add `../` to each of its relative links that leaves that pair. Then read the round before's findings, its dead ends first, retry none of them, and rewrite both pages for what the round settles: the summary answers each comment's point and its closing line links `round-<n>/summary.html`, the round before.

## Self-check

Before any link to the report goes out, run the skill's `self-check.mjs` on the report folder, as the every-role part (`agents/parts/every-role.md`) runs a test: it renders the summary at a phone's width and a desktop's, checks every link and image in every page of the folder, and that each picture of the summary links a finding (it finds its [driver and browser](../../spec/domains/install.spec.html#install-recorder) itself, so set nothing by hand):

```sh
node ~/.claude/skills/report/self-check.mjs <report folder>
```

Then:

1. Read each screenshot in `$TMPDIR`, phone light and dark and desktop, as the reader would, knowing only the question, and fix what reads unclear: a picture's labels read on the phone without zoom, and against the dark page.
2. Fix each line it prints; a site that refuses a script but opens in WebFetch is fine. The script checks an outside link's page, not its `#`: open each outside link with one and see it lands where it names.
3. Read the summary once more: every claim links a finding, and every finding links its source.

## Publishing

Proof serves the folder, each page as a host of Spec Chat's comment layer, at the report's address, under Proof's address, the evidence address the box's operating model names:

- A lane report: `<Proof's address>/reports/<lane record name>/<question>/`. Proof reads it from the lane's notes, else from their archive, so the address outlives the lane.
- Outside any lane: `<Proof's address>/research/<name>/`.

The folder's address shows `summary.html`; `findings.html`, `round-<n>/`, whose index is its `summary.html`, and each asset sit at their paths under it. Only once the self-check passes does the address go to anyone.

- A lane report's comments land in the lane's review scope, its slug the lane record's `issue` lowercased with the hyphen removed (`ANN-336` is `ann336`), and its hand-off wakes the lane owner. The owner registers that scope row when the lane has none, `review-host register --slug <slug> --owner "${HERDR_SESSION:-default}/$HERDR_PANE_ID"`, and removes it at teardown with the lane's other review rows.
- A report outside any lane: its comments land in the fleet operator's scope row, slug `operator`, which the fleet operator registers once the same way, and wake it.
- On a box without Proof the report is still written; its owner reports Proof missing once as a problem of the box, naming the folder.
