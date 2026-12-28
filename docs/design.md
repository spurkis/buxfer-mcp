# Buxfer MCP: design

Status: agreed, 2026-12-19. How Buxfer's website API works, route by route, is in [website-api.md](website-api.md); how it is tested is in [testing.md](testing.md); what could go wrong, and what we accept, is in [threat-model.md](threat-model.md).

## Scope

The Buxfer MCP server covers typical bookkeeping workflow needs. The following table details what's in scope, and what the two Buxfer APIs can do.

### 1. Transactions
Fields: `amount`, `date`, `description`, `tags`, `status`, `type`, `accountId`, `memo`, `url`, `currency`, `isSplit`, `hasAttachment`

| In? |  #  | Capability | Today | Public API | Website API |
| --- | --- | ---------- | ----- | ---------- | ----------- |
| ✅ | 1.1 | Create | `save_transaction` (website) | ✅ `transaction_add` <br> ❌ no `memo` or `url`; `status` Cleared or Pending only | ✅ `/w/transaction/add`: all fields <br> ❌ the new id is not returned; the two sides of a transfer aren't joined |
| ✅ | 1.2 | Read | `list_transactions` (website; public API as the fallback), `count_transactions` (website) | ✅ `transactions` <br> ❌ no `memo`, `url`, `currency` or `isSplit` | ✅ `/apix/transactions`, `/apix/transaction?id=`: all fields except `url` <br> ❌ a split’s parent errors on `/apix/transaction` <br> ⚠️ 10 on the first page, up to 50 on later ones, with no page-size option and no total; the list page, `/a/transactions`, has the total |
| ✅ | 1.3 | Update | `save_transaction` with `transaction_id` (website) | ✅ `transaction_edit` <br> ❌ no `memo` or `url`; `status` `Cleared` or `Pending` only | ✅ edit form (`/w/transaction/add` with `parentTid`): all fields |
| ✅ | 1.3.1 | Bulk Update | `edit_transactions` (website) | ❌ | ✅ `/w/transaction/bulk/action` with `actionName=edit`: only fields given change; `tagsToAdd`/`tagsToRemove` |
| ✅ | 1.4 | Delete | `delete_transactions` (website) | ✅ `transaction_delete` | ✅ `/w/transaction/delete` (restorable for 45 days) |
| ✅ | 1.4.1 | Bulk Delete | `delete_transactions` (website): one at a time, not with the bulk action | ❌ | ✅ `/w/transaction/bulk/action` with `actionName=delete` <br> ⚠️ no confirmation step (but restorable for 45 days) |
| ✅ | 1.5 | Split | `split_transaction`, `unsplit_transaction` (website) | ❌ | ✅ `/w/transaction/split` to create/update ✅ `/w/split/remove` to remove <br> ❌ some fields can’t be edited after split: to change `memo`/`url`, remove splits, edit, re-split |
| ✅ | 1.6 | Search: Text | `list_transactions`, `count_transactions`: `keywords`, `match_type` (website) | ❌ | ✅ `/apix/transactions` with `keywords` and `keywords-matchType` (contains any word, phrase, equals, starts with, wildcard); searches `description` and `memo` |
| ✅ | 1.7 | Search: Filters | `list_transactions`, `count_transactions`: account, tag or untagged, dates or month, status, type, amount (website) <br> ⚠️ `list_transactions` falls back to the public API, without the amount filter | ✅ `accountId`, `tagId`, `startDate`, `endDate`, `status`, `budgetId`, `contactId`, `groupId` (or the matching `...Name`) | ✅ `/apix/transactions`: `accountId`, `tagId` (`0` = untagged), `transactionType`, `status` (incl. `reconciled`), `amount` with `amount-matchType` (=, >, >=, <, <=), `startDate`, `endDate` <br> ⚠️ unknown parameters (e.g. `tagName`) are ignored, not refused |
| ✅ | 1.8 | Upload (OFX, CSV, QIF, IIF, JSON) | `upload_statement` (website) | ❓ `upload_statement` <br> ⚠️ takes the statement’s text, not a file <br> ❓ OFX and CSV untested | ✅ `/w/upload/file`, then `/w/upload`: OFX, CSV, QIF, IIF, JSON; rows already in the account are matched, not duplicated <br> ⚠️ CSV needs a column map, and can’t set `status` or account |

### 2. Repeating Transactions (reminders)
Fields: `name`, `description`, `type`, `transactionType`, `amount`, `accountId`, `tags`, `startDate`, `stopDate`, `periodUnit`, `periodSize`, `nextExecution`, `dueDateDescription`, `editMode`

| In? |  #  | Capability | Today | Public API | Website API |
| --- | --- | ---------- | ----- | ---------- | ----------- |
| ✅ | 2.1 | Create | `save_repeat` (website) | ❌ | ✅ `/w/reminder/save`: all fields <br> ❌ the form defaults to a live account, and the new id is not returned; the transaction Add form’s repeat fields drop `tagNames` |
| ✅ | 2.2 | Read | `list_repeats` (website) | ✅ `reminders` | ✅ `/apix/reminders` |
| ✅ | 2.3 | Update | `save_repeat` (website) | ❌ | ✅ `/w/reminder/save` with `reminderId`: all fields, for one date or all future ones (`editMode`) <br> ❌ tags are shared by all dates; a date already changed by itself can’t be changed again here |
| ✅ | 2.4 | Delete | `delete_repeat` (website) | ❌ | ✅ `/w/reminder/delete`: one date or all future ones <br> ❌ can’t be undone |
| ❌ | 2.5 | Bulk Delete | *Out of scope* | *Out of scope* | *Out of scope* |

### 3. Rules
Fields: `filters` (`filter`: `description`, `account`, `amount`, `date`, `transaction_type`; each with `matchType` and `value`), `actions` (`action`: `tag_add`, `description_edit`, `description_remove`, `type_edit`, `status_edit`, `transfer_set_source`, `transfer_set_destination`; each with `value`)

| In? |  #  | Capability | Today | Public API | Website API |
| --- | --- | ---------- | ----- | ---------- | ----------- |
| ✅ | 3.1 | Create | `save_rule` (website) | ❌ | ✅ `/w/rule/add`: all fields, up to 5 filters and 5 actions; optional `applyRule` (apply to past transactions) <br> ❌ the new rule’s id is not returned |
| ✅ | 3.2 | Read | `list_rules` (website) | ❌ | ✅ `/apix/rules` |
| ✅ | 3.3 | Update | `save_rule` with `rule_id` (website): replaces the whole rule | ❌ | ✅ `/w/rule/add` with `id`: all fields, replaced as a whole; `applyRule` re-applies to past transactions |
| ✅ | 3.4 | Delete | `delete_rules` (website) | ❌ | ✅ `/w/rule/delete` with `id` <br> ❌ can’t be undone; tags it already added stay |
| ✅ | 3.5 | Bulk Delete | `delete_rules` (website): up to 50, one at a time | ❌ | ❌ only a Delete All button, which a tool must never use |

### 4. Tags
Fields: `name` (full path), `relativeName`, `parentId`

