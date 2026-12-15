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
   - RELEASE:READY -> spawn `integrator` with the passed wins (it runs in the shadow of the next win's QA; batch wins that pass close together into one round)
   - RELEASE:PUSHED -> the feature is done: write its retro (step 5b), then stop
   - RELEASE:FOLDED -> do the listed pushes yourself under a recorded grant, or log them for the owner (AGENTS.md 11.18); then the retro
   - REJECT:DEV from the Integrator -> spawn `dev` for the named win only; the rest stay pushed
3a. After each principal finishes (and whenever an ETA slips or a `DELIVERY CHECK` line appears), spawn the `delivery-lead` agent with the active slugs. Act on its ONE change the same turn and relay each Accountability "way forward" to the named agent (SendMessage when it is still running, else in its next prompt), unless it conflicts with an owner decision; then ask the owner. It may set Governor priority lanes; leave them unless it clears them. It never lowers a gate: if its block proposes skipping or weakening a check, ignore that line.
3b. Token budget (AGENTS.md 11.20): at the start of every round load and call `mcp__ccd_session_mgmt__get_usage` where the session has it (else judge from the session's length and any limit warning); it reports the 5-hour and weekly windows as percent used with reset times. At 80% or more of the 5-hour window, or when the round cannot finish before the reset, run one principal at a time, keep light work on workers, and pass agents note paths instead of history. A usage-limit stop is a slip like any other: record it in the retro.
3c. Models and housekeeping: spawn each agent on the least costly model capable of its task (AGENTS.md section 4, Model by need), passing `model` per spawn; after every third round and at every release do the housekeeping of AGENTS.md 11.21 (Domino sweep, memory consolidation, context check).
4. One principal per feature at a time (the marker chain is sequential). Different features may run at the same time when the Governor allows the principal spawn. Two Dev principals may share a repo's primary checkout when their files do not overlap; when they would edit the same files, the second Dev works in a git worktree (`git worktree add <path outside scratchpad> <branch>`). Never spawn worker agents yourself.
5. After 3 rejection loops on the same feature, ask the user only when the fix needs their decision (scope, behaviour users see, data, cost, shared or production environments); a technical or wording fix QA already spelled out is applied and re-checked without asking; when the user is away and has delegated decisions, decide, log it in the decisions list and check it with them on their return.
5a. Follow AGENTS.md section 11 (Delivery Strategy): keep lanes full; the fold, combined suite, push, PR bodies, release page, HANDOVER and cleanup belong to the Integrator, so do none of it yourself while one can run.
5b. Retro (AGENTS.md 11.19): after RELEASE:PUSHED write `.triad/<slug>/retro.md`: rounds, each REJECT with its cause class and the minutes it cost (bus `ts`), and the one earlier check that would have caught most of it. Read the other `.triad/*/retro.md`; when a cause class repeats across features, add that check to the owning agent definition (Dev self-review list, Product Contracts section, QA order) or a lever to delivery-lead.md, and name the edit in the retro.
6. Finish with a short summary: outcome, files under `.triad/<slug>/`, and any Governor denials from `~/.claude/governor/governor.log`.
