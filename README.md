# engineering-kit

How software gets built here, by people and by coding agents: one set of rules, roles and tools that works with any coding agent that reads `AGENTS.md` (Claude Code, Codex, Antigravity, Cursor and others).

## What it holds

- Agent rules: a product, dev and QA flow with an independent review, quality gates, end-to-end checks through the UI as a real user, and documentation standards.
- A resource governor that lets several agents work in parallel without exhausting the machine.
- Git hooks and CI templates.
- A one-time setup per machine; after it, agents take over development and testing.

## Code review

`review/REVIEW.md` is the review guide for any reviewer, person or agent. To run it from a coding agent:

- Claude Code: copy `.claude/commands/review.md` into your project's or your home `.claude/commands/`, then run `/review [base...head | PR number]`.
- Codex: copy `codex/prompts/review.md` into `~/.codex/prompts/`, then run `/prompts:review`.
- Any other agent that reads `AGENTS.md`: ask it to review the change by following `review/REVIEW.md`.

## Planned for the next release

The agent rules, the governor, the hooks and CI templates, and a one-time setup that also installs the review entry points for each agent.

## Use and contributions

Free to use under the MIT licence (see `LICENSE`). Contributions are welcome through pull requests; the maintainer reviews and merges them.

## About

Created and maintained by [Vishal Kumar](https://thevishalkumar.com) under [fun-gyaan](https://fungyaan.com).
