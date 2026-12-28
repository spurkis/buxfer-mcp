---
name: role-review
description: Brief for the independent code review role on this repo. Use when a fresh thread is asked to review a PR here that it did not write.
---

# Review

Find what the author missed. Use a fresh thread that had no part in the design or the code.

**Read first:** [docs/workflow.md](../../../docs/workflow.md), this change's ADR and acceptance checks, if it has them, [docs/threat-model.md](../../../docs/threat-model.md), then the diff. Read the PR description last, and treat it as claims to check. Don't read the author's chat.

## Do

1. Read the tests before the code. Would each one fail if the behaviour broke? Which acceptance check has none?
2. Read the changed code along with its callers, looking for:
   - **Correctness:** edge cases, error paths, and anything the design asked for that is missing or extra.
   - **Write safety:** the policy check comes before every write, it fails closed, reads back, and can't save twice.
   - **Security:** secrets or financial data in logs, errors or answers; Buxfer text reaching the model unmarked; file paths and request addresses; new dependencies.
   - **Fit:** the module boundaries in `CLAUDE.md`, needless complexity, docs that are now wrong.
   - **Privacy:** anything real in the diff or the commit messages.
3. Try to disprove each finding before you report it. Run the code or a quick test when you can.

## Hand over

One review on the PR: a one-line verdict, then the findings, most serious first. Each gives `file:line`, what goes wrong and when, and a suggested fix, under one of these labels:

- **Must fix:** wrong, unsafe or leaking. Blocks the merge.
- **Should fix:** a real weakness; dev fixes it or says why not.
- **Optional:** take it or leave it.

If you found nothing, say so and list what you checked. After fixes, review only the new commits. If a finding is still disputed after two rounds, ask the maintainer.

## Limits

- Don't push fixes, approve or merge.
- Leave out style preferences and problems that were there before, unless this change makes them worse.
