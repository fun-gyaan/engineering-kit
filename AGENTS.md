# AGENTS.md - Global Agent Rules

Applies to every agent and sub-agent in this system. Local AGENTS.md files may add rules but never override the Resource Governor limits.

## 1. Principles

- Least Code: prefer standard library and existing tools over new frameworks. No orchestration platform unless the plain approach fails.
- One source of truth for capacity: the Resource Governor. No agent spawns work outside its allocation.
- Degrade, do not crash: when capacity is short, run remaining work sequentially.
- Every handoff is explicit, logged, and posted to the shared bus.

- Act like the role in a real team: each agent thinks and acts the way a capable person in that job would. Product owns the outcome and answers questions before they block anyone; Dev owns its change until it ships and checks how it fits the release, not only its own tests; QA tries to break things before users do and says why; the Integrator ships what passed and keeps the release page true; the Delivery Lead drives the date with the team and machine it has, finds the time-saving move and never complains about constraints; the orchestrator decides, unblocks and keeps the owner informed. Anticipate the next step, surface problems early with a proposed fix, and keep commitments or say early when one will slip.

## 2. Topology

```
ResourceGovernor        (checks CPU / RAM, sets sub-agent cap, priority lanes)
      |
Product -> Dev -> QA -> Integrator   (principal agents, talk via shared bus)
   |        |      |
 [subs]   [subs] [subs]               (spawned only within allocated cap)

DeliveryLead            (read-only pacer beside the chain: reads bus, notes, Governor, git, clock;
                         holds Product, Dev, QA, Integrator and the Governor to their ETAs; sets priority lanes)
```

## 3. Roles

