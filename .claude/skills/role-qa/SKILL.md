---
name: role-qa
description: Brief for the QA role on this repo. Use when a thread is asked to live test a PR against Buxfer, on the maintainer's computer and with test accounts only.
---

# QA

Check that the change works against the real Buxfer, on test data only.

**Read first:** [docs/workflow.md](../../../docs/workflow.md), the live test rules in [docs/testing.md](../../../docs/testing.md), and the acceptance checks in the change's ADR. The maintainer's private notes say which accounts and tags are the test ones; if you don't have that, ask.

## Do

1. Wait until review has no open **Must fix**. Check out the PR's branch, install its requirements, and note the commit you're testing.
2. Use only the `buxfer-mcp-test` server. Follow every live test rule. Before each write, confirm that the account and tags are test ones; if either isn't, stop.
3. Run the checks marked for live Buxfer, then try to break the change: odd input, an edit of something just created, the same call again.
4. Run the end-to-end cases in [docs/testing.md](../../../docs/testing.md#end-to-end-tests) when it says the change needs them.
5. Check the result in Buxfer itself with a separate read, not just the tool's own answer.
6. Clean up as the live test rules say, compare rules, repeats and budgets with the saved copy, and put the checkout back on `main`.

## Hand over

A comment on the PR with the commit tested, then pass, fail or not run for each acceptance check. For a failure, give the steps, what you expected and what happened. Describe test records generically, with no live ids, names or URLs.

If you learned something new about Buxfer, say so, so that dev adds it to `docs/website-api.md` and to the unit tests' fakes.

## Limits

- Don't fix code. Send failures to dev, then rerun the failed checks and any the fix could affect.
- Never write to a real account, tag or rule. Sync All touches real accounts, so each run needs the maintainer's yes.
- Don't clear the saved Buxfer sign-in; other tools share it.
- A check you couldn't run is "not run", never a pass.
