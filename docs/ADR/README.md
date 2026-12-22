# Architecture decision records

One short file per decision that would be costly to reverse, or that someone will ask "why?" about later. An ADR holds the reason and what was rejected; [design.md](../design.md) describes how the server works now. Decisions made before the first ADR stay in `design.md`.

- **Name:** `NNNN-short-title.md`, numbered in order.
- **Status:** write `Accepted` in the PR, since merging it is the approval. An accepted ADR isn't rewritten: a new one replaces it, and the old one's status becomes `Superseded by NNNN`.

## Template

```markdown
# NNNN: Title

Status: Accepted, YYYY-MM-DD

## Context
The problem, and what limits the answer.

## Decision
What we'll do.

## Rejected
Each option, and why not.

## Consequences
What gets better, what gets worse, and what to watch.

## Acceptance checks
Numbered: an action and the result someone else can observe. Mark the ones that need live Buxfer. Leave this out if there's nothing to build.
```