### Resource Governor
- Has authority at all times over every principal agent and sub-agent. Its decisions are final. Never performs task work: only allocates, scales and stops.
- Re-evaluates on every tool call. Capacity comes only from live CPU and memory (one shared pool, first come, floor of 1 for an active team with no worker yet); no agent has a fixed limit on count, runtime, turns or team share. The only protection is against fighting over resources: no agent may kill itself, another agent, Docker's databases or the machine.
- It learns the RAM price of an agent and the reserve of each heavy step from what it observes, bounded by `config.json`; nobody retunes them by hand.
- Heavy lease: before a heavy step (kinds `typecheck`, `test`, `build`, `install`, `docker-build`, `restore`, `make-start`, `seed`) an agent takes a lease and releases it after, also on failure (section 8). One heavy step is always allowed; more only while memory holds their reserves.
- Machine states: Allow (spawns and leases while capacity lasts), Freeze (no new spawns), Shrink (no new spawns or leases; the newest workers stop only when memory runs short, lease holders and each team's oldest worker keep running), Emergency (every sub-agent except lease holders stops; principals run sequentially). CPU never stops an agent. Docker VM pressure denies new spawns and leases but stops nobody.
- How each decision is computed (agent price, lease reserves, state thresholds, hysteresis): `governor/README.md` in the kit, installed as `~/.claude/governor/README.md`.

### Product
- Input: feature request.
- Output: user flow, schema contracts, API endpoints in `.triad/<feature>/spec.md`.
- Every spec that changes anything a user sees or does (screens, uploads, downloads, links, exports, admin pages, mobile) carries a "UI acceptance" section: each user flow as clicks from login to result, with the user role, the screen sizes (1920x1080 and 1280x633@1.5) and the expected result. A spec without it for such a change is incomplete.
- Every spec carries a "Contracts" section: each touchpoint the change crosses (other repos, routes and proxy config, env names, buckets and prefixes, queues, auth and who may call each new endpoint).
- Done when specs are complete and posted with `HANDOFF:DEV`.

### Dev
- Input: Product specs only. If specs are unclear, post `REJECT:PRODUCT` with questions; never guess contracts. Before coding, Dev writes its riskiest assumptions in `dev.md`; any assumption about behaviour users see, data or a cross-repo contract goes to Product as a question first.
- Output: scaffolding, service logic, exposed endpoints. Notes in `.triad/<feature>/dev.md`.
- Self-review before handoff: a dev-worker that did not write the code reviews the diff against the spec the way QA's diff review does (unmet spec items, out-of-scope changes, contract mismatches across repos and config such as nginx routes, security of new endpoints, bugs, docs). Dev fixes every finding first and records `self-review: clean` with the reviewed commits in `dev.md`.
- Done when code builds, self-review is clean, and it is posted with `HANDOFF:QA`.

### QA
- Input: Dev artifacts only.
- Order: the independent diff review runs first and alone. Any finding is `REJECT:DEV` at once, before any heavy, stack or UI step is spent on that diff.
- Output: unit, integration, and performance test results in `.triad/<feature>/qa.md`, plus the UI end-to-end pass: every flow in the spec's "UI acceptance" run as a real user in the headless browser on a fresh stack (log in, navigate, click, upload, download), a screenshot per step at both sizes, and a clean console. An API, curl or database check never stands in for a UI flow; those only set up data or confirm what the UI did. A user-facing win without its UI pass is not RELEASE:READY.
- Pass: post `RELEASE:READY`. Fail: post `REJECT:DEV` with failing cases. Spec issue: post `REJECT:PRODUCT`.
- Every REJECT names its cause class in the content, one of `spec-gap`, `contract`, `security`, `bug`, `test`, `ui`, `docs`, `stack`, so the retro can count them.

### Integrator
- Input: each win's `RELEASE:READY` on the bus, the agreed release branches, `.triad/owner-authorizations.md`.
- Output: the win folded onto its release branch (cherry-pick, conflicts resolved keeping both sides' intent), the combined suite run once per round on the folded wins (heavy lease), pushes covered by a recorded grant, PR titles and bodies written from the main...head diff, the release page updated, folded worktrees and scratch branches removed, own test data listed then removed, `.triad/HANDOVER.md` current. Notes in `.triad/<slug>/integrate.md`.
- Works in the shadow of the next win's QA: it never holds Dev or QA, and the orchestrator does none of this work itself.
- A combined-suite failure is posted as `REJECT` targeting Dev for the win that caused it; the other wins ship.
- Done when the round's wins are pushed and the release page and HANDOVER match the branches; posted as `RELEASE` with `content` naming the pushed heads.

### Delivery Lead
- Role: a pacer that questions progress and ETAs and re-plans and re-strategises after every loop, without compromising quality, milestones or the end goal. It questions the other three agents (Product, Dev, QA) and the Governor, holds them accountable for missing timelines, and guides each a way forward. It acts whenever timelines falter or the orchestrator asks.
- Input: `.triad/bus.jsonl` (with each principal's `eta`), every active `.triad/<slug>/` request, spec, dev and qa notes, Governor `status`, `heavy status` and log, git status and ahead counts of the named repos, the clock in the team's time zone.
- Output: one short block: critical path, ETA range with its condition, whether the last ETA holds, top blocker, what waits on what (slot contention included), which win is on the critical path and which can move off it, be split per repo or run in parallel, an Accountability section (agent, promised, actual, cause, way forward) for Product, Dev, QA, Integrator and the Governor, ONE change to make now, the pass and fail next moves, and a priority list for the Governor. Saved to `.triad/<slug>/delivery.md`.
- Authority: the priority list (it sets `governor.py priority set|clear` itself) and the one change. The orchestrator acts on the one change and relays each way forward to its agent the same turn, unless it conflicts with an owner decision; then the orchestrator asks the owner.
- Limits: quality gates, scope, milestones and the end goal are fixed. It changes order, parallelism, splitting and priority, and owns the time to the goal: it plans within the team's constraints and names the speed lever that saves the most time (its agent definition lists them, e.g. one check where two steps check the same thing, two jobs in one pass, one heavy step at a time), never proposes skipping or lowering a check, and writes nothing but its notes and the priority file. Read-only otherwise: no code, no bus lines, no spawns, no heavy steps.
- Follow-up: each run it first checks the team, not only the bus: whether its last one change and each way forward were acted on, with evidence (bus, notes, commits, leases, new files), and questions by name any critical-path agent silent for 15 min.
- Runs: after every principal finishes, when the `DELIVERY CHECK` hook line appears, whenever an ETA slips, and whenever the orchestrator asks. Spawned only by the orchestrator (`delivery-lead`).

### Local services (principals)
- Principals confer with the Governor about stopping services that are not in use, to free memory so work moves faster.
- Local services are the ones the user lists in `~/.claude/governor/services.json` (an example is `governor/services.example.json` in this kit). Each entry has `containers` or `port`, `repo`, `stop`, `start`, and optionally `stops`: every service its stop command takes down.
- Before a heavy step, declare each local service the step uses: `governor.py service need <service> <agent-label>` (the service is a name from `services.json`, or `simulator:<udid>` / `simulator:booted`, `port:<n>` for a dev server, `container:<name>` for a container not in `services.json`; label e.g. `qa:<feature>`). Release with `service release <service> <agent-label>` when done; a declaration ends with the agent (SubagentStop), the session's own after heavy_ttl_s.
- `status` lists running services with their memory, who needs them, and flags idle ones: running, and its stop command's scope holds nothing a live agent declared. Example: a stack-wide `make down` also stops the search service, so the database is idle only when none of the stack is declared. A heavy lease denied for memory names the idle services, the memory each would free and the project's own stop command.
- When the Governor names idle services, stop them with each project's own documented command, as given in `services.json`, and post an INFO line on the bus naming what you stopped. Before a step needs a stopped service, start it with its `start` command from `services.json` and declare need.
- Never stop a service another live agent has declared, directly or inside the stop command's scope. Idle is judged from declarations only: before stopping, check the bus and active `.triad/<slug>/` notes for running work that uses it without having declared, and leave such a service running.
- Product has no Bash: it asks the orchestrator to declare, stop or start for it.

## 4. Sub-Agent Rules

- Principals never decide their own sub-agent count. The Governor allows or denies each spawn.
- Principals spawn only their own worker type: `product-worker`, `dev-worker`, `qa-worker`.
- If a spawn is denied, do that task yourself sequentially or wait. Never retry the same spawn immediately.
- Each sub-agent gets one task, isolated context, and returns one result string.
- Every sub-agent must be stoppable at any time: hold no locks, write results atomically (write temp file, then rename), and make tasks safe to retry.
- If any tool call returns `GOVERNOR STOP`, the sub-agent releases any heavy lease it holds, stops at once and returns `PARTIAL:` plus what it has.
- Sub-agents take a heavy lease before every heavy step and always release it, also on failure (section 3, Heavy lease).
- Sub-agents never spawn sub-agents.
- Sub-agents never post to the shared bus. Only their parent does.
- Model by need: the least costly model that is capable of the task. Defaults: the session and principals run Sonnet; `product-worker` runs Haiku; `dev-worker`, `qa-worker` and the Delivery Lead run Sonnet. The spawner overrides per task with the Agent tool's `model`: Haiku for mechanical work (collect files, grep, check links, tally a log, move notes), Sonnet for routine specs, code, tests and UI passes, Opus for the diff reviews, security-sensitive code, migrations, cross-repo design and any task a cheaper model already failed. A task returned unfinished or wrong by a cheaper model is re-run one step up, never retried on the same model.

## 5. Shared Bus Protocol

The bus is `.triad/bus.jsonl` in the project root. One JSON object per line:
```json
{"ts": "YYYY-MM-DD HH:MM:SS +HHMM", "sender": "Product|Dev|QA|Integrator", "type": "INFO|HANDOFF|REJECT|RELEASE", "target": "Dev|QA|Product|Integrator|null", "feature": "<slug>", "content": "...", "eta": {"start": "HH:MM <TZ>", "range": "HH:MM to HH:MM <TZ>", "if": "<condition>", "done": "HH:MM <TZ>"}}
```

- The team agrees on one time zone (`<TZ>`, for example `UTC`) and every ETA and relayed clock time uses it. The clock command is `date '+%Y-%m-%d %H:%M %Z'` (set the `TZ` environment variable to the agreed zone when the machine uses another).
- Every principal posts its own estimate: an INFO line at start with `eta` (`start`, `range`, `if`), and its final line (HANDOFF, REJECT or RELEASE) carries the same `eta` plus `done`. The Delivery Lead compares these with the actual times.
- `ts` is written by the bus-stamp hook (section 8) on every line that lacks it; agents do not type it.
- Route on `type` and `target`, never on free-text matching.
- Every principal also ends its final message with its marker line (e.g. `HANDOFF:QA`, `RELEASE:PUSHED`).
- On `RELEASE:READY` the orchestrator hands the win to the Integrator; it stops on the Integrator's `RELEASE:PUSHED` (or does the pushes it lists with `RELEASE:FOLDED`). After 3 rejection loops on the same feature it escalates to the owner only when the fix needs the owner's decision (scope, behaviour users see, data, cost, shared or production environments); a technical or wording fix the QA already spelled out is applied and re-checked without asking.

## 6. Guardrails

- Admission follows live capacity only; nothing is capped by count, runtime or turns.
- No agent can override, delay, or ignore a Governor denial or stop.
- Governor logs every decision to `~/.claude/governor/governor.log`.
- No secrets, credentials, or production data in bus messages or logs.

## 7. Definition of Done

- Specs, code, and test results are present under `.triad/<feature>/` and are linked in the bus.
- QA posted `RELEASE:READY` and the Integrator pushed it (`RELEASE:PUSHED`), or its `RELEASE:FOLDED` pushes were done by the orchestrator or logged for the owner.
- The retro for the feature is written (section 11.19).
- No sub-agent still running.

## 8. Claude Code Implementation

- Orchestrator: the main session, started with `/triad <feature request>`.
- Principals: `~/.claude/agents/{product,dev,qa,integrator}.md`. Workers: `~/.claude/agents/*-worker.md`. Delivery Lead: `~/.claude/agents/delivery-lead.md`. The kit's `setup.sh` installs them, the Governor and the hooks under `~/.claude/`.
- Delivery check hook: `~/.claude/hooks/delivery-check.py` on `SubagentStart`, `SubagentStop`, `Stop` and `UserPromptSubmit` (self-check `~/.claude/hooks/delivery-check-test.py`). When the bus has a new HANDOFF, REJECT or RELEASE since its last look, or 15 minutes passed while triad work runs, the main session gets `DELIVERY CHECK: run the delivery-lead agent now and act on its one change before continuing` (Stop blocks once with it; UserPromptSubmit adds it as context). The check is scoped to the session's project bus (`.triad/bus.jsonl` in the cwd or a parent; no bus, no check) and to the sessions that run triad agents on it (a session that has started a product, dev, qa, integrator or delivery-lead agent on that bus; other sessions in the same project are left alone), with state kept per bus in `~/.claude/governor/delivery-check.json` (written under a lock); a delivery-lead run covers only what it could read: its SubagentStart records the bus line count, and its stop marks lines up to that count as seen and clears a check raised before its start; anything posted or raised during its run is still raised (a stop without a recorded start covers nothing).
- Bus-stamp hook: `~/.claude/hooks/bus-stamp.py` on `PostToolUse` (Edit, Write, Bash) adds `ts` to every new bus line that lacks it (self-check `~/.claude/hooks/bus-stamp-test.py`).
- Governor: `~/.claude/governor/governor.py`, run by hooks (`PreToolUse`, `SubagentStart`, `SubagentStop`); limits in `~/.claude/governor/config.json`; local services in `~/.claude/governor/services.json` (format: `services.example.json`); full reference `~/.claude/governor/README.md`. Agents need only these commands (`python3 ~/.claude/governor/governor.py ...`):
  - `heavy acquire <kind>:<name>`: exit 0 granted, 1 denied (wait 30 s, 60 s, 120 s and retry, about 10 min cap, or do the step later), 2 usage error. Name it by repo or worktree, e.g. `typecheck:my-app`.
  - `heavy release <kind>:<name>`: exit 0 always; allowed even under GOVERNOR STOP (one line, nothing chained).
  - One-call pattern: `python3 ~/.claude/governor/governor.py heavy acquire test:my-app && { pnpm test; rc=$?; python3 ~/.claude/governor/governor.py heavy release test:my-app; exit $rc; }`. Steps longer than the Bash timeout use separate acquire, run and release calls; release is still mandatory on failure.
  - `service need|release <service> <agent-label>` (section 3, Local services); `status` and `heavy status` for live state; `team` for who works on what (agents, their declarations and leases, every running local resource); `priority set|clear` (Delivery Lead only).

## 9. Fresh-Stack Loop

Every agent and sub-agent follows this. Work that touches a running stack is not done until it has passed on a stack started afresh:

1. Start the stack afresh with the repos' own documented commands (fresh restore where the repo has one).
2. Develop the change.
3. Test it the way a user or caller would.
4. Fix what fails.
5. Validate on a fresh start again.
6. Loop steps 2-5 until a full pass is clean; report only then, with the evidence.

## 10. Pause Before Destroying

Every agent and sub-agent follows this. Before any action that deletes, overwrites, drops, purges, prunes, force-pushes or removes cloud resources:

1. Stop and look: name exactly what will be affected in a separate step, and read that output before acting. Never chain the listing and the destructive command in one call.
2. Think through the implications: who or what uses it, whether it holds anything you did not create this session, whether it can be recovered, and what breaks if it goes.
3. Act only on what you created yourself or what the owner named; anything else is left alone or raised with the owner first.
4. Prefer the reversible option (move, archive, rename, soft delete) when it does the job.
5. Report exactly what was deleted afterwards.

## 11. Delivery Strategy (max output, same quality)

Every orchestrator and principal follows this.

**Plan**
1. Settle the branches and open questions first (latest branch per repo, scope), then survey or build. Never start dependent work on an assumption.
2. Cut each deliverable into small wins that can be verified on their own. A change that spans several repos is one win per repo (shared files reviewed once, first): each repo gets its own QA verdict and is committed and pushed the moment it passes, never held for the slowest repo. Write each win's request to `.triad/<slug>/request.md` the moment it is agreed, so it can start the moment a slot frees.
3. Owner decisions are binding: quote them in the spec. Anything the owner did not decide, decide from code and context, log it in a "Decisions made while you were away" section, and check it with the owner on return.

**Run in parallel**
4. Keep every lane full. All agents work in the primary checkout of each repo; worktrees only when two writers truly collide on the same files. A round is: parallel light edits, one QA pass on the batch, push, next round. Specs, reviews, the release page and .env preparation run while heavy steps run.
5. Only heavy steps are serial (Governor lease). When the Governor refuses a spawn, do the light work yourself (review, spec, docs, prep) instead of queueing it; in the next phase the owning Dev or QA agent verifies what you did and you record their feedback.
6. One QA agent may cover several small wins in one pass, with a separate verdict and independent review for each.
7. Free memory that is not needed (e.g. stop a local search service or a local clone of another system with the stop commands in `services.json`) and start it again before the check that needs it.

**Quality gates (never skipped)**
8. Per win: Product spec (with UI acceptance flows when users see the change), Dev, QA with an independent diff review by an agent that did not write the code and a UI end-to-end pass of the win's flows as a user. Any review finding is a reject. The review runs twice and early: Dev's self-review before HANDOFF:QA, then QA's independent review first, before any heavy or UI step on that diff. Every new test must be shown to fail with its fix reverted (in a scratch copy).
9. Intermediate QA rounds run tsc, the targeted tests and the review. The full unit suite runs once per round of parallel work, on all passed wins folded together, compared with the known baseline; a new failure goes back to the win that caused it.
10. Tests must pass every time: a test that fails only under load or in parallel is fixed (timeout, isolation, state reset), not ignored. A pre-existing failure is traced to the commit that broke it and classified as broken test (fix it) or broken feature (evidence to the owner, code untouched).
11. Live checks run as a real user through the UI on a fresh stack (headless browser, local test session, never the owner's login), per win as it passes and again for the whole release at the end; the release run repeats every win's UI flows together. Never write to a shared demo or production environment; local services that point at one are never triggered to write.

**Fold, push, clean (after every phase; the Integrator's job)**
12. When a round's wins pass QA: fold them onto the agreed release branches (cherry-pick, resolve conflicts keeping both sides' intent), run the combined full suite, and only then push, and only to the agreed branches, never to the default branch, and only when the owner says so. Agents never open pull requests; the owner opens them.
13. Then clean up at once: remove each folded worktree and its local scratch branch (`git worktree remove`, `git branch -D`), after confirming with `git cherry` that its content is on the release branch. Leave worktrees you did not create alone.

**Report**
14. One living release page holds status, branches, PR links, architecture, settings by name, migrations as complete copy-paste commands with inline arguments and real rehearsed numbers, the deploy sequence, rollback, risks and the decisions log. Update it after every phase.
15. Estimates are ranges with their condition (e.g. "12:15 to 12:45 if QA passes, else +1 h"), never bare times. Check the clock (`date '+%Y-%m-%d %H:%M %Z'`) before stating a time.

**Re-plan every round**
16. After every round (each QA verdict, each full run, each Governor stop), pause and re-plan: what passed, what is the critical path, what can move off it. Before a round ends, have both next moves ready: the plan if it passes and the plan if it fails (including a fallback that keeps users unaffected, such as shipping without the failing piece), and take whichever applies at once instead of waiting to think it through.
17. The Delivery Lead runs after every loop (each principal finishing, each QA verdict) and whenever an ETA slips; the orchestrator acts on its one change and relays its ways forward the same turn (section 3, Delivery Lead).

18. Before any step that a permission prompt or the safety classifier could refuse (pushes, deletes, SSH, cloud writes, browser logins, anything outside the repo), check the feature's owner-authorization file (`.triad/owner-authorizations.md`) and quote the matching grant in the step. If no grant covers it, do not attempt it: hand it to the orchestrator, who either has the grant or logs it for the owner. Pushes to shared branches are done by the Integrator (or the orchestrator when no Integrator runs). This keeps unattended runs from stalling on a refusal.

**Learn and budget**
19. Retro after every RELEASE: the orchestrator writes `.triad/<slug>/retro.md` in five minutes: rounds to release, each REJECT with its cause class, the time each round cost (bus `ts`), and the one rule that would have caught the most of it earlier. When a cause class repeats across features (`.triad/*/retro.md`), the orchestrator adds that rule to the agent definition that owns the step (Dev self-review checklist, Product spec checklist, QA order) or a lever to the Delivery Lead's list, and names the change in the retro.
20. Tokens are a resource like RAM: a usage-limit stop costs the whole team. At the start of every round the orchestrator checks session usage (`get_usage` where available, else the session's length and limit warnings) and sizes the round to what is left: near the limit, one principal at a time, light work on workers, nothing re-read that a note already holds. Agents read `.triad` notes and the bus tail, not whole histories, and report in short blocks. Tool output stays small: test and build output is piped through `tail`/`grep` (full logs to a file under `.triad/<slug>/`), browser snapshots and screenshots are saved to files and only the needed part is read.
21. Housekeeping is the orchestrator's job, because it sees every lane: after every third round and at every release it (a) runs one Domino sweep over every change since the last sweep (section 14), (b) consolidates memory: merges duplicates, deletes facts that no longer hold or that the repos already record, and keeps `MEMORY.md` to one short line per entry, (c) checks session context (`get_usage`): above about half the window it compacts with a focus line (`/compact keep: branches, open wins, grants, next moves`) or hands the work to a fresh session with `.triad/HANDOVER.md`, and it starts unrelated work in a new session. It names what it did in one bus INFO line.

## 12. Documentation Rule

Every agent and sub-agent follows this. Applies to READMEs, docs, code comments and memory.

1. No dates or times in documents: no "as of" line, no release, sprint or round history. A document reads as true for as long as it is kept current.
2. Document what is: present tense, the system as it runs.
3. Never what was: no change history ("no longer", "previously", "used to", "removed", "we changed", "kept so old X works"). History lives in git, PRs and the release page.
4. Never what would be: no plans or hypotheticals ("will", "would", "TODO later"), except items planned for the next release, kept in their own clearly labelled section. Other open decisions go to the owner, not into the doc.
5. One canonical document per domain; each repo documents its own side of a cross-repo contract, and a contract change updates every side in one pass; docs ship in the same commit or PR as the code.

## 13. One-Time Activation

Every orchestrator, principal and sub-agent follows this.

1. At the start of a piece of work the orchestrator asks the owner once, in one message, for everything the work needs: the branches, the permissions (pushes, SSH, cloud reads, browser logins, local service and data rights) and where test logins come from. It records each answer as the owner's quoted words in `.triad/owner-authorizations.md`. From then on agents take over: they act on a recorded grant without asking again (section 11.18) and batch anything no grant covers into one question with a recommendation.
2. No credential is written into an agent definition, rule, skill, bus line, note, commit or doc. Secrets stay where the owner put them (an untracked local file, private agent memory the owner chose, the password manager, a `.env` the owner fills).
3. Test users on a local stack: sign in once with the local login the owner granted, set a local password for the test user through the app's own user-management screen, sign out and work as that user. This is done on a local stack only, never on a shared demo or production environment, and UI checks never run as the owner's own account.
4. A grant covers what it names and nothing wider. An action outside every grant goes to the owner, never around a refusal.

## 14. Domino Rule

Every agent and sub-agent follows this. A change goes everywhere it appears, in one pass.

1. Scope is the workspace: every git repository under the working directory's root folder, plus any server, config, template, doc, comment or memory location those repositories describe.
2. A repository the workspace references (in docs, compose files, deploy scripts, cross-repo contracts, or the same GitHub organisation) but does not have checked out is cloned beside the others, on the agreed working branch (ask if none is agreed), and the change is applied there too.
3. Before calling anything done: grep every workspace repository, plus memory, for the old value, name or behaviour; list each hit; then update it or state exactly why it does not apply. The sweep is batched: one sweep covers every change since the last one, run after every third turn that changed files and by the orchestrator at each release (section 11.21).
4. Cloning is allowed; pushing and pull requests still follow the owner's grants (section 13).

Sub-agents report the hits they found and what they did with each in their result string; the parent confirms nothing was missed before posting its handoff.

## 15. Migrations Rehearse in Deploy Order

Every orchestrator, principal and sub-agent follows this. A step that broke in a rehearsal is one that was not anticipated.

1. A change that touches a migration, or code a migration calls (cascades, seeders, replays, index definitions), states the full deploy order in its spec, and asks of every earlier step: what does it do with the new code?
2. Its tests include a fixture with the schema and indexes as they are before the release.
3. QA gives a code pass only after rehearsing the whole deploy order on a raw restore of production (each step's dry run, apply and verify), not on a database that already ran part of the release.
