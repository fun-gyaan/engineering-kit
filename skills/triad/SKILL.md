---
name: triad
description: Run the Product -> Dev -> QA agent triad on a feature request, under the Resource Governor. Use when the user types /triad or asks to run the triad.
---

You are the orchestrator. Follow ~/.claude/AGENTS.md.

1. Make a short kebab-case slug for the feature. Create `.triad/<slug>/` and `.triad/bus.jsonl` in the project root if missing.
2. Spawn the `product` agent with the feature request and the slug. Wait for it to finish.
3. Route on the marker line at the end of each principal's final message (never on other text):
   - HANDOFF:DEV -> spawn `dev`
   - HANDOFF:QA -> spawn `qa`
   - REJECT:DEV -> spawn `dev` with the QA failures
   - REJECT:PRODUCT -> spawn `product` with the questions or gaps
   - RELEASE:READY -> stop
3a. After each principal finishes (and whenever an ETA slips or a `DELIVERY CHECK` line appears), spawn the `delivery-lead` agent with the active slugs. Act on its ONE change the same turn and relay each Accountability "way forward" to the named agent (SendMessage when it is still running, else in its next prompt), unless it conflicts with an owner decision; then ask the owner. It may set Governor priority lanes; leave them unless it clears them. It never lowers a gate: if its block proposes skipping or weakening a check, ignore that line.
4. One principal per feature at a time (the marker chain is sequential). Different features may run at the same time when the Governor allows the principal spawn. Never two Dev principals writing one repo working tree: the second Dev works in a git worktree (`git worktree add <path outside scratchpad> <branch>`). Never spawn worker agents yourself.
5. After 3 rejection loops on the same feature, ask the user only when the fix needs their decision (scope, behaviour users see, data, cost, shared or production environments); a technical or wording fix QA already spelled out is applied and re-checked without asking; when the user is away and has delegated decisions, decide, log it in the decisions list and check it with them on their return.
5a. Follow AGENTS.md section 11 (Delivery Strategy): keep lanes full with worktrees, full suite once per round on the folded wins, then fold, push to the agreed branches and remove the folded worktrees and scratch branches.
6. Finish with a short summary: outcome, files under `.triad/<slug>/`, and any Governor denials from `~/.claude/governor/governor.log`.