| In? |  #  | Capability | Today | Public API | Website API |
| --- | --- | ---------- | ----- | ---------- | ----------- |
| ✅ | 4.1 | Create | `save_tag` (website) | ❌ | ✅ `/w/tag/add` <br> ❌ `/` accepted inside a name (reads like nesting); name cut at the first emoji |
| ✅ | 4.2 | Read | `list_tags` (website; public API as the fallback) | ✅ `tags` | ✅ `/apix/tags` |
| ✅ | 4.3 | Update | `save_tag` with `new_name` (website) | ❌ | ✅ `/w/tag/edit`: `name` and parent |
| ✅ | 4.4 | Delete | `delete_tags` (website) | ❌ | ✅ `/w/tag/delete` <br> ❌ also removes the tag from its transactions, or replaces it with the tag it was under, and deletes its budgets |
| ✅ | 4.5 | Bulk Delete | `delete_tags` (website): up to 50, one at a time | ❌ | ❌ |

### 5. Budgets
Fields: `name`, `displayName`, `topLevelId`, `amounts` (`budgeted`, `activity`, `available`, `forecast`), `isOverlimit`

| In? |  #  | Capability | Today | Public API | Website API |
| --- | --- | ---------- | ----- | ---------- | ----------- |
| ✅ | 5.1 | Create | `save_budget` (website) | ❌ | ✅ `/w/budget/save` (end of a 5-step wizard): all fields, plus `periodUnit`, `startDate`, `accountId`, `isRolledOver` <br> ❌ replaces the tag’s budget without a warning; the new id is not returned |
| ✅ | 5.2 | Read | `list_budgets` (website; this month's falls back to the public API) | ✅ `budgets` | ✅ `/apix/budgets`: this month’s amounts <br> ✅ `/budget/edit?tagId=`: one tag’s budget, past and future |
| ✅ | 5.3 | Update | `save_budget` (website) | ❌ | ✅ `/w/budget/save` with `budgetId`: all fields, for one period or all future ones <br> ❌ fails unless `isRolledOver` is sent, and the form doesn’t show when it’s on |
| ✅ | 5.4 | Delete | `delete_budget` (website) | ❌ | ✅ `/w/budget/delete`: one period, all future ones or everything <br> ❌ can’t be undone |

### 6. Sync Accounts
Fields: *n/a*

| In? |  #  | Capability | Today | Public API | Website API |
| --- | --- | ---------- | ----- | ---------- | ----------- |
| ✅ | 6.1 | Start sync | `sync_accounts` (website) | ❌ | ✅ `/w/sync/all/start`, then `/w/sync/all/continue` <br> ❌ takes minutes: start it and report progress rather than wait |
| ✅ | 6.2 | Sync status | `check_sync` (website); `list_accounts`: `lastSynced` | ✅ `accounts`: `lastSynced` <br> ❌ no sync status or errors | ✅ `/sync/all/progress`: counts syncing, synced and failed; `/sync/all/info?syncStatus=4`: accounts that need the person, with the error; `/apix/accounts`: `lastSynced`, `canSync` <br> ❌ `bank.status` doesn’t show which accounts failed |
| ❌ | 6.3 | Sync login interactions | Out of scope: the person signs in to Buxfer to fix it | *Out of scope* | *Out of scope* |

### 7. Download Data
Fields: *n/a*

| In? |  #  | Capability | Today | Public API | Website API |
| --- | --- | ---------- | ----- | ---------- | ----------- |
| ✅ | 7.1 | Transactions | `download_transactions` (website) | ❌ | ✅ `/w/transactions/export`, then a file link: CSV, TSV, OFX, QBO, QIF, HTML <br> ❌ no transactions dated after today |
| ❌ | 7.2 | Insights, Budgets, Accounts, Tags, Reminders, Investments, Attachments | *Out of scope* | ❌ | *Out of scope* |

### 8. Membership (My Account > Settings > Membership, *read only*)
Fields: `plan`, `renewsOn`, `paymentMethod` (type only, e.g. Credit Card); payments: `date`, `type`, `amount` (with currency), `plan`, `period`, `method`, invoice id

| In? |  #  | Capability | Today | Public API | Website API |
| --- | --- | ---------- | ----- | ---------- | ----------- |
| ✅ | 8.1 | Read plan, renewal date and payment method type | `list_membership_payments` (website) | ❌ | ✅ `/settings?type=membership&__mode=async` <br> ⚠️ HTML only (no JSON route found) |
| ✅ | 8.2 | List invoices | `list_membership_payments` (website) | ❌ | ✅ the same page's Payments table, with a `/membership/invoice?id=` link per payment <br> ⚠️ HTML only (no JSON route found) |
| ✅ | 8.3 | Download an invoice | `download_membership_invoice` (website) | ❌ | ✅ `/membership/invoice?id=`: a small printable HTML page <br> ⚠️ no PDF available |
| ❌ | 8.4 | Change plan, cancel, update payment method, gifts, invoice settings | *Out of scope* | ❌ | *Out of scope* |

**Out of scope:**

- Creating, changing or deleting accounts.
- Linking accounts to banks.
- Fixing sync problems, such as a bank sign-in. The tool reports the problem and asks the person to sign in to Buxfer and fix it.
- Everything under My Account (except Download, 7.1, and reading Membership, 8).
- Support, IOUs, Insights, Forecasts, Investments and Retirement.
- Copying or printing transactions.
- Favouriting accounts, tags, etc.

## Files

Some tools produce files: a membership invoice (8.3) and a transactions download (7.1).

1. **Saved as PDF (or the export's own format) on the computer the server runs on.** Buxfer serves invoices as HTML, so the server prints the PDF with a Chromium-type browser that sign-in already finds (Playwright's own, Chrome, Edge or Brave), with no new library. With no such browser it saves the HTML and says so, so the agent can convert it another way.
2. **The caller chooses where.** The tool takes a folder or file path, agreed between the person and the agent (e.g. a skill's Google Drive folder, `~/Downloads`, a Windows Desktop). With no path it uses the Downloads folder. The answer gives the full path saved, so the agent can move or upload it next.
3. **Never overwrite.** An existing file with the same name gets a numbered name instead.
4. **Checked before Buxfer is asked** (`files.py`, shared by both tools). Network addresses, relative paths, hidden places, missing folders and other endings are refused, and links are followed and checked again. The rules and reasons are in [ADR 0007](ADR/0007-transaction-download.md#where-the-file-goes).
5. **An invoice's contents stay out of the chat.** It holds the person's name, email address and place, so `download_membership_invoice` answers only with the file's path. `list_membership_payments` shows only the type of a payment method: a known one, such as Credit Card or PayPal, or else "other (not shown)", as the rest could be a name, an address or a card's digits.
6. **The invoice is printed with nothing else around it** (`print_pdf.py`). It runs in its own process, in a headless browser with a fresh profile and without the Buxfer session. The page is first reduced to its text and layout (`safe_html.py`), and the browser is given a proxy that doesn't exist, so nothing runs, loads or connects. A saved `.html` is the same reduced page: it has no scripts, no form tokens, no links' addresses and a policy against loading anything.
   - **The look is built in** (`pages/assets.py`). Before printing, the server itself fetches the page's stylesheet and the images the page uses, and puts them inside the page. It asks only two fixed hosts, over HTTPS, without the Buxfer session or the invoice's id, and follows no redirect. It gives up on them after 20 seconds in all, and a busy file host doesn't pause requests to Buxfer. If Buxfer moves these files to another host, add it to `HOSTS`.
   - **The font, Lato, comes with the server** (`src/buxfer_mcp/fonts/`, under its own licence, the SIL Open Font License). On the website a script loads it from Google; the server doesn't ask Google for anything.
   - **A file that can't be loaded** doesn't stop the download, as the text is complete without it. The answer warns and names the file by its host and path only, as the rest of an address could hold the person's details. Images in the page's own CSS or in an `image-set()`, which Buxfer doesn't use today, aren't loaded, but get the warning too.
7. **Only an invoice is saved.** The page must have the block that holds an invoice's number and dates, so an error or sign-in page is refused.
8. **Saving a file isn't a write to Buxfer,** so `BUXFER_WRITES` doesn't apply. It isn't marked read-only either, so apps ask first, and it gets a line in the audit log.

9. **A transactions file is checked, then saved exactly as Buxfer sent it** (`exports.py`). [ADR 0007](ADR/0007-transaction-download.md) has [what is checked and the counts in the answer](ADR/0007-transaction-download.md#what-is-in-the-file), [why QIF takes one account](ADR/0007-transaction-download.md#settled-by-check-13) and [why the period must be given](ADR/0007-transaction-download.md#rejected). These details aren't in it:
   - **A transfer's other half.** When only some accounts are asked for, Buxfer adds it in CSV and OFX. Both halves have one transaction id, so one row from another account passes for an id that has one row in an account that was asked for.
   - **With no account given,** the server lists every account's id, as what Buxfer does with a blank one isn't known.
   - **The answer also names** asked-for accounts without any rows. A failed count after the save is only a note.

## Why do we prefer the website API over public API?

Because the public API only supports a small subset of actions users need. Linking source documents and splitting transactions are key to user’s reconciliation workflows, so the MCP server needs website writes to replace driving the UI. The website’s edit form posts every field at once, so there’s little point in splitting calls across Public and Website APIs. See above table for more details.

## Principles

1. **Users must give informed consent** before their data is accessed or changed.
   1. **Use a read-only config option** to prevent destructive actions.
   2. **Use MCP tool hints** (`readOnlyHint`, `destructiveHint`) to enable standard agent approvals.
   3. **Change only what was asked**, to avoid unwanted side-effects.
2. **User’s data is handled securely**, to minimise the risk of data loss or abuse.
   1. **Never store a username or password.** No code in this repo reads them, nor writes them to the keychain, config, disk or logs. Instead, rely on Buxfer’s login behaviour and trusted 3rd party browser behaviour. Tests check every output for a planted password.
   2. **Force HTTPS**, so all requests are encrypted.
   3. **Credentials live in the OS keychain by default.** That means the website `session` and API `token`, on macOS, Windows and Linux via the `keyring` library.
   4. **Credentials in environment variables is a fallback option**, and the server logs a warning whenever it uses one as plain-text is less secure. This includes the Claude config.
   5. **The server never handles passwords.** The person types their password only into Buxfer’s own page, in the sign-in window. The API token is an optional backup for when there is no valid session, fetched by a short snippet in the README that the person runs, not by the server. It reads the password at a hidden prompt, sends it to Buxfer’s `/api/login` over HTTPS and saves only the token in the keychain. The password never reaches a file, the shell history, the process list, Claude or the server. The README warns what the snippet does, and to run it only in one's own terminal, never through an agent. It also has a command for anyone who already has a token.
3. **The user experience is simple.**
   1. **Avoid manual steps**, so users can get started without deep tech skills.
   2. **Prefer browser-based sign-in**, for a familiar experience.
   3. **Keep config options simple**.
   4. **No command line or config** editing on the default path.
4. **Optional extras are available.**
   1. **Optional commands and config are well documented**, for people who need or prefer specific controls. The README gives exact commands.
5. **The website API is the default,** and the public API is a fallback for reads only, because it supports a small subset of what users need.
   - **Writes need the website.** `save_transaction` could once save through the public API, but without the checks a website save has: one save at a time, the look for a copy of a transfer, all the write limits, and the read-back. So this server changes nothing with a token alone: the tool saves nothing and asks for `sign_in`, and `make_buxfer_request` refuses anything but a GET. That is a limit of this server, not of the token, which still gives access to the account ([threat model](threat-model.md)). Bringing it back with the same checks is [issue 77](https://github.com/spurkis/buxfer-mcp/issues/77).
   - The answer of a tool that can use either API says which it used, to keep users and agents informed. `raw=true` is the exception: its JSON names the public API only when an expired session was the reason for using it.

## Reads

**Decisions:**

1. **Signed in, every read uses the website API.** The public API is used only when there is no session, or it has expired and a token is saved; the answer then says so.
2. **Transactions are fetched 10 to 50 per request** (the website's own pages: 10 on the first, up to 50 on later ones), one request at a time (see Request pacing). A call looks through up to 50 by default and 500 at most, and says when there are more.
   - **An answer has a size limit, and `start` goes on from there** (`listing.py`): [ADR 0002](ADR/0002-safer-shorter-reads.md#3-transactions-on-one-line-and-a-size-limit). `limit` counts rows looked through as `start` does, on both APIs, including the rows we leave out.
3. **Buxfer's 30-day forecast is left out** of transaction lists unless asked for.
4. **Counts come from the list page's total.** `/apix` gives no totals, but the website's own list page (`/a/transactions`, HTML) shows "1 - 100 of N". `count_transactions` reads only that N, one request per status (and per account with `by_account=true`), and scrapes no rows. Listings stay on `/apix` JSON.

## Request pacing

Apps can run read-only tools at the same time, so tools that each paced themselves would still add up to a burst. Every request to Buxfer, website and public API alike, therefore goes through one shared gate (`pacing.py`).

- **One at a time.** The gate stays closed while a request is out, then for 0.1 s after a read or 0.5 s after a write. `BUXFER_REQUEST_DELAY` can lengthen that gap, for example for live tests, but never shorten it. It stops at 5 seconds: a save takes seven or more requests, several of them after Buxfer has it, and an app that stopped waiting would show a saved transaction as a failure. The cost: a slow request holds up the others.
- **A stalled request can't hold everyone up for long.** Each has 30 seconds from start to finish (a file upload has 120), as `httpx`'s own timeout restarts whenever a byte arrives. A save that runs out of time may have gone through, and says so. A request waits at most 60 seconds behind others, then gives up unsent, and a write says that it wasn't sent.
- **Back off when Buxfer pushes back.** A 429 ("too many requests") or 503 ("unavailable") pauses the whole gate, so other calls don't keep knocking. It lasts as long as Buxfer's `Retry-After` asks (an hour at most, so an odd reply can't shut the server out for days), or else 2, 4, then 8 seconds, starting again after a good answer. Only Buxfer's own answers count: an invoice's styles come from another host (`read_elsewhere`), which takes its turn but never pauses the gate.
- **Reads are sent again**, up to three times.
- **Writes never are.** Any POST counts as a write, even one that only fetches a form. A busy answer to a save gets the same "may or may not have gone through, check first" as any unclear answer. A write that was still waiting at the gate says it wasn't sent.
- **A tool call sits through at most 30 seconds of pauses.** After that it fails at once and says how long to wait. Pauses that other calls sit through don't count. That is never reported as a missing record or an expired session, and never falls back to the public API.
- **No deadlock.** The gate is the innermost lock: nothing that holds it waits for another, so it can be used under the lock that makes saves run one at a time. That lock is let go while a dialog is open. Both are freed after an error or a cancelled call.

Limits: each running copy of the server has its own gate, and the sign-in window, which runs in its own process and checks once a second whether the person has signed in, isn't behind it. How Buxfer signals overload isn't known, and we don't provoke it to find out: back-off is tested against a fake Buxfer only.

## Safeguards for destructive actions

Each safeguard is described once: here, or in the ADR that decided it, which this list then links to.

- Writes are implemented as separate tools (e.g. `save_transaction`).
- **Read back after every write** and report any difference. A write counts as done only once its read-back matches.
- **One save at a time.** Apps can call tools at the same time, and Buxfer's edit forms post every field, so of two overlapping saves the second would put back what the first changed, and both would read back fine. Two new rules at once couldn't be told apart either. So every write tool runs under one lock (`writes.save`), from its first read to its last.
  - It lets go while a confirmation dialog is open, so a dialog that nobody answers holds up nothing. If another save ran meanwhile, the records are read and checked again after the yes, and nothing is written if they no longer look as the dialog showed them.
  - A save waits at most 60 seconds behind others. Then it gives up and says that nothing was saved, as an app that stopped waiting may send it again, and a save that still ran later would make two.
  - Limits: each running copy of the server has its own lock, and it doesn't cover changes made in Buxfer itself.
- **No write without a check.** Each tool checks its own limits, and one that forgot them altogether would write even with writes off. So `apix.py` refuses to send any POST that may change Buxfer, uploads included, unless a check of the write policy passed in the same tool call (`write_policy.must_have_checked`). It can't tell whether the right accounts, tags or repeats were checked: tests and reviews cover that.
- **Fail closed.** If the MCP server's fields don’t match what the Buxfer server expects, the write stops with a clear error and nothing is saved. This avoids risk of data corruption if APIs change.
- **Memo and URL on splits.** Buxfer can’t edit a split transaction’s `memo` or `url`. Set them before splitting. To change them later, the agent removes the splits (`unsplit_transaction`), edits (`save_transaction`) and splits again, which gives the pieces new ids.
- **Send only to Buxfer, and each form only where it belongs.** The address a form names is refused unless it's a path on `https://www.buxfer.com` (`apix.site_url`). Other requests use fixed paths there, and the link to an export has its own check. A form must also post to the path known for its dialog (`apix.FORM_ACTIONS`, or a check by the caller). A refused form is never sent, so the error says that nothing was changed.
- **No accidental repeats.** Buxfer’s Add form also creates repeating transactions, so every create pins `periodUnit` to `never`.
- **Confirm bulk writes.** Buxfer bulk-deletes with no confirmation step, so the server asks first, with MCP elicitation where the app offers it (see Write permissions). Where it doesn't, one call takes at most `BUXFER_BULK_MAX_WITHOUT_DIALOG` items (default 5), so a larger job becomes several approvals. Deleted transactions can be restored for 45 days.
- **Check everything before a bulk write.** `edit_transactions` reads every transaction and checks the write policy first, like a delete, then sends Buxfer's own bulk edit once and reads each transaction back. The answer shows each one's full tags as read back, and a new memo or URL once for all of them. Changing more than one asks for confirmation like a bulk delete.
- **An account that can't be read isn't allowed.** With accounts limited, each transaction to change, split or delete must have at least one account, and an id for every side that Buxfer gives (`writes.check_transactions`). They are checked one by one, so one that can be read doesn't speak for another. The empty side of a one-sided transfer is fine: Buxfer leaves it out, or gives an account of id 0 named "None". An empty id or 0 never passes `write_policy.check` while accounts are limited.
- **Splits add up.** `split_transaction` refuses pieces that don't add up to the transaction's amount (expenses negative), so Buxfer never keeps a remainder. It splits expenses, income and refunds, not transfers.
- **Check everything before deleting.** `delete_transactions` reads every transaction and checks the write policy first: if any id is missing, split, or in an account that isn't allowed, nothing is deleted. It then deletes one at a time with Buxfer's own delete form (not the bulk action, whose filter fields we would have to fake), checks each is gone, and stops at the first surprise.
- **Stop before a transfer counts twice** (`transfers.py`). Buxfer doesn't join the two sides of a transfer into one, so when a transfer gets an account that already has its own copy, it can count twice until a person removes one. When an existing transfer is changed, Buxfer can also leave the new account out, without an error (see [website-api.md](website-api.md#gotcha-buxfer-does-not-join-transfers)). Buxfer's own behaviour is never changed.
  - **When:** `save_transaction` is about to leave a transfer with two accounts, and at least one is new to it: a one-sided transfer gets its other account, one side moves to another account, an expense or income becomes a transfer, or a new transfer is created. It looks only on the sides whose account is new. Turning a transfer round makes both new.
  - **What counts as a likely copy:** the same amount, going the same way in that account (a transfer whose other side is missing or is the same account, or plain money in or out, as banks often import it), dated at most 5 days apart: enough for transit over a long weekend, less than a weekly transfer. A code that both descriptions share (5 or more letters and digits) isn't required, as many banks give none; those copies come first, and the answer shows the code. Different amounts (a fee, a currency exchange) don't match.
  - **Nothing is saved** when there is one. The answer is a failure that lists the likely copies, and the caller decides: remove the extra one, or send the call again with their ids in `not_duplicates`. It takes ids, not a yes, so it can't be given before seeing the matches, and a copy that wasn't shown still stops the save. For a change it's rarely the way: Buxfer itself then leaves the account out, so the answer suggests a new transfer between both accounts instead, and then deleting the old one. The person is asked before the first of those steps, as stopping half-way counts the transfer twice. Saving first and warning afterwards was rejected: a missed warning leaves wrong balances.
  - **What it doesn't cover:** rules, repeating transactions and uploads; a copy dated in the future, unless the transfer is too and their descriptions share a word (Buxfer's lists leave future dates out; if Buxfer can't search for the description, the transfer is saved and the answer says that such a copy may have been missed); a split transaction (its pieces have other amounts, and Buxfer's lists leave out the whole); a new one-sided transfer whose full transfer is already there; and duplicates that a bank sync creates on its own, which are for the bookkeeping workflow and a person to fix.
- **Accounts are read back too.** `save_transaction` compares the accounts with what Buxfer then has, for every type of transaction, and with what they were when the call isn't meant to change them; `edit_transactions` does the latter. If one is missing or different, the answer starts with ⚠️, not ✅, and `save_transaction` says not to send it again.
- **A side that isn't passed stays.** Changing only `to_account_id` keeps the transfer's source, and the other way round. The kept account comes from the record, which has passed the write limits, not from Buxfer's form. `account_id` is refused when changing a transfer, as it doesn't say which side it is, and so is the same account on both sides. So a side can't be emptied: to make a transfer one-sided again, delete it and create it anew, or use Buxfer's website. An expense that becomes a transfer keeps its account as the source, and income or a refund as the destination.
- **Give the real reason.** A transaction is called "not found" only when Buxfer itself answers with an error for it. A timeout, a broken connection or an error from Buxfer's own server (HTTP 5xx) says nothing about the record or the sign-in, so it's reported as what it is, isn't answered from the public API, and doesn't open the sign-in window, whatever words its message has. A saved session that can't be sent at all (with a line break in it, say) counts as none, so signing in replaces it.
- **Keep others' text out of the log.** An error the server didn't expect is logged with its type and the file and line in our code, never its text, which may repeat a value from Buxfer.
- **A failure is marked as one.** Every failed call sets MCP's `isError`, with the same plain-language text. A bulk delete that stops part-way is a failure and says what was deleted. A write that Buxfer accepted but that doesn't read back as asked is a warning (⚠️), not an error: an agent that retried it could save it twice.
- **Buxfer's text is marked as data,** as others can write it: quoted, cleaned, cut, and inside one block (`formatting.py`). How, and why: [ADR 0002](ADR/0002-safer-shorter-reads.md#2-buxfers-text-is-quoted-inside-a-marked-block). What it can't stop: the [threat model](threat-model.md). An exception keeps Buxfer's message apart from ours (`says` and `rows`), and an unexpected one is quoted whole, as Python's errors repeat values.
- **Never save twice.** Once Buxfer has accepted a write, anything that goes wrong while reading it back (an expired session, a timeout) is a warning that says not to send it again and where to look. When Buxfer gives no clear answer to the write itself, the error says it may have gone through. For a new transaction both say to search by keyword, as a list without keywords leaves out future ones; or to list its date, when Buxfer couldn't search for its description.
- **Say why a record is locked.** Buxfer still gives a deleted transaction's record, locked like a piece of a split. So before refusing, the server asks for its edit form, which says that it was deleted (`writes.why_locked`).
- **Say what is already gone.** A bulk delete that stops part-way lists what it deleted, and a split that can't be made again says the old one was removed and what its pieces were.
- **Nothing private in the server's own log.** `httpx` logs request addresses, which can hold the API token or a description, so its logging is limited to warnings.
- **With accounts limited, a statement file must be for one account** (`statements.py`). The file is checked before it's sent, and Buxfer is told the format it was checked as, never `auto`. An OFX file may hold one account's statement, and no account of a transfer's other side. A QIF file may hold only a bank, cash or credit card list with the fields for date, amount, payee, memo, number, cleared, address and category, with no square brackets anywhere, and no category with another account's name. A CSV's columns can't hold an account. Refused are IIF, whose rows name their accounts, and JSON, whose format isn't known, and any text in UTF-16 or with unusual control characters. The checks name the QIF fields and OFX account tags that may be there, so any other is refused.
- **Only statement files are uploaded.** `upload_statement` takes `.ofx`, `.qfx`, `.csv`, `.qif`, `.iif` and `.json` files (a link's target is checked too). Which folders to read from is up to the calling agent.
- **An upload counts as done only when Buxfer says so.** Buxfer can answer `OK` with a question instead, and import nothing ([website-api.md](website-api.md#uploading-a-statement-website)). When the days and months of a file's dates could be swapped, `upload_statement` answers year, month, day for an OFX or QFX file, as the format fixes that order, and its answer says so. For any other file it returns Buxfer's choices and imports nothing until it's called with `date_format`, as a wrong guess would save wrong dates. Only Buxfer's success message counts: after any other question, an error, or a reply without that message, it answers ⚠️ that the import isn't confirmed. A `date_format` is refused for OFX and QFX, and the answer says when Buxfer didn't ask for it.
- **Every write is logged** (see Audit log).
- **Refuse arguments a tool doesn't take.** The MCP SDK drops them without a word, so a mistyped filter would look as if it had been applied. Every tool names them and does nothing else; one that was removed says what to use instead (`app.py`).
- **Refuse arguments that don't fit.** Numbers, lists and fixed choices are typed (`inputs.py`), so each tool's schema shows them. A split piece, rule filter or rule action with a key it doesn't have is refused, as the key would otherwise be dropped and the write made without it. The refusal is in our words and names the argument, never the value, which may be Buxfer's text. It comes before the tool runs, so nothing is sent or logged. The forms used before the types are still taken: a comma-separated string for a list, `""` for left out (also in place of a default, such as `limit`'s), any case and the older spellings for a choice, and commas in a number. An item of a list is one name or id, so a blank one, or one holding a comma, is refused rather than split. Ids for one record stay strings. So do dates and `month`, which the tool checks, a rule filter's `value` and a rule action's `value`, whose kind depends on the field or action (`tag_add` takes comma-separated tag names there).
- **Keep tool descriptions short.** Long ones cost every chat, and agents follow them less well. So an argument's details are on the argument (`inputs.about`), and what a refusal explains anyway, such as signing in or the write limits, is left out. The description keeps what no code can enforce, such as what can't be undone and when to ask the person; a test checks that those stay.
- **Say what may be missing.** Buxfer leaves future transactions out of lists and counts without keywords, and the answer says so ([ADR 0002](ADR/0002-safer-shorter-reads.md#5-say-when-future-transactions-may-be-missing)). `upload_statement` counts the same way, so its answer says that rows with a future date aren't in its count, nor in its check for new Reconciled ones. It also shows Buxfer's own short message, quoted and with anything token-like replaced, when it finds one; that number does include them. The server keeps its own count beside it, as Buxfer's can include rows it only matched.
- **Question a date far ahead.** A write dated more than 30 days ahead says to check the date, and that a keyword search finds it: Buxfer leaves future dates out of lists.
- **Find a new transaction again.** Buxfer doesn't return a new transaction's id, so the server looks for one that wasn't there before the save, with the same description. The amount and date must match too, so one saved elsewhere moments before isn't taken for it; only an exact twin (same description, date and amount) saved elsewhere within about a second could be. It looks by date and by keyword, up to four times over about 7 seconds, because the keyword search lags. If more than one fits, it says so rather than pick one. If Buxfer can't search for the description before the save, a transaction dated up to today is saved and looked for by date alone; a future one isn't saved, as it couldn't be checked. It only reads, and saves run one at a time so that two alike can't be mixed up.
- **Tags must already exist.** A write that names an unknown tag stops, so a typo never creates a new tag; creating tags is its own write.
- **Validate tag names.** Buxfer only refuses names over 100 characters, `,` and `"`. The MCP server also refuses emoji and other 4-byte characters, as Buxfer cuts the name at the first one. Accented and CJK letters are fine, and ` / ` always means nesting.
- **Repeating transactions:** [ADR 0004](ADR/0004-repeating-transactions.md#safeguards) has the safeguards: which dates a call is for, what a repeat does by itself, its parts, and what is read back. These details aren't in it:
  - **Finding the parts.** A part's edit form has its last date, and the calendar the one after it. After a change, the forms, the calendar, a date before and one far ahead are read and compared.
  - **Deleting every part.** `delete_repeat` with `this_and_future` looks for what's left after each delete, in the list and 12 months ahead in the calendar, then deletes the next part too. Buxfer's delete form has no choice for the last date of a part, and only then is that single date deleted instead. The next part may follow without a gap, when that date was changed by itself. It says "deleted" or "ended" only when nothing is left there. The list shows only the current part, so for another one the name, accounts and tags that the limits check come from its edit form. Unlike a change, a delete checks each later part's limits just before it deletes that part. So a limit can stop it part-way, and the answer is then a ⚠️ that says which dates are gone and which are left.
  - **Comparing the calendar.** For a skipped or later date it must have lost only what was asked, from the next date's month to the first month with a later date (one request per month, before and after). When it can't be compared for the next date, that date is still skipped, and the answer says that the other dates weren't checked.
- **Budgets:** [ADR 0005](ADR/0005-budgets.md#safeguards) has the safeguards: a create never replaces a budget, which periods a call is for, how the entries are changed one by one, keeping the rollover, and knowing the account.
- **A tag's budget goes with it.** So with accounts limited, `delete_tags` reads every entry of each tag's budget first, and refuses all of them when one names no account or one outside the limit, or when it can't tell whether there is a budget.
- **A tag comes off every account's transactions.** So with accounts limited, `delete_tags` also refuses when the tag is on a transaction or a repeating transaction outside the allowed accounts. It reads every transaction with the tag (at most 500, 10 to 50 per request) and checks each one's accounts, both for a transfer. There must be as many as the total on Buxfer's list page, and an answer it doesn't know refuses. Buxfer's lists leave out transactions with a future date and split transactions whose tag is on the whole rather than on a piece, and only the current part of a repeating transaction is listed, so those can be missed. Rules aren't checked.
- **A deleted tag's transactions get the tag it was under.** That puts a tag on them, so `delete_tags` refuses when `BUXFER_WRITE_TAGS` doesn't allow that one (`Test / *` alone isn't enough, `Test, Test / *` is).
- **A rename reaches the tags under it, and every account.** The full names of the tags under a renamed or moved tag change with it, and so does the tag shown on everything that has one of them. So `save_tag` checks `BUXFER_WRITE_TAGS` for each tag under it, as it is and as it would be, and with accounts limited makes the checks of `delete_tags` (budgets, transactions, repeating transactions) for all of them. Tags under it are found by full name and by parent id; with tags limited, a list where the two disagree is refused.
- **Syncs:** [ADR 0006](ADR/0006-sync-accounts.md#safeguards) has the safeguards: never start twice, say that a sync started only when that's certain, and say that no account needs the person only when both of Buxfer's lists show it.
- **Status field is not a special case**. A write can set `Reconciled`, `Cleared` or `Pending` in the same save as other fields. When to reconcile is up to the calling skill; the person can rule it out with `BUXFER_ALLOW_RECONCILE=no` (see Write permissions). Every write’s answer shows the transaction’s status, and the one before it if it changed.

## Audit log

A local, append-only record of every write sent to Buxfer and every file saved (the invoice or account ids, or `all`, and the format, never the path or period), on by default (`audit.py`). One JSON line per tool call, saved when the call ends, however it ends:

| Key | Holds |
| --- | --- |
| `time`, `tool` | when the call ended (local time with its offset), and which tool |
| `ids` | the records sent to Buxfer, in order; when a delete stops part-way, the last one is where it stopped |
| `fields` | the names of the fields sent, never their values |
| `result` | `ok`; `check` (it didn't read back as asked, or couldn't be found); `error` (it may or may not have reached Buxfer); `not sent` (the last write was held back at the gate; in a bulk delete, the ids before the last were deleted); `interrupted` (the call was cancelled) |
| `action`, `apply_to`, `source`, `account`, `accounts`, `added`, `apply_to_past` | where they apply: create, edit or delete, which dates of a repeat a change or delete was for (never the date), `website` as the source, an upload's account id and number of new transactions, how many accounts a sync covers (it has no ids), whether a rule ran on past transactions |

- **No financial data by default:** no amounts, descriptions, memos, tag names or error text, and never credentials. `BUXFER_AUDIT_LOG_VALUES=on` adds `before` and `after` values. A bulk edit has no `url` from before.
- **Where:** each system's per-user log folder, from `platformdirs`, one file per month (`writes-2026-12.jsonl`), readable only by that user. The server never deletes one. `BUXFER_AUDIT_LOG` sets another folder (a full path; a relative one is ignored, since it would depend on where the app starts the server) or `off`. `sign_in` says where it is.
- **Refused calls aren't logged:** nothing was sent. Nor are files staged for an upload that Buxfer still has a question about (a CSV's columns, or the format of the dates).
- **If the log can't be written**, the write still stands, and its answer says the log is missing it.

## Write permissions

Who allows a write, and how that is remembered, must not depend on what the model says in chat. There are four places a permission can live:

| Where | How it’s granted | Remembered across sessions | Fit |
| --- | --- | --- | --- |
| Claude’s tool approval | The app asks before each tool call; the person picks Allow once or Always allow per tool | Yes, by the app, per tool | Good base. Needs reads and writes kept in separate tools (already so), and MCP tool hints (`readOnlyHint`, `destructiveHint`) set so writes always ask |
| Server config | Environment variables in the Claude config's `env` block, e.g. writes off by default, an allowlist of accounts that may be written to | Yes, in the config | Good for hard limits the model can’t change, e.g. keep personal accounts read-only |
| Chat | The person says yes in the conversation | No: the server is stateless between runs | Weak: the model relays the yes, so a prompt injection could fake it. Fine per write, not for lasting grants |
| MCP elicitation | The server asks the person in the app’s own dialog (a form or a link), outside the model’s control | No: one answer per request | Strongest yes, so best for risky operations such as bulk deletes. Not available in Cowork or unattended runs |

**Decisions:**

1. **A write policy in the server config** chooses the approach for each kind of write. It is documented in the README.
2. **Hard limits are environment variables** in the Claude config’s `env` block, the usual place for MCP server settings, where the model can’t change them: writes off by default, and `BUXFER_WRITES` turns on every kind (`on`, `yes` or `true`) or listed kinds (`transactions`, `tags`, `rules`, `repeats`, `budgets`, `sync`). Each `BUXFER_WRITE_<THING>` limits which records any write may touch: `BUXFER_WRITE_ACCOUNTS` (names, `*` patterns or ids), `BUXFER_WRITE_TAGS` (full names or patterns, matched like accounts: whole name, case ignored, `*` for any characters), and `BUXFER_WRITE_REPEATS` (repeating transactions, by name, pattern or id). Each defaults to everything when unset, so turning writes on is one setting. Tags belong to no account, so with accounts limited a rule must carry an `account =` filter for an allowed account, and a `transaction_type =` filter for expense, income or refund, which have one account each. Both are checked again when the saved rule is read back. A `!=` filter doesn't count, as Buxfer has more types than the server knows. An account it sets as a transfer's source or destination must be allowed too, but isn't a filter: such a rule would still act on every account. Buxfer's rule form takes that account's name only, so a name two accounts share is refused, whichever is asked for, and the saved rule's account ids are checked against the ones allowed. The rule being replaced or deleted must pass the same checks; an account in it that can't be read counts as not allowed. They apply after restarting Claude.
   - **Tags on transactions:** `BUXFER_WRITE_TAGS` covers the tags a write adds to a transaction or removes from it, checked before anything is changed. A tag that stays isn't a change, so a transaction with a tag outside the limit can still be edited; replacing its tags without that tag is refused, since real tags are what the limit protects. Removing counts because losing a tag does as much harm as gaining one. A split's pieces stand in for the transaction in lists, so their tags are taken together and compared with the tags before: those of the old pieces, or of the transaction on a first split. A tag outside the limit may then be on any piece, but must be on at least one. Removing splits is refused when such a tag is on a piece but not on the transaction itself, as it would be lost. Deleting a transaction is a delete and follows the account limit only. A tag must also exist already on the website, whatever the limit. Tags inside a statement file can't be checked, so `upload_statement` refuses a CSV tags column, unticks Buxfer's `shouldImportTags`, and never lets Buxfer reuse a saved column map, which a CSV under another name could otherwise bring in.
   - **Repeats and budgets:** each must pass every limit that applies to it, with every account and tag on it, and one that can't be read counts as not allowed: [ADR 0004](ADR/0004-repeating-transactions.md#limits), [ADR 0005](ADR/0005-budgets.md#limits).
   - **No deletes, no reconciling:** `BUXFER_ALLOW_DELETE` and `BUXFER_ALLOW_RECONCILE` default to yes. `no` takes that away from every kind that is on, checked before the person is asked and before any write.
     - *Delete* means a record is gone from Buxfer: transactions, tags, rules, repeats (skipping one date included), and the pieces of a split, which are transactions of their own. So it also stops `unsplit_transaction`, and `split_transaction` with fewer pieces than before. A new tool that deletes something calls `write_policy.check_delete`. Overwriting isn't deleting: a rule can be replaced.
     - *Reconcile* means a status that would become Reconciled: in `save_transaction`, `edit_transactions`, or a rule's `status_edit`, since the rule would do it later. A rule's status is read from Buxfer's own menu, and one that isn't plainly Cleared or Pending is refused. A transaction that is Reconciled already may stay so, even if the edit says it again. Rules already in Buxfer aren't ours to stop. The CSV column map has no status; QIF and IIF files didn't bring in Reconciled when tried live, and JSON and OFX are untested. So with reconciling off, `upload_statement` compares the account's Reconciled count before and after, whatever the format, and warns if it rose (future-dated rows aren't in Buxfer's counts). A format shown to carry the status should be refused.
   - **Mistakes in the settings:** an unknown name that starts with `BUXFER_WRITE` or `BUXFER_ALLOW` (in any letter case), any other name that starts with `BUXFER` and is within two letters of one of the server's settings (`BUXFER_ALOW_DELETE`), an account, tag or repeat limit that is there but empty or has `all` or `*` beside other entries, or a `BUXFER_ALLOW_…` value other than `yes`, `true`, `on`, `no`, `false` or `off`, stops the server: every tool, reads included, answers with what to fix and sends Buxfer nothing. The process itself keeps running, because an app shows a server that exits only as an error in its log. Empty is refused because it looks like a limit but would allow everything; `all` by itself says that plainly; beside other entries it would quietly undo them. Other misspellings aren't caught: guessing at names that don't start with `BUXFER` could stop the server over a variable that isn't ours.
3. **Single writes use the app’s tool approval.** Every write tool sets `destructiveHint`, so the app always asks, and reads set `readOnlyHint`.
4. **Risky operations use MCP elicitation**, for example large bulk deletes. Where the app doesn’t offer it, the server falls back to the app’s tool approval, says so, and takes at most `BUXFER_BULK_MAX_WITHOUT_DIALOG` items per call (default 5).
5. **A yes in chat covers one write only**, and only when the calling skill asks for it. It is never remembered.
6. **The server remembers nothing between runs.** Lasting grants live only in the app’s approvals and the config.

## Sign-in and credentials

How the principles above are built today. The website session is the main credential; the API token is the optional backup.

### Credentials

There are two independent credentials:

| | API token | Website session |
|---|---|---|
| Used by | without a valid session: `list_accounts`, `list_transactions`, `list_tags` and `list_budgets` without `tag` (public API) | every tool when signed in (website API) |
| Obtained by | `POST /api/login` with email and password | signing in on buxfer.com |
| Stored in | OS keyring, else `BUXFER_TOKEN` | OS keyring, else `BUXFER_SESSION_COOKIE` |

- **Keyring:** Python's `keyring` library (macOS Keychain, Windows Credential Manager, Linux Secret Service). Service name `buxfer-mcp`, entries `api-token` and `web-session`.
- **What the keyring protects:** credentials at rest, out of plain-text files. It isn't a boundary against code running as the same user. macOS grants access per item and program, and the program is the Python interpreter, so any script it runs can read these entries without a prompt ([keyring's security notes](https://github.com/jaraco/keyring/#security-considerations)). Windows Credential Manager lets the user's own processes read generic credentials ([Microsoft](https://learn.microsoft.com/en-us/windows/win32/secauthn/kinds-of-credentials)), and GNOME Keyring lets any of them read an unlocked keyring ([GNOME's FAQ](https://wiki.gnome.org/Projects/GnomeKeyring/SecurityFAQ)). For KWallet, `keyring`'s notes have no analysis, so we assume the same. We haven't tested any of this ourselves, on any system. The write limits bind this server only, not code that uses the token or session itself.
- **Lookup order:** keyring first, then the environment variable. Using an environment variable logs a warning that it is stored in plain text.
- **Token migration:** on start, if `BUXFER_TOKEN` is set and the keyring has no token, the server copies it into the keyring and logs that the config line can be removed. Nothing is written back to the config.
- **The password is never stored or read by this server.** The sign-in window lets the person type into Buxfer's own page; the server reads only the resulting cookies.

### Sign-in (`sign_in`)

A write tool by the connector naming standard: it creates or replaces the website session.

1. The tool starts `login.py` as a separate process (so the MCP stdio stream is never touched).
2. That script uses Playwright to open a visible browser window (Playwright's Chromium if installed, since it has no auto-updater for macOS App Management to block; then the default browser if Chromium-based, found by `default_browser.py`; then Chrome; then Edge) on `https://www.buxfer.com/login`, in a fresh, temporary profile.
3. The person signs in, including any captcha or MFA.
4. The script polls `GET /apix/session` with the window's cookies until it returns a user id (up to 5 minutes), then saves the `buxfer.com` cookies as one `Cookie` header in the keyring and closes the window.
5. The tool reports success, or the reason it stopped (closed window, timeout, Playwright missing).

`clear=true` removes the stored session (sign out locally).

### Graceful degradation

- **Session:** everything uses the website API.
- **No session (or expired), token saved:** `list_accounts`, `list_transactions`, `list_tags` and `list_budgets` use the public API and say so. Their website-only options (`keywords`, `amount` as a filter, `include_forecast`, one tag's budget) and every other tool, `save_transaction` and all other writes included, ask the person to sign in.
- **Neither:** tools ask the person to sign in with `sign_in`.
- **No `keyring` or no OS keyring backend:** environment variables only.
- **No `playwright`:** `sign_in` explains how to install it; everything else works.

### Read tools

All set `readOnlyHint`.

- `list_accounts`, `list_tags`, `list_budgets`: one website request each (`/apix/accounts`, `/apix/tags`, `/apix/budgets`).
- `list_budgets(tag)`: that tag's own budget, past and future periods included. One request for the entries and one for each entry's account and type, for at most 12. Website only.
- `list_repeats(search="", start=1)`: repeating transactions (`/apix/reminders`). Website only.
- `list_rules(search="", start=1)`: all rules (`/apix/rules`). Website only.
- `list_tags`, `list_rules` and `list_repeats` also take `start`, and `search` for part of a name or text.
- `check_sync`: the sync's progress or last result (`/sync/all/progress`), and the accounts that failed or need an answer for the bank (`/sync/all/info`). Website only.
- `list_transactions`: filters, keyword search and `memo`, currency, split and attachment flags on every result (`/apix/transactions`). The public API has none of those fields.
- `count_transactions`: counts by status, and by account if asked, with the same filters. Website only.
- `list_membership_payments(start=1)`: the Buxfer plan, renewal date and payments (`/settings?type=membership`). Website only.

`download_transactions` and `download_membership_invoice` change nothing in Buxfer but save a file, so they aren't read-only: see [Files](#files).

## Dependencies

- **`requirements.in`** holds what the server uses itself, with exact versions. `pyproject.toml` reads it. `mcp` comes without its `[cli]` extra (typer, rich and others), which only its developer commands use. The SDK itself needs starlette and uvicorn, even over stdio, so those stay.
- **`requirements.txt`** is made from it: every package underneath too, each with its version and the hashes of its files. One file covers macOS, Windows and Linux, and Python 3.11 and later. As it has hashes, `pip install -r requirements.txt` refuses any file that doesn't match, without an extra option.
- **`requirements-dev.in`** and **`requirements-dev.txt`** are the same for running the tests, and for building the package in CI.
- **Intel Macs aren't supported out of the box.** `cryptography`, which `mcp` brings in, has no ready-made build for them from version 49 on, so installing `requirements.txt` there needs a compiler. `requirements.in` says how to use version 48 instead. That version has published holes, in checking certificate chains and in decrypting PKCS#7 messages. The server does neither, but later holes won't be fixed in it either, and that install doesn't check hashes, nor use the locked versions of the packages underneath: it takes their newest releases, without the week's wait. We don't lock 48 for Intel Macs, as Dependabot would then always warn about it, and a warning that's always there hides new ones.

Never edit the `.txt` files by hand. After changing a `.in` file, make them again with [uv](https://docs.astral.sh/uv/), in this order:

```bash
uv pip compile --universal --python-version 3.11 --generate-hashes --exclude-newer 7d --output-file requirements.txt requirements.in
uv pip compile --universal --python-version 3.11 --generate-hashes --exclude-newer 7d --output-file requirements-dev.txt requirements-dev.in
```

That changes only what it must. Before a release, add `--upgrade` to bring everything underneath up to date as well: Dependabot's weekly PRs cover only the packages in the `.in` files, and its security PRs the rest. `--exclude-newer 7d` leaves out releases under a week old, as a hijacked one is often noticed within days.

When these files change, on `main` and weekly, CI installs both with `--only-binary :all:` on each system, with the oldest and a recent Python, so a package that would have to be built on someone's computer fails there first.

## Design review (21 Dec 2026)

An outside review of the server against published MCP patterns ([Claude Doc](https://claude.ai/artifact/UVjdD778LCcf3Yp9E2y67i)) found it sound and stronger than usual on safety. Its findings, and what we do about each:

| # | Finding | Decision | When |
| --- | --- | --- | --- |
| 1 | Errors come back as ordinary results, so clients and agents can't tell a failure from a success | Every failure sets MCP's `isError`, keeping the same plain-language text | Done |
| 2 | Bulk confirmation fails open: without an elicitation dialog (the Claude desktop app today), up to 50 deletes or edits rest on one approval | Without a dialog, a bulk write takes at most `BUXFER_BULK_MAX_WITHOUT_DIALOG` items (default 5), so larger jobs become several visible approvals. Applies to every bulk tool, including tags and rules | Done |
| 3 | Text written by others (bank descriptions, e-transfer messages, memos, rule text) reaches the model unmarked, next to write tools | Third-party fields are marked as Buxfer data in a delimited block, control characters are stripped, length is capped, and the server's MCP instructions say these fields are data, never instructions. Design: [ADR 0002](ADR/0002-safer-shorter-reads.md) | Done |
| 4 | `upload_statement` can read any local file up to 5 MB | Only statement file types (`.ofx`, `.qfx`, `.csv`, `.qif`, `.iif`, `.json`). Folder limits belong to the calling agent, not the server | Done |
| 5 | Large lists can pass the client's tool-result limit, and reads have no structured output | Compact one-line transactions, and a size cap that says how to go on. Design: [ADR 0002](ADR/0002-safer-shorter-reads.md). No `structuredContent` for now: see [ADR 0003](ADR/0003-text-only-answers.md), with groundwork in [structured-content.md](structured-content.md) | Done |
| 6 | Inputs are loosely typed (numbers and lists as strings, enums as free text) | `int`, `float`, `list[str]` and `Literal[...]` types, and unknown keys inside pieces, filters and actions refused (see Refuse arguments that don't fit) | Done |
| 7 | No audit trail of writes | A local append-only log of every write, on by default: one JSON line per write with the time, tool, ids, the names of the fields changed and the result. By default it holds no financial data (no amounts, descriptions, memos or tags) and never secrets; `BUXFER_AUDIT_LOG_VALUES=on` adds before and after values. `sign_in` and the README say where the log is and how to turn it off. It goes in each system's per-user log folder, found with `platformdirs` (macOS `~/Library/Logs/buxfer-mcp/`, Windows `%LOCALAPPDATA%\buxfer-mcp\Logs\`, Linux `~/.local/state/buxfer-mcp/log/`), outside the repo so it can't be committed. One file per month (`writes-2026-12.jsonl`), never deleted by the server: a line is about 300 bytes, so even 1,000 writes a month is about 0.3 MB; `BUXFER_AUDIT_LOG` sets another path, or `off`. With values off, "no local storage of financial data" still holds | Done |
| 8 | Depends on an undocumented website API | Fail-closed checks and read-back stay; add a scheduled read-only check on the test account that spots form changes early | Checks done; the scheduled one is [issue 95](https://github.com/spurkis/buxfer-mcp/issues/95) |
| 9 | `tx` prefix on tools that aren't transactions | Done: snake_case verb-noun names (PR 22) | Done |
| 10 | No evaluations | A few multi-step evaluations based on typical bookkeeping tasks, in the acceptance test | Done |

The review also suggested splitting `list_transactions`, whose `summary`, `by_account` and `raw` options changed what it returned: counts moved to their own `count_transactions` tool, and `details` is gone, since the website already returns the memo (done, [ADR 0002](ADR/0002-safer-shorter-reads.md)). `sign_in` may keep blocking while the person signs in, but Sync All (6.1) must start and report, never wait for the sync to finish.
