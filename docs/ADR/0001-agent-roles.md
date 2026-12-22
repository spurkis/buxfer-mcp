# 0001: Short role briefs of our own, not a skill pack

Status: Accepted, 2026-12-22

## Context

Agents write most of this server, and a thread that reviews its own work misses its own mistakes. We want separate design, dev, review and QA threads that start the same way each time. Every thread pays to load its instructions, and this project has rules no general guide knows: test accounts only, a public repo, two maintainer gates.

## Decision

Four short briefs in `.claude/skills/role-*`, with the shared rules in [workflow.md](../workflow.md). They say who does what, what gets handed over, and this project's limits. General technique can come from a skill pack, one skill at a time, where it proves useful.

## Rejected

- **[Superpowers](https://github.com/obra/superpowers) as the workflow.** Its hook loads its rules at every session start and tells the agent to use any skill that might apply. It runs dev and review as subagents in one session, with its own plan and design files, which would compete with separate threads and handovers through PRs.
- **[agent-skills](https://github.com/addyosmani/agent-skills) as the workflow.** Its skills can be picked singly, and several fit here (`security-and-hardening`, `code-review-and-quality`). But they are general, mostly 1,500 to 3,500 words each, with parts for web apps that don't apply. They'd add to the briefs rather than replace them.

## Consequences

- Threads start cheaply, and the project's rules are in one place.
- We maintain the briefs ourselves. If one starts to grow general advice, use a pack's skill for that part instead.
- Review after the first change that goes through all four roles, and drop any role that didn't earn its cost.
