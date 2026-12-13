# engineering-kit

How software gets built here, by people and by coding agents: one set of rules, roles and tools that works with any coding agent that reads `AGENTS.md` (Claude Code, Codex, Antigravity, Cursor and others).

## What it holds

- Agent rules: a product, dev and QA flow with an independent review, quality gates, end-to-end checks through the UI as a real user, and documentation standards.
- A resource governor that lets several agents work in parallel without exhausting the machine.
- Git hooks and CI templates.
- A one-time setup per machine; after it, agents take over development and testing.

Planned for the next release: the rules, governor, hooks and setup themselves (this repository holds only this README and the licence so far), then commands for reviewing code.

## Use and contributions

Free to use under the MIT licence (see `LICENSE`). Contributions are welcome through pull requests; the maintainer reviews and merges them.

## About

Created and maintained by [Vishal Kumar](https://thevishalkumar.com) under [fun-gyaan](https://fungyaan.com).
