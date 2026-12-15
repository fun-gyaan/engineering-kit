# Resource Governor

The reference for how the Governor decides. Agents follow the short contract in `AGENTS.md` (sections 3 and 8); this file holds the accounting behind it.

## Decisions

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

## Implementation

- Governor: `~/.claude/governor/governor.py`, run by hooks (`PreToolUse`, `SubagentStart`, `SubagentStop`). Tune limits in `~/.claude/governor/config.json` (values only; meanings below and as comments in DEFAULTS).
- Local services: `services.json` in `GOVERNOR_DIR` lists the local services the Governor tracks; see `services.example.json` in the kit's `governor/` directory for the format.
- CLI (`python3 ~/.claude/governor/governor.py ...`):
  - `pre`, `start`, `stop`: hook entry points (JSON event on stdin).
  - `status`: vitals, capacity, leases, learned agent price and heavy reserves, agents. `reset`: clear counts and leases; learned values stay.
  - `heavy acquire <kind>:<name>`: exit 0 granted or renewed, 1 denied (wait 30 s, 60 s, 120 s and retry, about 10 min cap, or do the step later), 2 usage error. Name it by repo or worktree, e.g. `typecheck:my-app`.
  - `heavy release <kind>:<name>`: exit 0 always. The exact release or status command (`python3` or `/usr/bin/python3` prefix, the governor path, one line, nothing chained) is allowed even under GOVERNOR STOP.
  - `heavy status`: show leases.
  - `service need|release <service> <agent-label>`: declare which local service a live agent uses (section 3, Local services); `status` shows running services, memory, who needs them, and idle ones; a service counts as idle only when its stop command takes down nothing declared. `<service>` is a services.json name, or `simulator:<udid>` / `simulator:booted` (every booted simulator; any simulator declaration also covers the Simulator app), `port:<n>` (a dev server; for a services.json dev server it counts as declaring that service) or `container:<name>` (a container not in services.json); simulator UDIDs are matched in upper case, as simctl prints them; each declaration ends with its agent (the session's own after heavy_ttl_s).
  - `team` (also the last section of `status`): who works on what, read-only. Each registered agent (type, id, start, last seen) with its declarations and leases, the session's own; every running local resource with memory and age (Docker status for containers), "declared by <label>" or "undeclared": registered services, booted iOS simulators and the Simulator app, TCP listeners of dev processes (node, python, ruby, java, go, bun, deno, php, docker-proxy, uvicorn, gunicorn, esbuild) with command, repo (when under the workspace root, the nearest directory holding `.triad/`) or cwd, RSS and start time, and Docker containers not in services.json; then the nearest `.triad/team-board.md` from the cwd upward as agent, step and ETA. A `team` run saves state like `status` does and never stops or changes a service, simulator, process or container. Its ps, lsof, simctl and docker probes run after state.lock is released and are reused for 10 s (`probes.json`).
  - `priority set <prefix>...` / `priority clear`: priority lanes, one lease-name prefix per line in `GOVERNOR_DIR/priority` (e.g. `test:my-app-claim`), shown in `status`. While a request matching a prefix was denied within the last 10 minutes, a new lease for any non-matching name is denied with `GOVERNOR: priority work waiting (<prefix>)`. Held leases are never revoked; the floor of one still admits a priority request when nothing is held. Set by the Delivery Lead.
  - One-call pattern: `python3 ~/.claude/governor/governor.py heavy acquire test:my-app && { pnpm test; rc=$?; python3 ~/.claude/governor/governor.py heavy release test:my-app; exit $rc; }`. Steps longer than the Bash timeout use separate acquire, run and release calls; release is still mandatory on failure.
- Self-check: `python3 ~/.claude/governor/selfcheck.py [candidate governor.py]` (fake vitals and clock, temp dir, exit 0 = all pass).
- `GOVERNOR_DIR` (default: the script's directory) selects where state.json, state.lock, governor.log, config.json, services.json, services.logged (which services.json version was last logged as broken) and probes.json (the team view's 10 s probe cache) live.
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
