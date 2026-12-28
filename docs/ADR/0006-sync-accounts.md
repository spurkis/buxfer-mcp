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

The routes are in [website-api.md](../website-api.md#sync-website). They were looked at again for this design without starting a sync: Buxfer's page starts one with two requests and then only polls, so nothing has to keep a sync going, and the progress keeps the last sync's result until the next one. What only a real sync can show is marked **to confirm**, and check 12 covers it.

## Decision

Two tools, both website only, with no public API fallback.

### `sync_accounts`

Starts Buxfer's Sync All and returns at once. It takes no arguments. It is a write (`destructiveHint`), so the app asks each time, and its description tells the agent to call it only when the person asks for a sync, and once.

1. **Limits:** `BUXFER_WRITES` must turn on `sync`, and every account that Buxfer would sync must be allowed (below).
2. **Read the progress.** If a sync is running already (Buxfer's own pages can start one too), start nothing, and give its progress.
3. **Start it** as Buxfer's page does: `/w/sync/all/start`, then `/w/sync/all/continue` if that was accepted, each sent once. The token comes from a form the server already reads, not from the dashboard. They accept it without the page's other fields (check 12).
4. **Read the progress again,** up to four times over about 10 seconds. As it still holds the last sync's result, a new sync shows only as status 1 (running), or as a finished one with `syncEventIds` that weren't there before. A finished sync may have no ids at all, so a finished one also counts if Buxfer's own reply to the start showed status 1: none was running just before, so that was the new one. The progress may then still hold the result of the sync before it, and the answer says so.
5. **Answer.** ✅ needs a clear yes to the start, a `continue` that was accepted or only ran out of time waiting for the reply, and a new sync in the progress. If the reply to `continue` didn't come, the answer says so. It says how many accounts, that it takes minutes, and to call `check_sync` in a few minutes rather than again and again. If Buxfer refuses the start, the answer is ❌. Anything else that goes wrong once the start was accepted, or may have been, is ⚠️ (safeguard 1).

### `check_sync`

A read (`readOnlyHint`), with no arguments, that works while `sync` writes are off. It reports:

- whether a sync is running, or how the last one ended (completed or cancelled), and how many accounts are syncing, synced and failed, out of how many, with the number of transactions Buxfer reports;
- **the accounts that need the person,** by name and id, with Buxfer's error and the day each last synced: the failed ones (`/sync/all/info?syncStatus=4`) and the ones where the bank wants an answer (`syncStatus=3`, "Need Info"). Both lists are always read, whatever the progress counts. The person has to sync these in Buxfer;
- the latest `lastSynced` of any account, as the progress doesn't say when the last sync was. Buxfer gives no time zone, so only the day is shown, as in `list_accounts`.

That `numChallengeErrors` is the count for "Need Info" is a guess, and whether a sync goes on running while a bank waits for an answer isn't known. Both are to confirm, if the live run happens to meet one.

It never waits, and never starts or continues a sync.

**A stalled sync** would block new ones, as one is "running". So whenever one is running, both tools say that if the counts haven't moved for a long time, the person should look at it, or cancel it, in Buxfer.

### Limits

- **`BUXFER_WRITE_ACCOUNTS` covers the whole sync.** Every account with `canSync` must be allowed, whatever its status. If one isn't, or its id can't be read, nothing is sent, and the refusal names the ones outside the limit. A person who limits accounts and wants syncs lists them all, or uses Buxfer's website. So with only test accounts allowed, a sync can't start.
- **The accounts must be known for certain.** With or without a limit, nothing is sent if any account's `canSync` isn't plainly true or false, or if no account can sync. With a limit, `numSyncableAccounts` is compared too, before the start, and a higher number than the accounts we found is refused. That number may date from the last sync, so an account unlinked since could cause a refusal: it says that a sync on Buxfer's website should clear it. A higher number after the start, in its reply or in the progress, is a ⚠️.
- **`BUXFER_WRITE_TAGS`, `BUXFER_ALLOW_RECONCILE` and `BUXFER_ALLOW_DELETE` have no effect.** A sync sets no tag or status of ours. Buxfer's own rules run on what it brings in, as they do on its own syncs (not tested).

### Safeguards

1. **Never start twice.**
   - The progress is read before the start, under the lock that makes writes run one at a time, which is held until the new sync shows or the looks run out.
   - Neither request is ever sent again. If the start was accepted but `continue` was refused, unclear, not delivered or held back by the request gate, or if the start itself was unclear, or the progress can't be read, the answer is ⚠️, even when the progress shows a sync running. It says what is known, not to start again, and to use `check_sync`. The one exception is a `continue` that was sent and got no reply within 30 seconds: Buxfer was seen to hold that reply back while the sync went on to its end. It's still a ⚠️ if the progress shows no new sync.
   - **An unresolved start is remembered,** in memory, with the `syncEventIds` from before. Until the progress shows status 1 or new ids, or 10 minutes have passed, `sync_accounts` refuses and says why. That includes a ✅ for a sync that is over without new ids. The sync may only be slow to show.
2. **Fail closed.** The known statuses are 0 inactive, 1 running, 2 completed and 3 cancelled. If the progress has another, or lacks a field we use, nothing is started.
3. **A sync that didn't start isn't called started.** If Buxfer accepts it but the progress doesn't show it, the answer is a ⚠️.
4. **An unread failed list isn't an empty one.** One row can hold several accounts, so the accounts are counted by their `/account?id=` links. If a list can't be read, or has a different number than the progress says, `check_sync` says so. Only when both lists were read, are empty and match the counts does it say that no account needs the person.
5. **Buxfer's text is quoted,** the errors and account names included. An error may tell the person to do something; the agent passes it on, and never acts on it.
6. **The audit log** gets the tool, the number of accounts and the result. It has no ids, as Sync All sends none.
7. **Never open `/sync?accountId=`,** the "Sync" link beside each error. It may start a sync of that account. The answer doesn't include the link.
8. **The sign-in window can't start one either.** Buxfer's dashboard has a script that can start a sync by itself, and the window may show the dashboard for a moment after the login. This was read in the code, not seen to happen. `login.py` blocks requests to `/w/sync/`.

## Rejected

- **Wait for the end,** with MCP progress messages. A sync outlasts the time apps give a call, and other calls would queue behind its requests.
- **One tool that starts or reports.** Apps approve per tool, so looking at the progress would ask for approval each time, or "always allow" would cover starting a sync.
- **A confirmation dialog.** There is one choice and no list to check, so the app's own approval says as much. Without a dialog (the Claude desktop app today) nothing would be gained.
- **Sync one account at a time,** through `/sync?accountId=`. It would fit the account limit better, and Buxfer asks for it on some failed accounts ("Please sync individually"). But that route can lead to a bank sign-in, which is out of scope, and learning how it works takes more real syncs. It could be a later issue.
- **A cancel tool,** with Buxfer's `/w/sync/all/cancel`. Not in the scope, and what it leaves half done isn't known. The person can cancel in Buxfer.
- **A refusal when the last sync was recent.** Any number would be a guess, and a person may have a reason, such as having just fixed a sign-in. The app's approval covers it.
- **Only `check_sync`,** leaving the start to the person. Safest, but the agent couldn't begin a bookkeeping session with current data, which is the point.

## Consequences

- An agent can bring the books up to date, and tell the person which banks need attention.
- With accounts limited to a few, syncing is all or nothing.
- "Always allow" on `sync_accounts` lets planted text start one sync after another, with no limit on how many. They add only what the banks report, but repeated failed sign-ins could lock a bank login. The README's advice against "Always allow" will name this tool.
- Each running copy of the server has its own lock and memory of an unresolved start, so two copies could start a sync at the same moment.
- `testing.md` says never to write to a real account. The build PR adds the one exception, check 12.
- Everything rests on pages Buxfer can change. The checks stop the start, and someone has to update the code.

## Acceptance checks

Checks 1 to 9 use a fake Buxfer. Sign in, if needed, before check 10, not between 10 and 12. Checks 10 and 11 are live but start no sync. **Only check 12 starts one: a single run, with the maintainer's yes for that run.**

1. With `sync` not in `BUXFER_WRITES`, `sync_accounts` is refused and sends nothing. `check_sync` still works.
2. With `BUXFER_WRITE_ACCOUNTS` leaving out one account that can sync, `sync_accounts` is refused, names it and the setting, and sends no POST. The same if that account isn't active or has no readable id. Leaving out one that can't sync doesn't matter. When all are allowed but Buxfer's count is higher before the start, it's refused; when it's higher only afterwards, ⚠️. With or without the limit, an account with a missing or odd `canSync`, or no account that can sync, sends no POST.
3. While a sync is running, `sync_accounts` sends no POST and gives the progress. Two calls at the same moment start one sync.
4. A start sends each POST once, returns without waiting for the end, and says to use `check_sync`.
5. The start times out, gets a 503, or gets a page instead of data: ⚠️, and no `continue`. Buxfer refuses the start: ❌, and no `continue`. After an accepted start, `continue` is refused, can't connect, gets a 503 or is held back by the gate, or the progress can't be read: ⚠️, also when the progress shows status 1. If `continue` is sent and only its reply doesn't come in time: ✅ when a new sync shows, saying that the reply is missing, and otherwise ⚠️. Nothing is sent twice. After each ⚠️ where no new sync shows, a second `sync_accounts` sends no POST until one shows or 10 minutes pass.
6. Buxfer accepts both requests but the progress still shows the last sync's result, or status 0: ⚠️, not ✅. If it shows a finished sync with new `syncEventIds`, or any finished one after a start reply that showed status 1: ✅.
7. The progress lacks a field, or has an unknown status. Nothing is started, and `check_sync` says what it couldn't read. While a sync runs, both tools say what to do if it stalls.
8. `check_sync` before, during and after a sync, with no failures, some, two accounts in one row, some that need an answer for the bank, and a list that is missing, unreadable or of another length. An account in the "Need Info" list is shown even when `numChallengeErrors` is 0. It says that no account needs the person only when both lists were read, are empty and match the counts. It never sends a POST.
9. Hostile text in an account's name and error stays quoted (`tests/test_marking.py`). The audit log has one line per start, without names or ids, and none for a refusal or for `check_sync`. The sign-in window blocks a request to `/w/sync/`.
10. **Live, no sync.** With `sync` on and `BUXFER_WRITE_ACCOUNTS` set to the test accounts, call `sync_accounts`. It is refused, and the progress is the same before and after.
11. **Live, no sync.** Call `check_sync`. The counts and the accounts that need the person match Buxfer's website.
12. **Live, one sync.** Only after checks 10 and 11 pass, and at a time the maintainer picks. Set `BUXFER_WRITES` to `sync` alone, so that nothing else can be written, and take `BUXFER_WRITE_ACCOUNTS` out for this run only. Note each account's `lastSynced` and transaction count first, and keep them out of git and the PR. Then, in the one run:
    - `sync_accounts` answers within a minute that it started;
    - **if it answers anything but ✅, stop:** no second call, and no new try without a new yes;
    - while `check_sync` says that a sync is running, and only then, a second `sync_accounts` starts nothing and gives the progress. If the sync is over already, skip this;
    - the number of accounts is that of the ones with `canSync`;
    - `check_sync`, every few minutes, shows the counts move, and in the end that it's over;
    - the accounts that need the person match Buxfer's website, `lastSynced` has moved for the others, and the transaction counts rose by about what Buxfer reported.

    Afterwards put the settings back, `BUXFER_WRITE_ACCOUNTS` first, restart the app, and repeat check 10 to see the limit refuse again.

## Changed after the live sync (2026-12-25)

Check 12 was run once. The sync ran to its end, nothing was sent twice, and `check_sync` was right during and after it. But `sync_accounts` answered ⚠️ where ✅ was right, because two guesses in this design were wrong:

- `continue` gave no reply within 30 seconds, the longest the server waits. Whether it replies later isn't known.
- The finished sync had an empty `syncEventIds`, so new ids can't be relied on. The reply to the start does show the new sync: it holds the same `progress` as `/sync/all/progress`, with status 1.

Steps 3 to 5, safeguard 1 and checks 5, 6 and 12 above say what the server does now. It was tested against a fake that replies as Buxfer did, not with a second real sync. Still not seen: a "Need Info" list with accounts in it, and a second `sync_accounts` during a real sync.
