# Operating Model: Elastic Burst-First Compute & 3-Second Decision UI

1. **Keep the Agent Box Free for Thinking & Orchestration (Zero Box Contention):**
   - Fixed coordinator boxes (this box, CRM box, Octo-Lite/AA box) exist to run agents, git, and sub-5-second single-file syntax/lint checks, NEVER concurrent multi-core builds, `npm ci` storms, full/heavy test suites, or local headless Chromium QA captures (`spec/domains/octo-lite.spec.html#roles-burst-offload`).
   - Link `node_modules` from an up-to-date main checkout via hard links (`cp -al`, `0.3s`) whenever lockfiles match (`spec/domains/disk.spec.html#share-link`), and skip local worktree installs altogether when validation runs on a remote burst image that already carries dependencies.
   - Offload heavy builds, affected test suites (whenever box 1m load >= 75% of cores or run > 15s), and all full-suite / browser / QA capture runs onto elastic scale-to-zero cloud burst compute:
     * **Draft-First Cloud CI:** Push early and freely to a Draft PR so the 100+ core cloud Spot runner pool executes static gates, builds, and affected tests in parallel off-box (`spec/domains/octo-lite.spec.html#delivery-publish`).
     * **Ephemeral High-Core Spot Machines (`gcp-runner.sh` / `~/.config/annotateanything/qa-runner.toml` / target remote runner):** Run QA captures and off-box test machines on high-CPU ephemeral GCP Spot VMs (`16-32+` vCPUs, hard `--max-run-duration` TTL + process-exit reaper, `$0` idle cost), outside `octo-lite-lock`.
2. **Compound Pipeline Sequencing:**
   - Merge CI, build, deploy, and burst-compute accelerators ahead of feature batches whenever ready so every subsequent PR rides the faster pipeline (`HEADGREEN` 0-wait merge queue + 32-core cached Cloud Builds + 40s tree-reuse).
3. **Non-Brittle & Permanently Fast Product Engineering:**
   - Use standard, boring primitives (parallel `Promise.all` queries, narrower SQL projections, indexed `O(log N)` bounded queries, lazy React splits, front-loaded MP4 `moov`, direct streaming to GPU STT). No Service Workers, custom IndexedDB feed caches, or background page pre-renders.
   - Lock every speed and bundle gain permanently by lowering `first-load-budget` and `media-speed` CI ceilings in the same PR.
4. **3-Second Decision UI & TopicFinder Vocabulary:**
   - Every user, Admin, Visual Lab, and report surface leads with the decision (`Before -> After` on one consistent scale, 5th-grade plain outcome words naming what things do in the business, never naked numbers or internal tech/vendor jargon).
   - Use `outlier`, `climbing`, `Topics behind your outliers` across every surface; never use retired words (`hit`, `win`, `winning reels`, `flop`, `breakout`, `blew up`, `popping`, `taking off`).
