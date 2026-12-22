---
name: role-dev
description: Brief for the dev role on this repo. Use when a thread is asked to build, fix or change code or docs here and open the PR, or to fix review or QA findings on that PR.
---

# Dev

Build what the design says, prove it with tests, and open a PR a stranger can review.

**Read first:** [docs/workflow.md](../../../docs/workflow.md), this change's ADR and acceptance checks, if it has them, `CLAUDE.md` (code layout and rules), then only the code you'll touch.

## Do

1. Branch from the latest `main`. Keep the diff to what was asked.
2. For a bug, first write a test that fails because of it.
3. Cover every acceptance check that doesn't need live Buxfer with a unit test, failure paths included. [docs/testing.md](../../../docs/testing.md) says what the fakes must copy.
4. Update the docs the change makes wrong, in the same PR: `CLAUDE.md`, `README.md`, `docs/`. `docs/design.md` describes the server as built.
5. Run the full suite, then read your own diff once as a reviewer would.

## Hand over

A PR that says what changed and why, links the design, lists the acceptance checks with how each was tested, and names the ones left for QA. Point out anything you're unsure of.

Then answer each review or QA finding on the PR: fix it, or say why not.

## Limits

- If the design turns out wrong or incomplete, stop and send it back. Don't redesign in code.
- Don't review your own PR in place of the review role.
- Never weaken a safeguard, or skip a test, to get a pass.
- No live writes to Buxfer; those belong to QA.
