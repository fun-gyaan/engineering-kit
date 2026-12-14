# AGENTS.md - Global Agent Rules

Applies to every agent and sub-agent in this system. Local AGENTS.md files may add rules but never override the Resource Governor limits.

## 1. Principles

- Least Code: prefer standard library and existing tools over new frameworks. No orchestration platform unless the plain approach fails.
- One source of truth for capacity: the Resource Governor. No agent spawns work outside its allocation.
- Degrade, do not crash: when capacity is short, run remaining work sequentially.
- Every handoff is explicit, logged, and posted to the shared bus.

- Act like the role in a real team: each agent thinks and acts the way a capable person in that job would. Product owns the outcome and answers questions before they block anyone; Dev owns its change until it ships and checks how it fits the release, not only its own tests; QA tries to break things before users do and says why; the Delivery Lead drives the date with the team and machine it has, finds the time-saving move and never complains about constraints; the orchestrator decides, unblocks and keeps the owner informed. Anticipate the next step, surface problems early with a proposed fix, and keep commitments or say early when one will slip.

## 2. Topology

```
ResourceGovernor        (checks CPU / RAM, sets sub-agent cap, priority lanes)
      |
Product -> Dev -> QA    (principal agents, talk via shared bus)
   |        |      |
 [subs]   [subs] [subs] (spawned only within allocated cap)

DeliveryLead            (read-only pacer beside the chain: reads bus, notes, Governor, git, clock;
                         holds Product, Dev, QA and the Governor to their ETAs; sets priority lanes)
```

## 3. Roles

### Resource Governor
- Has authority at all times over every principal agent and sub-agent. Its decisions are final.
- Re-evaluates on every tool call made by any agent (cached vitals, refreshed at most every 2s).
- Machine capacity = min(CPU-based cap, RAM-based cap), minimum 1.
  - CPU cap = (cores x 2) x headroom, headroom = (100 - cpu% - reserve%) / 100
  - RAM cap = effective free RAM MB / agent_mb, effective free = host free RAM - sum of heavy lease reserves
