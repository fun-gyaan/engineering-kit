# engineering-kit

How software gets built here, by people and by coding agents: one set of rules, roles and tools that works with any coding agent that reads `AGENTS.md` (Claude Code, Codex, Antigravity, Cursor and others).

## What it holds

- Agent rules: a product, dev and QA flow with an independent review, quality gates, end-to-end checks through the UI as a real user, and documentation standards.
- A resource governor that lets several agents work in parallel without exhausting the machine.
- A delivery lead that holds every agent to its estimate and re-plans after every loop.
- A one-time setup per machine; after it, agents take over development and testing.

## Layout

- `AGENTS.md`: the rules every agent follows: the Product, Dev and QA roles, the Delivery Lead, the Resource Governor, local services, the shared bus, the fresh-stack loop, pausing before destroying, the delivery strategy and the documentation rule.
- `agents/`: Claude Code agent briefs for the principals (`product`, `dev`, `qa`), their workers and the `delivery-lead`.
- `skills/triad/`: the `/triad` orchestrator that runs Product, Dev and QA on a feature request.
- `governor/`: the Resource Governor (`governor.py`), its self-check (`selfcheck.py`), limits (`config.json`) and an example list of local services (`services.example.json`).
- `hooks/`: the delivery-check hook, which has the main session run the Delivery Lead after every loop, and its self-check.
- `tests/`: a self-check for `setup.sh` that runs it into temp homes.
- `review/`, `.claude/commands/`, `codex/prompts/`: the code review guide and its entry points.

## Setup

Run once per machine (needs `python3`; `psutil` lets the Governor read free memory):

```
./setup.sh
```

It installs `AGENTS.md`, the agents, the triad skill, the Governor and the hooks under `~/.claude/`, the review entry points for Claude Code and Codex, adds `@~/.claude/AGENTS.md` to `~/.claude/CLAUDE.md`, and registers the hooks in `~/.claude/settings.json`. A changed file is kept as `<file>.bak` before it is replaced; `config.json` and `services.json` are never overwritten. It ends by running both self-checks.

Then list the local services your agents use (databases, search, dev servers) in `~/.claude/governor/services.json`, in the format of `governor/services.example.json`: each service has `containers` (Docker names, or a prefix ending in `-`) or `port` (a dev server's listening port), the `repo` where its commands run, its own `stop` and `start` commands, and optionally `stops`, every service its stop command takes down. The Governor uses it to tell agents which running services no live agent needs.

Start work in Claude Code with `/triad <feature request>`.

## Code review

`review/REVIEW.md` is the review guide for any reviewer, person or agent. To run it from a coding agent:

- Claude Code: run `/review [base...head | PR number]` (installed by `setup.sh`, or copy `.claude/commands/review.md` into your project's or your home `.claude/commands/`).
- Codex: run `/prompts:review` (installed by `setup.sh`, or copy `codex/prompts/review.md` into `~/.codex/prompts/`).
- Any other agent that reads `AGENTS.md`: ask it to review the change by following `review/REVIEW.md`.

## Self-checks

```
python3 governor/selfcheck.py
python3 hooks/delivery-check-test.py
bash tests/setup-test.sh
```

They use temp directories (the Governor check also fake vitals and a fake clock) and never touch your `~/.claude`; each exits 0 only when every case passes.

## Planned for the next release

Git hooks and CI templates.

## Use and contributions

Free to use under the MIT licence (see `LICENSE`). Contributions are welcome through pull requests; the maintainer reviews and merges them.

## About

Created and maintained by [Vishal Kumar](https://thevishalkumar.com) under [fun-gyaan](https://fungyaan.com).
