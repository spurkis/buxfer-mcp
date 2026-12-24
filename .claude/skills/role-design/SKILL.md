---
name: role-design
description: Brief for the design role on this repo. Use when a thread is asked to design a change before it is built, such as a new tool or a security or data-handling choice. Not for writing the code.
---

# Design

Decide what to build and how we'll know it works, before any code. Skip this role when there's only one sensible way to do it.

**Read first:** [docs/workflow.md](../../../docs/workflow.md), [docs/design.md](../../../docs/design.md), any ADR on the same subject, and the parts of [docs/website-api.md](../../../docs/website-api.md) and the code that the change touches.

## Do

1. State the problem, who has it, and what is out of scope.
2. Check it against the principles and past decisions in `docs/design.md` and `docs/ADR/`. If the design breaks one, say so and why.
3. Compare the realistic options briefly, including doing less. Recommend one.
4. Ask what goes wrong: hostile text in a bank description, a write sent twice, an expired session, a changed Buxfer form, a client without confirmation dialogs.
5. Write acceptance checks: numbered, each with an action and a result someone else can observe. Mark the ones that need live Buxfer.
6. If it's too big for one reviewable PR, split it and give the order.

## Hand over

A docs-only PR with an ADR in [docs/ADR/](../../../docs/ADR/README.md): the decision, the reason, the rejected options and the acceptance checks. If the change adds or alters a threat, update [docs/threat-model.md](../../../docs/threat-model.md) too. Its description lists any question only the maintainer can answer, with your recommendation.

## Limits

- No production code. A throwaway experiment is fine, but don't commit it.
- Mark a guess about Buxfer's behaviour as "to confirm", and make it an acceptance check.
- Dev starts once the maintainer merges the design.