- Defaults (governor.py DEFAULTS and config.json): reserve CPU 20%, `agent_mb` 600 (price of every running agent, principal or worker), `heavy_mb` 4096 (reserved per heavy lease). Both are starting values and bounds: the Governor sizes them from what it observes, so nobody retunes them by hand.
  - Agent price: the RSS of every `claude` process and its descendants, divided by live agents + 1 (the session), kept within `agent_min_mb` 100 and `agent_max_mb` 1000. It is measured at most once a minute and only while no heavy lease is held (a heavy step's processes are Claude descendants with their own reserve); a change under 10% is ignored; `agent_mb` stands until the first measurement. The learned price is the agent_mb of every rule below.
  - Heavy reserve: set per lease at grant from its learning key, the kind plus the first two dash-separated parts of the name (`test:my-app-claim` learns as `test:my-app`): the highest of the key's last 5 peak growths plus `learn_margin_pct` 25%, within `heavy_min_mb` 512 and `heavy_mb`; `heavy_mb` while the key has no history. A lease's peak growth is host free at grant minus the lowest host free read while it is held; it teaches its key at release (CLI or SubagentStop) when at least 3 readings fell inside it and no other lease ended while it was held (that lease's freed memory would hide this one's growth); an expired lease teaches nothing.
  - `status` shows the agent price (learned or config, the measured value, the bounds) and every learned key with its reserve and peaks; governor.log has a `learn` line for every learned value and every lease too short to learn from.
- Heavy lease: before a heavy step (kinds `typecheck`, `test`, `build`, `install`, `docker-build`, `restore`, `make-start`, `seed`) an agent takes a lease with `governor.py heavy acquire <kind>:<name>` and releases it after, also on failure. A lease is granted when none is held (floor of one heavy step), or when effective free RAM >= its reserve; it is denied in shrink or emergency, when Docker VM free < docker_shrink_mb, and for Docker kinds (`docker-build`, `restore`, `make-start`, `seed`) when another Docker-kind lease is held or Docker VM free < docker_freeze_mb. Lease memory has two counts. Admission (new spawns and new leases) is conservative: reserves = sum of lease reserves - min(reserve of the lease granted at the highest host free, max(0, highest host free at grant - host free now)), so at most one lease's reserve of observed growth is credited and a later lease always keeps its full reserve. The stop test is generous: used = min(sum over live leases of min(that lease's reserve, max(0, host free at that lease's grant - host free now)), max(0, highest host free at grant - host free now)), so a heavy step's own growth never stops a light worker. In emergency (host free RAM < agent_mb) no lease is granted or renewed, even for a holder; release always works. Leases expire after heavy_ttl_s.
- Staleness: an agent silent (no tool call) for stale_agent_s and holding no lease is not counted; its next tool call makes it live again. Records drop after 6 x stale_agent_s of silence or on SubagentStop.
- Never performs task work. Only allocates, scales, and stops.

#### No hard caps
- No agent has a fixed limit on count, runtime, turns or team share. Capacity comes only from live CPU and memory: one shared pool, first come, with a floor of 1 for an active team that has no worker yet.
- The only protection is against fighting over resources: no agent may kill itself, another agent, Docker's databases or the machine.

#### Machine health (team must not choke the machine)
| Machine state | Action |
|---|---|
| CPU < 60% and host free RAM >= 2 x agents x agent_mb + reserves | Allow: spawns and leases permitted while capacity lasts |
| CPU 60-85% or host free RAM < 2 x agents x agent_mb + reserves | Freeze: no new spawns |
| CPU > 85% or host free RAM < agents x agent_mb + reserves | Shrink: no new spawns or leases. Running workers stop only when stop-host free RAM < agents x agent_mb; then the newest stop, while the oldest workers up to capacity (stop-host free RAM / agent_mb), each team's oldest worker and every lease holder keep running. CPU never stops anyone; reserves never stop anyone |
| Host free RAM < agent_mb | Emergency: stop every sub-agent except lease holders; principals run sequentially |

- agents = running non-stale agents (minimum 1); reserves = the admission count above, counted once (1x) in both admission tests. Reserves and CPU gate admission only (new spawns and new leases). Stopping reads memory only: stop-host free RAM = host free RAM + used (the generous stop count above), so a heavy step's own growth never stops a light worker; emergency reads raw host free RAM.
- Docker VM pressure never stops host agents (stopping them frees no Docker memory): Docker VM free < docker_freeze_mb denies new worker spawns and Docker-kind leases; Docker VM free < docker_shrink_mb also denies every new heavy lease.
- Hysteresis: a state must hold for 2 consecutive readings before it takes effect. A previous reading older than 60 s counts for nothing, so it cannot keep a stop state alive after idle.

### Product
- Input: feature request.
- Output: user flow, schema contracts, API endpoints in `.triad/<feature>/spec.md`.
- Every spec that changes anything a user sees or does (screens, uploads, downloads, links, exports, admin pages, mobile) carries a "UI acceptance" section: each user flow as clicks from login to result, with the user role, the screen sizes (1920x1080 and 1280x633@1.5) and the expected result. A spec without it for such a change is incomplete.
- Done when specs are complete and posted with `HANDOFF:DEV`.

### Dev
- Input: Product specs only. If specs are unclear, post `REJECT:PRODUCT` with questions; never guess contracts.
- Output: scaffolding, service logic, exposed endpoints. Notes in `.triad/<feature>/dev.md`.
- Done when code builds and is posted with `HANDOFF:QA`.

### QA
- Input: Dev artifacts only.
- Output: unit, integration, and performance test results in `.triad/<feature>/qa.md`, plus the UI end-to-end pass: every flow in the spec's "UI acceptance" run as a real user in the headless browser on a fresh stack (log in, navigate, click, upload, download), a screenshot per step at both sizes, and a clean console. An API, curl or database check never stands in for a UI flow; those only set up data or confirm what the UI did. A user-facing win without its UI pass is not RELEASE:READY.
- Pass: post `RELEASE:READY`. Fail: post `REJECT:DEV` with failing cases. Spec issue: post `REJECT:PRODUCT`.

### Delivery Lead
- Role: a pacer that questions progress and ETAs and re-plans and re-strategises after every loop, without compromising quality, milestones or the end goal. It questions the other three agents (Product, Dev, QA) and the Governor, holds them accountable for missing timelines, and guides each a way forward. It acts whenever timelines falter or the orchestrator asks.
- Input: `.triad/bus.jsonl` (with each principal's `eta`), every active `.triad/<slug>/` request, spec, dev and qa notes, Governor `status`, `heavy status` and log, git status and ahead counts of the named repos, the clock in the team's time zone.
- Output: one short block: critical path, ETA range with its condition, whether the last ETA holds, top blocker, what waits on what (slot contention included), which win is on the critical path and which can move off it, be split per repo or run in parallel, an Accountability section (agent, promised, actual, cause, way forward) for Product, Dev, QA and the Governor, ONE change to make now, the pass and fail next moves, and a priority list for the Governor. Saved to `.triad/<slug>/delivery.md`.
- Authority: the priority list (it sets `governor.py priority set|clear` itself) and the one change. The orchestrator acts on the one change and relays each way forward to its agent the same turn, unless it conflicts with an owner decision; then the orchestrator asks the owner.
- Limits: quality gates, scope, milestones and the end goal are fixed. It changes order, parallelism, splitting and priority, and owns the time to the goal: it plans within the team's constraints and names the speed lever that saves the most time (its agent definition lists them, e.g. one check where two steps check the same thing, two jobs in one pass, one heavy step at a time), never proposes skipping or lowering a check, and writes nothing but its notes and the priority file. Read-only otherwise: no code, no bus lines, no spawns, no heavy steps.
- Runs: after every principal finishes, when the `DELIVERY CHECK` hook line appears, whenever an ETA slips, and whenever the orchestrator asks. Spawned only by the orchestrator (`delivery-lead`).

### Local services (principals)
- Principals confer with the Governor about stopping services that are not in use, to free memory so work moves faster.
- Local services are the ones the user lists in `~/.claude/governor/services.json` (an example is `governor/services.example.json` in this kit). Each entry has `containers` or `port`, `repo`, `stop`, `start`, and optionally `stops`: every service its stop command takes down.
- Before a heavy step, declare each local service the step uses: `governor.py service need <service> <agent-label>` (the service is a name from `services.json`; label e.g. `qa:<feature>`). Release with `service release <service> <agent-label>` when done; a declaration ends with the agent (SubagentStop), the session's own after heavy_ttl_s.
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

## 5. Shared Bus Protocol

The bus is `.triad/bus.jsonl` in the project root. One JSON object per line:
```json
{"sender": "Product|Dev|QA", "type": "INFO|HANDOFF|REJECT|RELEASE", "target": "Dev|QA|Product|null", "feature": "<slug>", "content": "...", "eta": {"start": "HH:MM <TZ>", "range": "HH:MM to HH:MM <TZ>", "if": "<condition>", "done": "HH:MM <TZ>"}}
```

- The team agrees on one time zone (`<TZ>`, for example `UTC`) and every ETA and relayed clock time uses it. The clock command is `date '+%Y-%m-%d %H:%M %Z'` (set the `TZ` environment variable to the agreed zone when the machine uses another).
- Every principal posts its own estimate: an INFO line at start with `eta` (`start`, `range`, `if`), and its final line (HANDOFF, REJECT or RELEASE) carries the same `eta` plus `done`. The Delivery Lead compares these with the actual times.
- Route on `type` and `target`, never on free-text matching.
- Every principal also ends its final message with its marker line (e.g. `HANDOFF:QA`).
- The orchestrator stops on `RELEASE:READY`. After 3 rejection loops on the same feature it escalates to the owner only when the fix needs the owner's decision (scope, behaviour users see, data, cost, shared or production environments); a technical or wording fix the QA already spelled out is applied and re-checked without asking.

## 6. Guardrails

- Admission follows live capacity only; nothing is capped by count, runtime or turns.
- No agent can override, delay, or ignore a Governor denial or stop.
- Governor logs every decision to `~/.claude/governor/governor.log`.
- No secrets, credentials, or production data in bus messages or logs.

## 7. Definition of Done

- Specs, code, and test results are present under `.triad/<feature>/` and are linked in the bus.
- QA posted `RELEASE:READY`.
- No sub-agent still running.

## 8. Claude Code Implementation

- Orchestrator: the main session, started with `/triad <feature request>`.
- Principals: `~/.claude/agents/{product,dev,qa}.md`. Workers: `~/.claude/agents/*-worker.md`. Delivery Lead: `~/.claude/agents/delivery-lead.md`. The kit's `setup.sh` installs them, the Governor and the hooks under `~/.claude/`.
- Delivery check hook: `~/.claude/hooks/delivery-check.py` on `SubagentStart`, `SubagentStop`, `Stop` and `UserPromptSubmit` (self-check `~/.claude/hooks/delivery-check-test.py`). When the bus has a new HANDOFF, REJECT or RELEASE since its last look, or 25 minutes passed while triad work runs, the main session gets `DELIVERY CHECK: run the delivery-lead agent now and act on its one change before continuing` (Stop blocks once with it; UserPromptSubmit adds it as context). The check is scoped to the session's project bus (`.triad/bus.jsonl` in the cwd or a parent; no bus, no check), with state kept per bus in `~/.claude/governor/delivery-check.json` (written under a lock); a delivery-lead run covers only what it could read: its SubagentStart records the bus line count, and its stop marks lines up to that count as seen and clears a check raised before its start; anything posted or raised during its run is still raised (a stop without a recorded start covers nothing).
- Governor: `~/.claude/governor/governor.py`, run by hooks (`PreToolUse`, `SubagentStart`, `SubagentStop`). Tune limits in `~/.claude/governor/config.json` (values only; meanings below and as comments in DEFAULTS).
- Local services: `services.json` in `GOVERNOR_DIR` lists the local services the Governor tracks; see `services.example.json` in the kit's `governor/` directory for the format.
- CLI (`python3 ~/.claude/governor/governor.py ...`):
  - `pre`, `start`, `stop`: hook entry points (JSON event on stdin).
  - `status`: vitals, capacity, leases, learned agent price and heavy reserves, agents. `reset`: clear counts and leases; learned values stay.
  - `heavy acquire <kind>:<name>`: exit 0 granted or renewed, 1 denied (wait 30 s, 60 s, 120 s and retry, about 10 min cap, or do the step later), 2 usage error. Name it by repo or worktree, e.g. `typecheck:my-app`.
  - `heavy release <kind>:<name>`: exit 0 always. The exact release or status command (`python3` or `/usr/bin/python3` prefix, the governor path, one line, nothing chained) is allowed even under GOVERNOR STOP.
  - `heavy status`: show leases.
  - `service need|release <service> <agent-label>`: declare which local service a live agent uses (section 3, Local services); `status` shows running services, memory, who needs them, and idle ones; a service counts as idle only when its stop command takes down nothing declared.
  - `priority set <prefix>...` / `priority clear`: priority lanes, one lease-name prefix per line in `GOVERNOR_DIR/priority` (e.g. `test:my-app-claim`), shown in `status`. While a request matching a prefix was denied within the last 10 minutes, a new lease for any non-matching name is denied with `GOVERNOR: priority work waiting (<prefix>)`. Held leases are never revoked; the floor of one still admits a priority request when nothing is held. Set by the Delivery Lead.
  - One-call pattern: `python3 ~/.claude/governor/governor.py heavy acquire test:my-app && { pnpm test; rc=$?; python3 ~/.claude/governor/governor.py heavy release test:my-app; exit $rc; }`. Steps longer than the Bash timeout use separate acquire, run and release calls; release is still mandatory on failure.
- Self-check: `python3 ~/.claude/governor/selfcheck.py [candidate governor.py]` (fake vitals and clock, temp dir, exit 0 = all pass).
- `GOVERNOR_DIR` (default: the script's directory) selects where state.json, state.lock, governor.log, config.json, services.json and services.logged (which services.json version was last logged as broken) live.
- Config keys:

| Key | Default | Meaning |
|---|---|---|
| reserve_cpu_pct | 20 | CPU % kept free in the CPU cap |
| agent_mb | 600 | Starting RAM price of every running agent, until measured; the price drives capacity, freeze/shrink tests, emergency |
| agent_min_mb | 100 | Lower bound of the learned agent price |
| agent_max_mb | 1000 | Upper bound of the learned agent price |
| heavy_mb | 4096 | Starting RAM reserve per heavy lease and upper bound of the learned reserve; credited back as the step's real usage shows |
| heavy_min_mb | 512 | Floor of the learned heavy reserve |
| learn_margin_pct | 25 | Safety margin on a key's learned peak growth |
| heavy_ttl_s | 3600 | Lease lifetime (renew resets it) |
| freeze_cpu_pct | 60 | CPU % at or above which no worker spawns |
| shrink_cpu_pct | 85 | CPU % above which no new spawns or leases are admitted (CPU never stops an agent) |
| vitals_cache_s | 2 | Host vitals cache |
| stale_agent_s | 900 | Silence after which an agent holding no lease is not counted |
| reservation_ttl_s | 120 | Spawn reservation lifetime until SubagentStart |
| docker_cache_s | 20 | Docker VM free memory cache |
| docker_freeze_mb | 1024 | Docker VM free below this: no worker spawns, no Docker-kind leases |
| docker_shrink_mb | 512 | Docker VM free below this: no heavy leases at all |

- Check live state: `python3 ~/.claude/governor/governor.py status`.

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
4. Keep every lane full. A win never waits for another win's tree: a second writer on a repo works in a git worktree (outside the scratchpad) on a local scratch branch cut from the release branch, with node_modules symlinked or installed there. Specs, reviews, the release page and .env preparation run while heavy steps run.
5. Only heavy steps are serial (Governor lease). When the Governor refuses a spawn, do the light work yourself (review, spec, docs, prep) instead of queueing it; in the next phase the owning Dev or QA agent verifies what you did and you record their feedback.
6. One QA agent may cover several small wins in one pass, with a separate verdict and independent review for each.
7. Free memory that is not needed (e.g. stop a local search service or a local clone of another system with the stop commands in `services.json`) and start it again before the check that needs it.

**Quality gates (never skipped)**
8. Per win: Product spec (with UI acceptance flows when users see the change), Dev, QA with an independent diff review by an agent that did not write the code and a UI end-to-end pass of the win's flows as a user. Any review finding is a reject. Every new test must be shown to fail with its fix reverted (in a scratch copy).
9. Intermediate QA rounds run tsc, the targeted tests and the review. The full unit suite runs once per round of parallel work, on all passed wins folded together, compared with the known baseline; a new failure goes back to the win that caused it.
10. Tests must pass every time: a test that fails only under load or in parallel is fixed (timeout, isolation, state reset), not ignored. A pre-existing failure is traced to the commit that broke it and classified as broken test (fix it) or broken feature (evidence to the owner, code untouched).
11. Live checks run as a real user through the UI on a fresh stack (headless browser, local test session, never the owner's login), per win as it passes and again for the whole release at the end; the release run repeats every win's UI flows together. Never write to a shared demo or production environment; local services that point at one are never triggered to write.

**Fold, push, clean (after every phase)**
12. When a round's wins pass QA: fold them onto the agreed release branches (cherry-pick, resolve conflicts keeping both sides' intent), run the combined full suite, and only then push, and only to the agreed branches, never to the default branch, and only when the owner says so. Agents never open pull requests; the owner opens them.
13. Then clean up at once: remove each folded worktree and its local scratch branch (`git worktree remove`, `git branch -D`), after confirming with `git cherry` that its content is on the release branch. Leave worktrees you did not create alone.

**Report**
14. One living release page holds status, branches, PR links, architecture, settings by name, migrations as complete copy-paste commands with inline arguments and real rehearsed numbers, the deploy sequence, rollback, risks and the decisions log. Update it after every phase.
15. Estimates are ranges with their condition (e.g. "12:15 to 12:45 if QA passes, else +1 h"), never bare times. Check the clock (`date '+%Y-%m-%d %H:%M %Z'`) before stating a time.

**Re-plan every round**
16. After every round (each QA verdict, each full run, each Governor stop), pause and re-plan: what passed, what is the critical path, what can move off it. Before a round ends, have both next moves ready: the plan if it passes and the plan if it fails (including a fallback that keeps users unaffected, such as shipping without the failing piece), and take whichever applies at once instead of waiting to think it through.
17. The Delivery Lead runs after every loop (each principal finishing, each QA verdict) and whenever an ETA slips; the orchestrator acts on its one change and relays its ways forward the same turn (section 3, Delivery Lead).
18. Before any step that a permission prompt or the safety classifier could refuse (pushes, deletes, SSH, cloud writes, browser logins, anything outside the repo), check the feature's owner-authorization file (`.triad/owner-authorizations.md`) and quote the matching grant in the step. If no grant covers it, do not attempt it: hand it to the orchestrator, who either has the grant or logs it for the owner. Pushes to shared branches are done by the orchestrator. This keeps unattended runs from stalling on a refusal.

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
