# Operating Model: Elastic Burst-First Compute & 3-Second Decision UI

1. **Keep the Agent Box Free for Thinking & Orchestration (Zero Box Contention):**
   - Fixed coordinator boxes (this box, CRM box, Octo-Lite/AA box) exist to run agents, git, and sub-5-second single-file syntax/lint checks, NEVER concurrent multi-core builds, `npm ci` storms, full/heavy test suites, or local headless Chromium QA captures (`spec/domains/octo-lite.spec.html#roles-burst-offload`).
   - Provision every new or resumed worktree in `<1s` with `fast-worktree <worktree-path> [branch-name] [base-ref]`: it hard-links lockfile-SHA256-verified `node_modules` (`cp -al`, `<0.5s`) from `~/.cache/octo-lite/nm-cas/<rel>/<sha256>` or a verified checkout (`spec/domains/disk.spec.html#share-link`), falling back to a clean `npm ci` (and seeding the CAS cache under lock) ONLY when `package-lock.json` SHA256 changes, and skip local installs altogether when validation runs on a remote burst image that already carries dependencies.
   - Offload heavy builds, affected test suites (whenever box 1m load >= 75% of cores or run > 15s), and all full-suite / browser / QA capture runs onto elastic scale-to-zero cloud burst compute:
     * **Draft-First Cloud CI:** Push early and freely to a Draft PR so the 100+ core cloud Spot runner pool executes static gates, builds, and affected tests in parallel off-box (`spec/domains/octo-lite.spec.html#delivery-publish`).
     * **Ephemeral High-Core Spot Machines (`gcp-runner.sh` / `~/.config/annotateanything/qa-runner.toml` / target remote runner):** Run QA captures and off-box test machines on high-CPU ephemeral GCP Spot VMs (`16-32+` vCPUs, hard `--max-run-duration` TTL + process-exit reaper, `$0` idle cost), outside `octo-lite-lock`.
2. **Compound Pipeline Sequencing:**
   - Merge CI, build, deploy, and burst-compute accelerators ahead of feature batches whenever ready so every subsequent PR rides the faster pipeline (`HEADGREEN` 0-wait merge queue + 32-core cached Cloud Builds + 40s tree-reuse).
   - Ship each ready fix at once, those that merge cleanly together as one batch, live within about 3 h of its checks passing, unless a hold line names why (`spec/domains/octo-lite.spec.html#delivery-ship`).
3. **Non-Brittle & Permanently Fast Product Engineering:**
   - Use standard, boring primitives (parallel `Promise.all` queries, narrower SQL projections, indexed `O(log N)` bounded queries, lazy React splits, front-loaded MP4 `moov`, direct streaming to GPU STT). No Service Workers, custom IndexedDB feed caches, or background page pre-renders.
   - Lock every speed and bundle gain permanently by lowering `first-load-budget` and `media-speed` CI ceilings in the same PR.
4. **3-Second Decision UI & TopicFinder Vocabulary:**
   - Every user, Admin, Visual Lab, and report surface starts from its brief (`spec/domains/octo-lite.spec.html#roles-screen-brief`), leads with what its brief puts first, the decision where someone decides from it, depth one press deeper (`#roles-decision-first`), in plain words and numbers, each shown once (`#roles-plain-words`), and lets the layout explain, with no redundant string (`#roles-layout-explains`, `#roles-clean-copy`, `#roles-no-tautology`).
   - **TopicFinder Vocabulary:** Use `outlier`, `climbing`, `Topics behind your outliers` across every surface; never use retired words (`hit`, `win`, `winning reels`, `flop`, `breakout`, `blew up`, `popping`, `taking off`).
5. **`<12s` Pre-Ping Motion Video Proof (`spec/domains/octo-lite.spec.html#delivery-pre-ping-video`):**
   - Before pinging the human for spec review or merge approval on any visible UI or interaction change, capture and verify a crisp `<12s` walkthrough video showing the real `Before -> After` or trigger-to-outcome flow in motion with zero dead wait frames, broken layouts, or cut-off final states.
6. **High-Agency, Non-Caging Execution (`claude` & `agy` Antigravity Carbon):**
   - Role contracts set clear boundaries (the two human gates, isolated worktrees, push proof, one writer per branch) and leave implementation judgement, tool orchestration, and parallel subagent or burst-compute dispatch to the agent.
