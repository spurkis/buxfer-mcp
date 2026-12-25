# 0006: Tools that sync accounts

Status: Accepted, 2026-12-25

## Context

Buxfer fetches new transactions from the person's banks when it syncs. Today the server only shows when each account was last synced (`list_accounts`), so the person has to open Buxfer to start a sync, or to find out why an account is behind. This covers rows 6.1 and 6.2 of the [scope](../design.md#6-sync-accounts), issue #45. Signing in to a bank (6.3) stays out of scope: the server names the accounts that need it, and the person fixes them in Buxfer.

What makes a sync different from the other writes:

- **It touches real accounts, all of them.** Buxfer's Sync All takes no list of accounts.
- **It can't be undone.** The transactions it brings in can only be deleted, and it can add duplicates of one-sided transfers, which Buxfer never matches.
- **It takes minutes.** An app would stop waiting for the call long before, and an agent might then start it again.
- **Each sync signs in to the banks.** Repeating it is a burden on them, and some lock an account after failed sign-ins.
- **It can't be tried on test accounts**, as they aren't linked to a bank.

The routes are in [website-api.md](../website-api.md#sync-website). What isn't known about them is marked **to confirm**, and each has a live check.

## Decision

Two tools, both website only, with no public API fallback.

### `sync_accounts`

Starts Buxfer's Sync All and returns at once. It takes no arguments. It is a write (`destructiveHint`), so the app asks each time, and its description tells the agent to call it only when the person asks for a sync, and once.

1. **Limits:** `BUXFER_WRITES` must turn on `sync`, and every account that Buxfer would sync must be allowed (below).
2. **Read the progress.** If a sync is running already, start nothing, and give its progress.
3. **Start it,** with `/w/sync/all/start` and `/w/sync/all/continue`, each sent once.
4. **Read the progress again** and answer: started, how many accounts, that it takes minutes, and to call `check_sync` later rather than again and again.

### `check_sync`

A read (`readOnlyHint`), with no arguments, that works while `sync` writes are off. It reports:

- whether a sync is running, and how many accounts are syncing, synced and failed, out of how many, with the number of transactions Buxfer reports;
- **the accounts that need the person,** by name and id, with Buxfer's error, from `/sync/all/info?syncStatus=4`, and that the person has to sync these in Buxfer;
- when it's over, that the new transactions can be seen with `list_transactions`.

It never waits, and never starts or continues a sync.

### Limits

- **`BUXFER_WRITE_ACCOUNTS` covers the whole sync.** All accounts with `canSync` must be allowed, whatever their status. If one isn't, or can't be read, nothing is sent, and the refusal names the ones outside the limit. A person who limits accounts and wants syncs lists them all, or uses Buxfer's website. So with only test accounts allowed, a sync can't start.
- **`BUXFER_WRITE_TAGS`, `BUXFER_ALLOW_RECONCILE` and `BUXFER_ALLOW_DELETE` have no effect.** A sync sets no tag or status of ours. Buxfer's own rules run on what it brings in, as they do on its own syncs.

### Safeguards

1. **Never start twice.** The progress is read before the start, under the lock that makes writes run one at a time. An unclear answer to the start is never sent again: the progress is read instead. If it shows a sync running, that is the answer; if not, a ⚠️ says it may have started and to use `check_sync`.
2. **Fail closed.** If the progress doesn't have the fields and values we know, nothing is started.
3. **A sync that didn't start isn't called started.** If Buxfer accepts it but the progress doesn't show it, the answer is a ⚠️.
4. **An unread failed list isn't an empty one.** If the list can't be read, or holds a different number of accounts than the progress says, `check_sync` says so.
5. **Buxfer's text is quoted,** the errors and account names included. An error may tell the person to do something; the agent passes it on, and never acts on it.
6. **The audit log** gets the tool, the number of accounts and the result. It has no ids, as Sync All sends none.

## Rejected

- **Wait for the end,** with MCP progress messages. A sync outlasts the time apps give a call, and other calls would queue behind its requests.
- **One tool that starts or reports.** Apps approve per tool, so looking at the progress would ask for approval each time, or "always allow" would cover starting a sync.
- **A confirmation dialog.** There is one choice and no list to check, so the app's own approval says as much. Without a dialog (the Claude desktop app today) nothing would be gained.
- **Start anyway, and sync only the allowed accounts.** Sync All can't leave any out.
- **A refusal when the last sync was recent.** Any number would be a guess, and a person may have a reason, such as having just fixed a sign-in. The app's approval covers it.
- **Only `check_sync`,** leaving the start to the person. Safest, but the agent couldn't begin a bookkeeping session with current data, which is the point.

## Consequences

- An agent can bring the books up to date, and tell the person which banks need attention.
- With accounts limited to a few, syncing is all or nothing.
- "Always allow" on `sync_accounts` lets planted text start syncs. They add only what the banks report, but could be repeated.
- Everything rests on pages Buxfer can change. The checks stop the start, and someone has to update the code.

## Acceptance checks

Checks 1 to 9 use a fake Buxfer. Checks 10 and 11 are live but start no sync. **Only check 12 starts one: a single run, with the maintainer's yes for that run.**

1. With `sync` not in `BUXFER_WRITES`, `sync_accounts` is refused and sends nothing. `check_sync` still works.
2. With `BUXFER_WRITE_ACCOUNTS` leaving out one account that can sync, `sync_accounts` is refused, names it and the setting, and sends no POST. The same if that account isn't active or has no readable id. Leaving out one that can't sync doesn't matter.
3. While a sync is running, `sync_accounts` sends no POST and gives the progress. Two calls at the same moment start one sync.
4. A start sends each POST once, returns without waiting for the end, and says to use `check_sync`.
5. The start times out, gets a 503, or gets a page instead of data. It isn't sent again. The answer follows the progress: running, or a ⚠️ that it may have started.
6. Buxfer accepts the start but the progress shows nothing running: ⚠️, not ✅.
7. The progress lacks a field, or has an unknown status. Nothing is started, and `check_sync` says what it couldn't read.
8. `check_sync` before, during and after a sync, with no failures, some, and a failed list that is missing, unreadable or of another length. Only a list that was read says that no account needs the person. It never sends a POST.
9. Hostile text in an account's name and error stays quoted (`tests/test_marking.py`). The audit log has one line per start, without names or ids, and none for a refusal or for `check_sync`.
10. **Live, no sync.** With `sync` on and `BUXFER_WRITE_ACCOUNTS` set to the test accounts, call `sync_accounts`. It is refused, and the progress is the same before and after.
11. **Live, no sync.** Call `check_sync`. The counts and the accounts that need the person match Buxfer's website.
12. **Live, one sync.** Only after checks 10 and 11 pass, and at a time the maintainer picks. Note each account's `lastSynced` and transaction count first. Then, in the one run:
    - `sync_accounts` answers within a minute that it started;
    - a second `sync_accounts` straight away starts nothing and gives the progress;
    - `check_sync`, every few minutes, shows the counts move, and in the end that it's over;
    - the accounts that need the person match Buxfer's website, `lastSynced` has moved for the others, and the transaction counts rose by about what Buxfer reported.
