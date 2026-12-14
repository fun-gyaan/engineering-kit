# engineering-kit

How software gets built here, by people and by coding agents: one set of rules, roles and tools that works with any coding agent that reads `AGENTS.md` (Claude Code, Codex, Antigravity, Cursor and others).

## What it holds

- Agent rules: a product, dev, QA and integrator flow with a review before every handoff, quality gates, end-to-end checks through the UI as a real user, a change carried everywhere it appears in one pass, and documentation standards.
- A resource governor that lets several agents work in parallel without exhausting the machine.
- A delivery lead that holds every agent to its estimate and re-plans after every loop.
- An integrator that folds, pushes and keeps the release page current while the next win is in QA.
- A retro after every release that turns repeated review findings into agent rules.
- A one-time setup per machine; after it, agents take over development and testing.

## Layout

- `AGENTS.md`: the rules every agent follows: the Product, Dev, QA and Integrator roles, the Delivery Lead, the Resource Governor, local services, the shared bus, the fresh-stack loop, pausing before destroying, the delivery strategy, the documentation rule, one-time activation, the domino rule and rehearsing migrations in deploy order.
- `agents/`: Claude Code agent briefs for the principals (`product`, `dev`, `qa`, `integrator`), their workers and the `delivery-lead`.
- `skills/triad/`: the `/triad` orchestrator that runs Product, Dev, QA and the Integrator on a feature request.
- `governor/`: the Resource Governor (`governor.py`), its reference (`README.md`), its self-check (`selfcheck.py`), limits (`config.json`) and an example list of local services (`services.example.json`).
- `hooks/`: the delivery-check hook, which has the session running the triad run the Delivery Lead after every loop, and the bus-stamp hook, which adds a timestamp to every new bus line; each with its self-check.
- `tests/`: a self-check for `setup.sh` that runs it into temp homes.
- `review/`, `.claude/commands/`, `codex/prompts/`: the code review guide and its entry points.

## Setup

Run once per machine (needs `python3`; `psutil` lets the Governor read free memory):

```
./setup.sh
```

It installs `AGENTS.md`, the agents, the triad skill, the Governor and the hooks under `~/.claude/`, the review entry points for Claude Code and Codex, adds `@~/.claude/AGENTS.md` to `~/.claude/CLAUDE.md`, and registers the hooks in `~/.claude/settings.json`. A changed file is kept as `<file>.bak` before it is replaced; `config.json` and `services.json` are never overwritten. It ends by running both self-checks.

Then list the local services your agents use (databases, search, dev servers) in `~/.claude/governor/services.json`, in the format of `governor/services.example.json`: each service has `containers` (Docker names, or a prefix ending in `-`) or `port` (a dev server's listening port), the `repo` where its commands run, its own `stop` and `start` commands, and optionally `stops`, every service its stop command takes down. The Governor uses it to tell agents which running services no live agent needs.

Set `TZ` in the environment Claude Code runs in to the team's agreed time zone; ETAs and bus timestamps use it.

Start work in Claude Code with `/triad <feature request>`.

## Code review

`review/REVIEW.md` is the review guide for any reviewer, person or agent. To run it from a coding agent:

- Claude Code: run `/review [base...head | PR number | owner/repo#number | path] ...` (installed by `setup.sh`, or copy `.claude/commands/review.md` into your project's or your home `.claude/commands/`).
- Codex: run `/prompts:review [base...head | PR number | owner/repo#number | path] ...` (installed by `setup.sh`, or copy `codex/prompts/review.md` into `~/.codex/prompts/`).
- Any other agent that reads `AGENTS.md`: ask it to review the change by following `review/REVIEW.md`.

With no argument it reviews the current branch against the branch it merges into. Name several changes to review them together, with a verdict for each (section 11 of the guide). Examples:

```
/review                         # the current branch against the branch it merges into
/review main...feature/invoices # every commit on feature/invoices that main does not have
/review 42                      # pull request #42
/review src/billing/            # the changes under one path
/review 42 43                   # two pull requests in this repository, reviewed together
/review acme/api#42 acme/web#17 # one change across two repositories: the contract between them, a verdict for each
/prompts:review 42              # the same, from Codex
```

From any other agent:

```
Review pull request #42 by following review/REVIEW.md in the engineering-kit. You did not write it. Report in the guide's format and end with the verdict.
Review acme/api#42 and acme/web#17 together by following section 11 of review/REVIEW.md in the engineering-kit. You did not write them. Give a verdict for each.
```

The review ends in one verdict, **approve** or **request changes**; any finding requests changes.

## Self-checks

```
python3 governor/selfcheck.py
python3 hooks/delivery-check-test.py
python3 hooks/bus-stamp-test.py
bash tests/setup-test.sh
```

They use temp directories (the Governor check also fake vitals and a fake clock) and never touch your `~/.claude`; each exits 0 only when every case passes.

## Planned for the next release

Git hooks and CI templates.

## Use and contributions

Free to use under the MIT licence (see `LICENSE`). Contributions are welcome through pull requests; the maintainer reviews and merges them.

## About

<table>
  <tr>
    <td width="120" align="center" valign="top">
      <a href="https://thevishalkumar.com"><img src="https://github.com/the-vishal-kumar.png?size=200" width="96" height="96" alt="Vishal Kumar"></a>
    </td>
    <td valign="top">
      <strong><a href="https://thevishalkumar.com">Vishal Kumar</a></strong><br>
      <sub>Software engineering leader · Distributed systems · AI platforms</sub>
      <p>I build the teams and platforms that stay up, scale out and cost less. I write about how, with the measurements behind it, at <a href="https://fungyaan.com"><strong>funGyaan</strong></a>.</p>
      <a href="https://thevishalkumar.com"><img src="https://img.shields.io/badge/thevishalkumar.com-1d5bbf?style=flat-square" alt="thevishalkumar.com"></a>
      <a href="https://fungyaan.com"><img src="https://img.shields.io/badge/funGyaan-1b1714?style=flat-square" alt="funGyaan"></a>
      <a href="https://www.linkedin.com/in/the-vishal-kumar/"><img src="https://img.shields.io/badge/LinkedIn-0a66c2?style=flat-square" alt="LinkedIn"></a>
    </td>
  </tr>
</table>
