# Buxfer website API (`/apix`, `/w/...`)

Observed from 2026-12-17 on, from Buxfer's own web app while signed in: reads first, then writes on test accounts and test tags only (see [testing.md](testing.md), which also lists what is not yet tested). Buxfer doesn't document this API and can change it without notice. Treat everything here as "seen working", not as a contract.

## Two APIs

| | Public API | Website API |
|---|---|---|
| Base | `https://www.buxfer.com/api/<command>` | `https://www.buxfer.com/apix/<resource>` |
| Docs | [buxfer.com/help/api](https://www.buxfer.com/help/api) | none |
| Auth | `token` query parameter from `POST /api/login` | browser session cookie from `POST /apix/session` |
| Used by | not this server: older versions read from it when the website session had expired | the MCP server; Buxfer's web app; [buxfer-ts-client](https://github.com/nisan-tagar/buxfer-ts-client) `src/apix/` |
| Memo, currency, splits, attachments, rules | no | yes |

## Sign-in

- `POST /apix/session` with a JSON body `{"email": ..., "password": ...}`. A wrong password still returns HTTP 200, with `{"error": {...}}` in the body.
- On success the server sets a session cookie. It is **HttpOnly**, so page JavaScript can't read it; only the browser sends it. The other cookies you can see (`AWSALB*`) only pin the load balancer.
- `GET /apix/session` returns the signed-in user (`id`, `email`, `preferences`, `membership`, ...). Use it as the "am I signed in?" check.
- Every response carries `requireCaptcha`, and the session carries `requireMfa`. So a scripted password sign-in can be blocked by a captcha or MFA at any time. In the maintainer's use, a session lasts about six months, and neither a captcha nor two-factor sign-in has caused trouble.
- Sign-in with Google, Facebook or Apple (`/login/thirdparty?source=...`) gives the same session cookie, with no Buxfer password involved.

## Endpoints seen

All return JSON. Lists return `{items, numTotalItems, navStart, listSize, ...}`.

| Path | Returns | Notes |
|---|---|---|
| `GET /apix/session` | current user | see above |
| `GET /apix/transactions?navStart=1` | transaction list | each item adds `memo`, `currency`, `isSplit`, `canSplit`, `amounts {total, spent}`, `amountType`, `hasAttachment`, `fromAccount` (full account object) to the public fields. An expense, income or refund has `account` only; a transfer has `fromAccount` and `toAccount` instead, and a one-sided one has only the side it has, with no key for the other. The first page (`navStart=1`) holds 10 items, a later one (`navStart=11`) up to 50, so go on from the number of items that came. `listSize` is ignored, and `numTotalItems` is the count on that page, not the total. `accountId` filters. **Future transactions are left out unless the query has `keywords`**, with a date range that reaches them or with no dates, and `/a/transactions` leaves them out of its total too: seen at 1, 7, 14, 21, 28, 29, 30 and 60 days ahead (22 and 24 Dec 2026; the total and a list without dates at 1 day only). The forecast setting doesn't bring them back. A query with `keywords` returns them. The list has no `url`; the edit form (below) does. |
| `GET /apix/transaction?id=<id>` | one transaction | same fields as a list item, plus `account` and `sharers`. `/apix/transaction/<id>` returns HTTP 400. |
| `GET /apix/rules?navStart=1` | all rules (several hundred came back in one page) | each `{id, data: {filters[], actions[]}}`. Filter: `{filter, matchType, value, valueForDisplay}`, e.g. `description`/`phrase`, `account`/`equal` (value is the account id). Action: `{action, value, valueForDisplay}`, e.g. `tag_add` with a list of `{id, name, relativeName, parentId}` tags. |
| `GET /apix/accounts?navStart=1` | accounts | adds `type`, `typeName`, `sectionName`, `bank`, `currency` (via ts-client), `balanceInDefaultCurrency`. |

Web pages such as `/a/transactions` and `/transaction/details` return HTML fragments for the old UI, not JSON. The server reads only the total from `/a/transactions` (see [The list page's own request](#the-list-pages-own-request-website)).

## What this means for the fields we want

- **Memo:** `memo` on each transaction (free text). Useful for links to receipts. `url` is a separate field: the add and edit forms take it, but `/apix/transactions` doesn't return it, so it is read from the edit form (`GET /transaction/edit?id=<id>&__mode=async`).
- **URL / attachment:** `hasAttachment` is a boolean only. Attachment endpoints aren't captured yet.
- **Currency:** `currency` on each transaction (null means the account's default) and on each account.
- **Splits** (checked on one bill split across two tags): each piece is its own transaction with its own id, amount and tag, and `canEdit`/`canSplit` false. The public API returns the pieces, but not the parent. The parent (the bank line, which holds the memo) returned an error from `/apix/transaction?id=`; the web app reads it from the old HTML fragment `/transaction/details?id=<id>&__mode=async`. In the lists, nothing links a piece to its parent, but the split form of a piece is its parent's (below).
- **Rules:** fully readable, as above.
- **Writes** are below: transactions (add, edit, delete, split, upload), tags, rules, repeating transactions, budgets and syncs.

## Adding a transaction (website)

1. `GET /transaction/add?amountType=paid&accountId=<id>&__mode=async` returns JSON `{html, script, status, mesg, sysError, authToken}`; `html` holds a form that posts to `/w/transaction/add`.
2. `POST /w/transaction/add?__mode=async`, form-encoded, with the session cookie, `x-requested-with: XMLHttpRequest` and `__authToken` set to that `authToken`. Without `__mode=async` and that header, Buxfer answers with a generic "Sorry, an error was encountered" HTML page.
3. The answer is always HTTP 200 JSON: `status=OK` on success (its `html` is the dashboard, and the new id is not returned, so read it back), or `status=ERROR` with a readable `mesg`.

Fields: `transType` (`3` expense, `4` income, `6` transfer, which is the form's default, `9` refund), `description`, `amount`, `date` (display format such as `15 Jun 2025`), `tagNames` (comma-separated full names such as `Parent / Child`), `memo`, `url`, `status` (`0` Cleared, `1` Pending, `2` Reconciled), `accountId`, `fromAccountId`, `toAccountId`. The form also carries investment and IOU fields, and a repeat setting (`periodUnit`, `periodSize`, `customPeriodUnit`, `stopDate`, `copyTransaction`): **any `periodUnit` other than `never` creates a repeating transaction**, so a write tool must pin it.

Measured limits (Buxfer doesn't publish them):

- `memo`: at most 1,000 characters ("Memo can't be longer than 1000 characters."). Line breaks read back as `\n`, and double quotes and angle brackets come back unchanged (tested 2026-12-24).
- `description`: 5,000 characters saved whole; blank is accepted.
- `date`: nothing before 1980 ("Sorry, you can not enter a date prior to 1980."); year 10000 is refused; future dates save (year 3000 too), but a list leaves them out unless the query has `keywords`.
- `amount`: negative is refused ("Please enter a positive non-zero amount"), but 0 is accepted; 999,999,999,999,999 saved.
- Transfers: with both accounts, one transaction shows in both. With only a source or only a destination, Buxfer saves a one-sided transfer (the edit form then has `0` for the empty side). With neither: "Accounts entered for the transfer are identical".

## The list page's own request (website)

The web app's account and transaction pages don't use `/apix`. They make one request, `GET /a/transactions?...&__mode=async` (with `x-requested-with`), which returns `{html, status, authToken, ...}`: the list rendered as HTML, about 10 KB per row (`tr.transactionRow[data-tid]`).

- Rows per request follow the person's **Per Page** setting (10, 25, 50 or 100), which the links under the list change through `/transactions/next?listSize=`. `listSize` on `/a/transactions` itself is ignored.
- The pager line `1 - 100 of 4,929` gives the **total** for the filters, which `/apix` doesn't.
- Filters as `/apix/transactions`: `accountId` (here also comma-separated ids, for several accounts, which `/apix/transactions` refuses with HTTP 400; a transfer between two of them counts once), `status`, `startDate`/`endDate`, `tagId`, `transactionType`, `keywords` with `keywords-matchType`, `amount` with `amount-matchType`, and `navStart`. An unknown parameter such as `accountIds` is ignored, so the list falls back to every account. `enableForecast=false` leaves the forecast out.
- The server reads only the total from it (for `count_transactions`); scraping rows would break whenever the page's layout changes.

## Editing, deleting and splitting a transaction (website)

- **Edit** has no route of its own. `GET /transaction/edit?id=<id>&__mode=async` returns the add form filled in, plus `parentTid=<id>`; posting it to `/w/transaction/add?__mode=async` changes that transaction in place (same id). `/w/transaction/edit` is a 404. Every field above can be changed, including `memo`, `url`, `status` (all three values), the account, and the type (changing expense to income moves the account from `fromAccountId` to `toAccountId`).
- **Delete:** `GET /transaction/delete?id=<id>&__mode=async` is a confirm dialog ("Deleted transactions can be restored within 45 days"); its form posts `id`, `tid` and `__authToken` to `/w/transaction/delete?__mode=async`. Afterwards the edit form answers "This transaction can not be edited because it has been deleted.", while `/apix/transaction` still gives the record, with `canEdit` and `canDelete` false, `isSplit` false and `canSplit` true (live 2026-12-27).
- **Split:** `GET /transaction/split?tid=<id>&__mode=async` (note `tid`; `id` gives the generic error) returns a form for `/w/transaction/split` with `tid` and rows of `transaction-N-amount`, `desc-N`, `tags-N`, `date-N`, `transaction-N-type`. Each piece becomes a new transaction with `canEdit=false`, and the parent drops out of `/apix/transactions`. A piece can't be deleted on its own ("This transaction is part of a split. To continue, you need to edit the split transaction."). The split dialog offers **Remove Splits** (`/split/remove?tid=<id>`, confirm, then `POST /w/split/remove` with `tid`) and **Delete Transaction** (`/split/delete?tid=<id>`, not yet tried).
- **The split form** has the transaction's own row (`transactionDate`, `transaction-type`, `transaction-amount`, `description`, `tags`) and 50 piece rows (`date-N`, `transaction-N-type`, `transaction-N-amount`, `desc-N`, `tags-N`); blank rows are ignored. Piece types are `3:-` expense, `4:+` income, `9:+` refund, `6:-`/`6:+` transfer out/in. A split transaction's form comes back with its pieces filled in, each with its own id in `parentTid-N` (despite the name) and its status in `status-N`; posting a row with `parentTid-N` changes that piece in place. A blank row that holds a `parentTid-N` is ignored, not deleted (tested 2026-12-20: the split then held more than its total), and the form has no per-row remove, so dropping pieces means Remove Splits, then a new split. Asking for the split form, or the edit form, of a piece returns its split transaction's form (`tid` = the split transaction). Pieces in `/apix/transactions` carry no link to their split transaction, and have `canEdit`, `canDelete` and `canSplit` false. Dates show without the year in the current year.
- **Remove Splits:** `GET /split/remove?tid=` is a confirm form with only `tid`, posted to `/w/split/remove`.
- **Details** (`/transaction/details?id=`) holds inline forms, e.g. `/w/transaction/memo?tid=&inline=true`; untried on a split transaction.
- **Memo and URL on a split transaction:** while split, the edit form shows only the split, so `memo` and `url` can't be changed. Remove Splits deletes the pieces and brings the original back (same id, editable); after editing `memo`/`url` and splitting again, both survive, and `/transaction/details?id=<id>&__mode=async` shows them on the split original. So a write tool can change them with remove, edit, re-split, but it must re-create the pieces (new ids) exactly.

## Bulk edit and delete (website)

Both are the transaction list's check boxes and action buttons, and both post to `/w/transaction/bulk/action?__mode=async` with `bulkSelectedTids` (comma-separated ids), `actionName`, `filterParams` (the list's filter as JSON), `numTotalTransactions`, `hasSelectedAllInView=false`, `isReconcileMode=false`, `target` and `__authToken`.

- **The Edit dialog** is itself a POST to the same route, with `actionName=edit`, `select-all=off`, a non-blank `target` (blank gives Buxfer's generic error) and the selection but no `hasProvidedEditInputs`; the answer's form holds the fields below (plus IOU fields, left blank). `/transaction/bulk/...` GET routes are 404s. **With only one id the answer is a different form**, without `tagsToAdd`, `bulkSelectedTids` and the rest (tested 2026-12-21), so `edit_transactions` uses that transaction's own edit form instead.
- **Edit** (`actionName=edit`, `hasProvidedEditInputs=true`): the same fields as the add form, blank meaning "no change", plus `tagsToAdd` and `tagsToRemove` instead of `tagNames`. Only the fields given change; for example a `memo` and `tagsToAdd` left each transaction's description, amount, date and other tags alone.
- **Delete** (`actionName=delete`): **no confirmation step**; the selected transactions are deleted at once (restorable like single deletes).

## Tags (website)

- `/apix/tags` returns every tag in one page (`navStart` is ignored). Each has `id`, `name` (full path), `relativeName` and `parentId`.
- Add: `GET /tag/add?__mode=async`, then `POST /w/tag/add?__mode=async` with `name`, `parentTagName` and `__authToken`.
- Names: at most 100 characters (the part under the parent; "Tag name can not be longer than 100 characters"). A comma or a double quote is refused with a clear message. Other ASCII punctuation, including `\`, is accepted.
- **A slash is accepted inside a name**: `A/B` or even `A / B` becomes one tag, not a nested pair, although `tagNames` on a transaction reads ` / ` as nesting. A write tool should refuse `/` in a name.
- **Emoji cut the name**: the name is stored only up to the first 4-byte character (emoji), so everything after it is lost; accented and CJK characters are kept. A write tool should refuse such characters rather than let the name be cut.
- Edit: `GET /tag/edit?id=` returns a form with `id`, `newName` (the part under the parent) and `parentTagName`; `POST /w/tag/edit?__mode=async` renames it. Changing `parentTagName` moves it (sent, not yet checked). The tags under a renamed tag get the new name in their full names and keep their ids, and transactions show it (seen 2026-12-27).
- Delete: `GET /tag/delete?id=` (confirm), then `POST /w/tag/delete?__mode=async` with `id`. Buxfer warns that this also removes the tag from its transactions and **deletes the tag's budgets**. **A tag under another one is replaced by that one** on its transactions, transfers, split transactions and their pieces; a repeating transaction just loses it (seen 2026-12-26; what happens to rules wasn't tried).
- Both replies are a whole page, not a status; read `/apix/tags` afterwards to check.

## Searching transactions (website)

The search box and the advanced search both load the transaction list, and `/apix/transactions` takes the same parameters:

- `keywords` searches `description` and `memo`, ignoring case. `keywords-matchType` is `contains_text` (any word matches, the default), `phrase`, `exact_match` (the whole field), `starts_with` (behaves like a word prefix) or `regexp` (a `*` wildcard per word). `*` alone finds nothing, not even past transactions, so it can't stand for "all" (tested 2026-12-24).
- Filters: `accountId` (one id: several give HTTP 400), `tagId` (or `tags`), `transactionType` (3 expense, 4 income, ...), `status` (0 cleared, 1 pending), `startDate` and `endDate` (`YYYY-MM-DD`), and `amount` with `amount-matchType` (`equal`, `gt`, `gte`, `lt`, `lte`, on the absolute amount).
- A keyword search also returns future transactions; without `keywords` they are left out, with or without a date range. To find one after saving it, send its date and its description as `keywords`.
- **The keyword search lags a save by up to about a second:** of five new rows, one was found at once and all five after 0.8 s (22 Dec 2026). Accents, `&` and double spaces in a description are kept and found.
- `tagId=0` returns untagged transactions. `status` also takes `reconciled` (or `2`).
- The page size can't be chosen (10 on the first page, up to 50 on later ones): `listSize`, `pageSize`, `numItems`, `limit`, `count`, `perPage` and `rows` are all ignored (2026-12-19).
- **Unknown parameters are ignored, not refused** (for example `tagName`): the request returns the unfiltered list. A tool must check its own parameter names.

## Uploading a statement (website)

- Step 1: `POST /w/upload/file` (multipart: `idPrefix`, `inputName=uploadId`, `shouldAutoSubmit=false`, `allowMultiple=false`, `fileName[]`, `__authToken` from `GET /upload/file`). The reply is a script, `window.top.FileUploader.finishUpload({"uploadId":<number>,"idPrefix":...,"inputName":"uploadId",...})`: the `uploadId` is a bare number. The website then calls `GET /upload/file/info` with those options, which answers with the file's name and a hidden `uploadId` input for the Upload dialog (checked live 2026-12-21). Staging alone imports nothing.
- Step 2: `POST /w/upload?__mode=async` with `accountId`, `uploadType` (`auto`, `csv`, `qif`, `iif`, `ofx`, `json`), `uploadId`, `taskId`, `shouldUsePreviousFieldMap`, `autodetectEncoding`, `shouldImportTags`, `shouldCreateReminder` and `__authToken`. The reply says how many new transactions were downloaded. After an OFX upload its `mesg` is empty, and the sentence ("Statement has been uploaded successfully. 3 new transactions downloaded.") is bare text in `html`, in a `<div class="UIPageStatus success async" controller="UIPageStatusController">` (live 2026-12-25). A file with nothing new gives the same div with "No new transactions downloaded." The server shows `mesg` when it has text and otherwise that div's text alone, as Buxfer text. It shows none if the div holds more than text and a few inline tags, has an address or is long, or if the reply also shows an error or warning (the `error` and `warning` class names are a guess). It hasn't seen the reply for a warning, an error or 1 new transaction, or for the other file types. Buxfer's number includes future-dated rows, which the server's own count can't see, and it can count matched rows as new (below).
- **The Upload dialog defaults to a live account**, so a tool must always send `accountId`. `GET /upload?accountId=` gives the dialog with that account, `uploadType=auto` and the options as check boxes: `shouldUsePreviousFieldMap`, `autodetectEncoding` and `shouldImportTags` on, `shouldCreateReminder` off (plus repeat fields `startDate`, `periodUnit`, `periodSize`). The file part is an iframe, `GET /upload/file?idPrefix=&allowMultiple=false&shouldAutoSubmit=false&inputName=uploadId`, a plain HTML page whose multipart form carries its own `__authToken`.
- OFX imports in one step, keeping `MEMO`, unless its dates are ambiguous (next). Rows already in the account were matched rather than duplicated (even when the reply counted them as new), and a repeated `FITID` is skipped.
- **Dates that can be read two ways:** when every date in an OFX or QIF file could have its day and month swapped (`20261005`), the reply to step 2 is a form that asks for the format, and nothing is imported. It looks like a success: `status` is `OK` and `mesg` is empty. The form posts to `/w/upload` with `dateFormat` (`0`, not set), `taskId`, `accountId`, `uploadType` and `uploadId`, and no `field-N`. The choices were `YYYY/MM/DD` and `YYYY/DD/MM` for OFX, and `MM/DD/YYYY` and `DD/MM/YYYY` for QIF. Posting it back with a choice and the reply's `authToken` imports the file, with the right dates. One date that can only be read one way (`20261021`) settles the others, and Buxfer doesn't ask. Uploading the file again asks again, then adds nothing (live 2026-12-28, OFX and QIF; IIF and JSON weren't tried).
- **A finished upload** always had the success div, also when nothing was new, and its `html` holds a form too, one that searches transactions (`/transactions` or `/account`). So another form for `/w/upload`, or no success text, means that the import isn't confirmed (OFX, QIF and CSV, live 2026-12-28).
- CSV first returns a column map (only when `shouldUsePreviousFieldMap` is off; with it on, Buxfer reuses a saved map and may import nothing). Its controls are Buxfer's own dropdowns, `<div name="…" class="UIDropdown">` with a hidden input and `div.dropdownOption` choices, not `<select>`. `dateFormat` starts at `0` (not set) and must be one of the patterns, for example `YYYY/MM/DD` or `MM/DD/YYYY`; `delimiter`, and `field-N` per column (1 date, 2 description, 3 amount, 5 debit, 6 credit, 4 tags, 7 balance, 8 type, 9 memo, -1 ignore). Posting the map with the same `uploadId` imports it. There is no column for status or account. Tags are imported when `shouldImportTags` is on.
- `shouldImportTags`, tried live 2026-12-24 with QIF only: a category (`L` line) that matches an existing tag is imported as that tag when the option is on, and dropped when it's left out. The server leaves it out when `BUXFER_WRITE_TAGS` is set. IIF, JSON and OFX files with tags weren't tried.
- **Buxfer's own count can be too high:** a QIF file with 65 rows added 64, while its message said 65 (live 2026-12-26). It probably matched one row to a transaction that was already there, with the same amount and the next day's date (not confirmed). The server's own count, from before and after, was right.
- **Status in a file,** tried live 2026-12-24: nothing came in as Reconciled. QIF rows are Cleared whether they have a `CX` line, a `CR` line or no `C` line, and a `CX` row that matches a Cleared transaction leaves it Cleared. IIF rows are Cleared with `CLEAR` = `Y`, `R`, `X` or `Reconciled`, and Pending with `N`. A JSON file with a `status` field wasn't recognised, so JSON is still unknown. OFX rows without a status are Cleared, future-dated ones included (live 2026-12-25); an OFX file that tries to carry one wasn't tried. CSV has no status column.
- **An OFX file's `ACCTID` was ignored** when it held another account's Buxfer id: the row went to `accountId`. Not tried with the bank's number of a linked account (live 2026-12-27).
- **A CSV row of type Transfer** comes in as a one-sided transfer, without another account. One with a negative amount came in as money into the account, both times it was tried, so `upload_statement` warns when a file with a type column has the word "transfer" (live 2026-12-27). A positive amount wasn't tried.
- With `BUXFER_WRITE_ACCOUNTS` set, the server checks what a file holds before it's staged, and sends the format it checked as `uploadType` ([design.md](design.md#safeguards-for-destructive-actions)).
- Buxfer's own rules run on imported rows, so they can tag them ([when rules run](#rules-website)).

## Rules (website)

- Read: `/apix/rules` returns every rule in one page. Each has `id` and `data` with `filters` (`filter`, `matchType`, `value`, `valueForDisplay`) and `actions` (`action`, `value`, `valueForDisplay`).
- Create: `GET /rule/add?__mode=async` (for `authToken`), then `POST /w/rule/add?__mode=async` with, for N = 0 to 4:
  - filters: `filter-N` (`description`, `amount`, `date`, `account`, `transaction_type`), `matchType-<filter>-filter-N` and `value-<filter>-filter-N`. Description match types are as in search; amount and date take `equal`, `gt`, `gte`, `lt`, `lte`; account and type take `equal` or `not_equal`. An account filter's value is the account id.
  - actions: `action-N` (`tag_add`, `description_edit`, `description_remove`, `type_edit`, `status_edit`, `transfer_set_source`, `transfer_set_destination`) and `value-<action>-action-N`. `tag_add` takes full tag names; `description_remove` takes the words to remove, and is refused without them. `type_edit`, `status_edit` and the `transaction_type` filter take the menu's number, not its label (3 Expense, 4 Income, 9 Refund, 6 Transfer, 10 Buy, 11 Sell, 12 Dividend, 13 Capital Gain, 14 Capital Loss, 15 Reinvestment), and `/apix/rules` gives the filter's `value` back as that number; some menus carry their field name only on the hidden input inside them.
  - `transfer_set_source` and `transfer_set_destination` take the account's **name**: with an id, Buxfer answers that the account name isn't valid. The same rule must also set the type to transfer (`type_edit`); the order of a rule's actions doesn't matter, as `type_edit` was accepted live both first and last. `/apix/rules` gives the account back as an object with `id` and `name` (live 2026-12-24). `save_rule` checks the id against the write limits, sends the name, and checks the source's and destination's ids again when it reads the rule back. It refuses a name that two accounts share, since how Buxfer picks between them isn't known.
  - `applyRule=on` also applies the rule to past transactions.
  - The new rule's id is not returned: compare `/apix/rules` before and after.
- Edit: `GET /rule/edit?id=` returns the same form with `id`; posting it to `/w/rule/add` replaces the rule as a whole.
- Delete: `GET /rule/delete?id=` (confirm), then `POST /w/rule/delete?__mode=async` with `id`. It can't be undone, and tags the rule already added stay.
- **When rules run** (live 2026-12-28, with one rule in one account: a description phrase, the account and the expense type, adding a tag):
  - Uploading a statement ran it: all 3 rows of an OFX file and both rows of a QIF file had the tag at the first look.
  - Posting the add form didn't: 3 matching expenses had no tag, then or at least 5 minutes later. Nor did posting the edit form, whether only the memo changed or the description changed to match the rule (looked at again after about 4 minutes).
  - The upload didn't tag the matching expenses that were already in the account.
  - What wasn't tried is in [testing.md](testing.md#not-yet-tested-live).
- The Rules page also has a Delete All button. A tool must never call it.

## Repeating transactions (website)

- Read: `/apix/reminders` returns every repeat in one page: `id`, `name`/`description`, `startDate`, `stopDate`, `nextExecution`, `periodUnit` (`day`, `week`, `month`, `year`), `periodSize`, `type`/`transactionType`, `amount`, `accountId` (with `account`), `tags` (a list of `{id, name, relativeName, parentId}`), `editMode`, `dueDateDescription`, `numDaysForDueDate`. `name` and `description` hold the same text. There is no event id, no list of one-date changes, and neither check box below. `navStart` is ignored, and no cap on the list has been seen, though one can't be ruled out. The keys of a transfer aren't recorded.
- Create: `GET /reminder/add?__mode=async`, then `POST /w/reminder/save?__mode=async` with `description`, `startDate`, `periodUnit`, `periodSize`, `customPeriodUnit`, `stopDate` (optional), `amount` (optional), `transactionType` (3 expense, 4 income, 6 transfer, 9 refund), `accountId` (or `fromAccountId` and `toAccountId`), `tagNames`, and two check boxes, both off by default: `isAlertEnabled` ("Send email alert on due date") and `copyTransaction` ("Automatically add transaction on due date"). No memo, URL or status.
  - `periodUnit` posts as `0` day, `1` week, `2` month, `3` year, `fortnight` (stored as every 2 weeks), `custom` (with `customPeriodUnit`, 0 to 3 as above, and `periodSize`, 1 to 31) or `never`.
  - **`accountId`, `fromAccountId` and `toAccountId` each default to a live account**, so a tool must always set all three. The new id is not returned: compare `/apix/reminders` before and after.
- The transaction Add form takes the same repeat fields (`periodUnit`, `periodSize`, `stopDate`); a future-dated add then creates only a repeat, **and its `tagNames` were dropped**. Use the repeat form instead.
- Edit: `GET /reminder/edit?id=&eventDate=&editMode=` (`event` for one date, `schedule_future` for this and later ones) returns the filled form with `reminderId`, `eventId`, `eventDate` and `editMode`; post it to `/w/reminder/save`. Amount, account, tags, period and description all change. The id stays the same. A third mode, `schedule_event` ("All events in this schedule"), was seen but not tried.
  - `startDate` on the form is the date asked for, such as `15 Jun 2025`; only with `schedule_event` is it the repeat's real start. The `event` form labels it "Due date", and has no `periodSize` or `customPeriodUnit`.
  - **A date that isn't on the schedule gets a form too**, with no error, so a tool must check the date itself. Without `eventDate` and `editMode` the answer is Buxfer's generic error; with only `eventDate`, a page to choose the mode.
- Delete: `GET /reminder/delete?id=` (confirm), then `POST /w/reminder/delete?__mode=async` with `id`, `editMode` and `eventDate`. `event` skips one date (the start moves on); `schedule_future` from the first date deletes it. It can't be undone. The confirm form has `id`, `eventDate` (the next date when not given) and the `editMode` choice, on `event`; its third choice, `schedule_event`, wasn't tried.
- Dates: `/reminders` is a calendar page (`periodType=month_current`, `periodOffset=0` for this month, 1 for the next; seen up to 2), whose entries link to `/reminder?id=&eventDate=`, one repeat on one date. In a month too short for a monthly repeat's day, it shows on the last day, then goes back to its own day.
- Forecast rows in `/apix/transactions` have `type` `reminder` (or `budget`), the event's id in `sourceId`, its date in `normalizedDate`, and the repeat's id only inside `navUrl`.
- Replies are a whole page, not a status: re-read `/apix/reminders` to check.
- **Seen live on test accounts, 2026-12-25:**
  - The replies to the save and the delete are JSON with `status` `OK`, the page being their `html`. The calendar's links are in its `html` too, with `eventDate` as `YYYY-MM-DD`; it reads 12 months ahead, and the current month also shows past dates. The delete and edit forms take that `eventDate`. Both check boxes are real ones, with the value `on`.
  - `type` is a word and `transactionType` the form's code: `expense` and 3, `income` and 4, `transfer` and 6. A refund wasn't seen.
  - A transfer has `fromAccountId`, `toAccountId`, `fromAccount` and `toAccount`, and no `accountId` or `account`. With no destination, `toAccountId` is null and `toAccount` is an account of id 0 named "None".
  - Every 2 weeks, posted as `custom` with `customPeriodUnit` 1 and `periodSize` 2, is stored as `periodUnit` `week`, `periodSize` 2.
  - A repeat that starts today keeps today as its `startDate`, and its `nextExecution` is the date after. A daily one, set to add its transactions, added its first the next day and none for the day it was made (seen once, 2026-12-26). Whether that's always so isn't known.
- **A transaction that a repeat added is separate from it** (seen 2026-12-26). Changing its amount left the repeat's amount and next date as they were, and changing or deleting the repeat left the transaction as it was.
- **Skipping a later date splits a repeat into parts under the same id.** `/apix/reminders` shows only the current part: its `stopDate` is the day before the skipped date (or the part's only date, if it has one), while the calendar carries on after the gap. `schedule_future` acts only on the part that has its date. Once the current part is deleted, the list shows the next one. So a tool must look in the calendar, and delete each part.
- **The delete form's choices depend on the date.** On the first date of a part they are `event` and `schedule_future` (labelled "All events in this schedule"). When it's the part's only date there are none, just a hidden `editMode` of `event`.
- **Changing a repeat, seen live 2026-12-25:**
  - `event` makes the date a part of its own, directly followed by the next part, and gives it a new `eventId`. For the next date, the list then shows that date as start, stop and next date. The other dates and the calendar stay as they were. Moving `startDate` moves the date in the calendar; the form then opens for the new date and gives an error for the old one.
  - `schedule_future` from the next date changes every date up to the end of the part, without a split. From a later date it splits the repeat there: the list shows the earlier part, with its last date as `stopDate`. A part after a skipped date isn't changed, so a tool must save each part.
  - Moving `startDate` with `schedule_future` moves the later dates too. `stopDate` is the last date, included, and a blank one brings the later dates back.
  - **Tags belong to the whole repeat.** A change to them for one date, or from a later date on, shows on every date.
  - The edit form for a date in a later part has that part's own name, account and amount.
  - **A date that is alone in its part** gets the `schedule_event` form with `periodUnit` `never`, whichever mode is asked for. Saving that form wasn't tried.
  - **The edit form leaves the current year out:** `startDate` is `28 Dec`, not `28 Dec 2026`, while `eventDate` has the full date. In the `schedule_future` form `stopDate` leaves it out too, but is a full `YYYY-MM-DD` in the `event` form. A date alone in its part has no year in either. The server always posts both with the year.
  - Besides the fields above, both forms have `eventId`. `event` has `stopDate` and `periodUnit` as hidden fields, the date as `YYYY-MM-DD`; `schedule_future` writes it as `15 Jun 2025`. Every 2 weeks is `periodUnit` `fortnight`, `periodSize` 2 and `customPeriodUnit` 1 in the `schedule_future` form, and `periodUnit` 1 in the `event` one. A transfer's form has its source in `accountId` too, and an expense's has some other account in `toAccountId`.
- In the list, an empty source looks like an empty target: `fromAccountId` null, with `fromAccount` an account of id 0 named "None".
- **More on changes, seen live 2026-12-25:**
  - Moving the dates, setting an end and removing it work from a later date too. An end that isn't one of the repeat's dates is kept as given. Moving the last date past the end works: the list's end is then the date before it.
  - The empty side of a one-sided transfer is blank in the form, in later parts too, never some other account. With an empty source, `accountId` is blank too.
  - `copyTransaction` belongs to a part, not to the whole repeat: turned on or off from a later date, it stays as it was before that. Both forms show it ticked when it's on, and changing one date keeps it.
  - `periodUnit`, `periodSize` and `customPeriodUnit` in the `schedule_future` form: `custom`, 3, 2 for every 3 months; `custom`, 10, 0 for every 10 days; 1, 1, 1 for every week.
- **To confirm:** changing the type, `isAlertEnabled` (thought to work like `copyTransaction`), and saving `schedule_event`.

## Budgets (website)

Seen live on test tags, 2026-12-25.

- Read: `/apix/budgets` returns `budgetedItems` and `otherItems`; each has `id` (the **tag** id), `topLevelId`, `name`, `displayName` and `amounts` (`activity`, `budgeted`, `available`, `forecast`, and `rollover` in later periods when it's on; `available` and `forecast` seemed to include it at first, but in the live test of 2026-12-26 `available` was only the budgeted amount, so don't rely on either). No budget id, period, account, rollover setting or dates.
  - Another month: `periodType=month_current&periodOffset=N` (N months ahead), or `startDate=` and `endDate=`. **`periodOffset` alone, `date` and `month` are ignored without an error** and give this month.
  - A budget that has ended or hasn't started isn't there. Another month's list shows it.
- **A tag has one budget.** Saving another, from Add Budget or the wizard, on the same account or another, replaces it with all its later entries and keeps its `id`. The answer is `OK` with no warning.
- **A budget is made of entries** under one `id`, each with its own `eventId`, dates, amount, account and rollover. Changing one month splits an entry in three (before, that month, after); changing from a month on adds one. Changing an entry from its own first date gives it a new `eventId`, so read the list again after each write.
- Create: a five-step wizard at `GET /budget/add`, driven by `stage` and `previousStage`: `inputType` (expense, preselected, or income), `tagName`, `periodUnit` (2 month, `fortnight`, 1 week, 3 year or `never` for once; none preselected), `budgetedAmount`, and `accountId` (optional, starts blank). The last step has all of them, with hidden `startDate` (the first of this month) and `isRolledOver` (`false`), and goes to `POST /w/budget/save?__mode=async`. The last step can be asked for directly, with all the choices as parameters. For a tag that has a budget, one that has ended or hasn't started included, it gives the details list instead. **The form's `startDate` is always the first of this month, whatever was asked for;** the save takes another date, even a past one. The reply is `OK` with the whole dashboard as `html`, and no id.
- Details: `GET /budget/edit?tagId=` lists the tag's entries: Budgeted, Start, Repeat Until, and a Rollover column with a tick, there only when some entry has it. The account isn't shown. Newest first. How often is `per week`, `per 2 weeks`, `per month` or `per year`, and a once-only budget says `per month` too. Repeat Until is `forever`, `never` (once), or a date in the last period: its first day after `schedule_future`, and the day before the deleted period after `event`. Each entry has an edit link (`id`, `eventId`, `eventDate`, sometimes `editMode=schedule_future`) and a delete link (`budgetId`, `eventId`, `eventDate`, `editMode`). A tag without a budget, and an id that no tag has, give the same `ERROR` with a generic message.
- Edit: `GET /budget/edit?id=&eventId=&eventDate=&editMode=` returns the form (`budgetId`, `eventDate`, `originalPeriodUnit`, `editMode`, `tagId`, `inputType`, `budgetedAmount`, `accountId`, `startDate`, `periodUnit`, `periodSize`, `customPeriodUnit`, `stopDate`); post it to `/w/budget/save`.
  - `event` is for one period: amount, account and rollover can change, and the dates and `periodUnit` are hidden. `schedule_future` is for a period and the later ones in the entry. `schedule_event` comes back as `schedule_future` from the entry's first date. Without `editMode`, a page asks which.
  - **`isRolledOver` (`on` or `off`) is required**: without it the save fails with a generic error. **The form never shows that rollover is on**, so posting it as it came turns it off. Take it from the details list.
  - **The values come from the entry in `eventId`, not from the date.** With another entry's `eventId` the amount is wrong; without one, the amount and account are blank.
  - A date that no period starts on still opens a form. Saving one wasn't tried.
  - **For a period in the middle of an entry,** `startDate` is that period, not the entry's first. In the `event` form `startDate` and `stopDate` are both that period, as `YYYY-MM-DD`. In the `schedule_future` form `stopDate` is the entry's own end: empty for no end, or a date such as `31 May 2027`, the day before a deleted month.
  - **A changed period becomes an entry of its own, for good.** `schedule_future` splits the entry at the date too, and doesn't reach later entries. Entries that get the same values again aren't joined.
  - Dates in the current year have no year (`1 Dec`); later ones do (`1 Mar 2027`).
  - `periodUnit`, `periodSize`, `customPeriodUnit` and `accountId` are Buxfer's own dropdowns: the choice is the option with class `selected`.
  - The account list has "No account", value `0`; the wizard's doesn't, and leaves the field empty. Buxfer's help text says to select an account only if all the spending for the budget comes out of it, as that helps its forecast. So the account looks like a hint for the forecast, and not a filter on what counts as spent (to confirm).
- A once-only budget has "never" under Repeat Until, `periodUnit` `never` and `stopDate` equal to its start.
- Delete: `GET /budget/delete?budgetId=&eventId=&eventDate=&editMode=` (confirm), then `POST /w/budget/delete?__mode=async` with `id`, `editMode` and `eventDate`. It can't be undone. Deleting a tag also deletes its budget.
  - `event` removes one period. `schedule_future` removes a period and the later ones **within its entry only**; later entries stay. `schedule_all` removes everything, but the form's address needs `eventId` and `eventDate`: Buxfer's own Delete All link has neither and gave an error. For a once-only budget the form has two hidden `editMode` fields, `schedule_all` and then `event`, and posting `event` deletes the budget.
- **A budget for all accounts** is one saved with a blank account in the wizard, or with "No account" (`accountId=0`) in the edit form. Either way its edit form (`event` and `schedule_future`) then has a blank `accountId`, nothing selected and no "No account" choice. That choice is there only while the budget names an account, and never comes back as selected. Posting the blank as it came keeps it.
- **A budget on an archived account** has that account's id in `accountId` and its name as the dropdown's title, but nothing is selected and the account isn't among the choices; "No account" is offered. `/apix/accounts` and the forms list only active accounts. The wizard's form still accepts an archived account's id. Seen with a budget made after the account was archived.
- **To confirm:** how a budget shows whose account was deleted, or archived after the budget was made, and whether a budget for all accounts counts spending in every account.

## Sync (website)

Seen in 2026-12 with one Sync All, then on 2026-12-25 by reading Buxfer's page code and the two progress addresses, without starting a sync.

- **Start:** `POST /w/sync/all/start?__mode=async`, then `POST /w/sync/all/continue` once, right after the start succeeds. Neither has fields of its own; the page sends what it sends with every POST (`__authToken`, `__cs`, `__referer`, `__codeVersion`, `__uid`), but `__authToken` alone is enough (live 2026-12-25). The start replies at once, with `status` "OK" and the same `progress` as below, already at status 1. `continue` gave no reply within 30 seconds, while the sync ran on to its end, so a missing reply isn't a failure. There is no accounts page: the sync box is on `/dashboard`, whose script can start a sync by itself in a browser. `POST /w/sync/all/cancel` cancels one (not tried).
- **Progress:** `GET /sync/all/progress` returns `progress` with `status` (0 inactive, 1 running, 2 completed, 3 cancelled), `numSyncableAccounts`, `numSyncingAccounts`, `numSyncedAccounts`, `numFailedAccounts`, `numChallengeErrors`, `numTransactions`, `syncEventIds` (a list of numbers; it can be empty after a finished sync, so it can't tell a new sync from the last one), `shouldAutoStart` and `shouldDisplayProgress`. It keeps the last sync's result when none is running, with no time. It has no `authToken`. The page polls it 3 seconds after each answer until the status is 2 or 3; polling only reads, and nothing has to keep the sync going.
- **Accounts by result:** `GET /sync/all/info?syncStatus=` returns a dialog in `html`, also after the sync is over. The page uses 1 (synced), 3 ("Need Info", the bank wants an answer) and 4 (failed). Its code names more, such as 2 wrong sign-in, 6 in progress, 7 locked and 10 expired sign-in. The table (`table.UIItemList`) has the columns Accounts and Error. One row can hold several accounts, each a link to `/account?id=`; the error is in `div.readableText`, for example "This account requires a manual action to sync. Please sync individually.", with a link to `/sync?accountId=`. Read live on 2026-12-25: 4, and 3 while it was empty. An empty list has its table with only the heading row, and no text that says so.
- **Never call `/w/sync/all/challenge`.** The "Need Info" list sits in a form that posts there, with a "Continue Sync" button even when it's empty. It's how the person answers the bank.
- **One account:** `/sync?accountId=` wasn't opened, as it may start a sync. A tool must not follow it.
- `/apix/accounts` gives each account `canSync`, `lastSynced`, `syncSaveMode` and `bank` (`syncProvider`, `status`, `needsSyncMigration`). The number with `canSync` matched `numSyncableAccounts`. `lastSynced` is `YYYY-MM-DD HH:MM:SS` with no time zone, null for accounts that can't sync, and doesn't move for ones that fail.
- `bank.status` was the same for accounts that failed and ones that worked, so it does not show which accounts need the person; use the failed list above. A sync of many accounts was still running after several minutes, so a tool should start it and report progress rather than wait.

## Downloading transactions (website)

Seen live 2026-12-25, on test accounts.

- **Dialog:** `GET /download?accountId=&startDate=&endDate=&__mode=async` (dates `YYYY-MM-DD`; `accountId` may be several ids with commas). Its form posts to `/w/transactions/export` with `accountId`, `startDate`, `endDate`, `format`, `downloadType` (`transactions`), `tags` (`-1`), `taskId`, `periodType`, `periodUnit`, `periodSize`, `periodOffset`, and `display-startDate` and `display-endDate`, which don't count. **Without `accountId` it starts on a live account.** A blank one wasn't tried.
- **Formats:** `csv`, `tsv`, `ofx`, `qbo`, `qif`, `html`.
- **Reply:** `status` `OK` at once, with nothing to wait for, and the file's address in `redirectUrl`. An unknown format or a bad date gives `status` `ERROR` and Buxfer's generic error. An end before the start gives a file without rows, not an error.
- **The file:** `https://www.buxfer.com/download/file`, with `id`, `fileName`, `fileLocation` and `contentType`. It needs the session: without it, the answer is a 302 to the sign-in page whose content type still says CSV. It works more than once, and did so after 7 minutes; when it expires isn't known. `fileLocation` looks like a path on Buxfer's server, so never show the address.
- **Future-dated transactions are left out** of every format, whatever the end date.
- **Transfers:** an export of one account also has the other account's half of each transfer, in CSV, TSV, OFX and QBO. Both halves have the same id. QIF has each transfer once.
- **Splits** come as their pieces, with nothing that links them.
- **CSV:** `ID, Date, Description, Currency, Amount, Type, Tags, Account, Status, Memo, IOU`; UTF-8 without a BOM, newest first, dates `YYYY-MM-DD`, accounts by name only, an empty memo is one space. **An empty IOU is left out with its comma,** so such a row has 10 cells under 11 headings; a row with an IOU wasn't seen. Quotes and commas in text are written the usual CSV way. A description that starts with `=` comes as it is. TSV is the same in UTF-16.
- **OFX:** version 1 (value tags aren't closed), one statement per account with Buxfer's account id in `ACCTID`. `DTPOSTED` is `YYYYMMDD000000[-8:PST]`, with an offset that varies. `FITID` is the date and the transaction id joined (`YYYYMMDD<id>`), so a changed date changes it. The header says US-ASCII but the text is UTF-8. It has the memo, but no tags or status. The statement with a transfer's other half also gives that account's balance.
- **QIF:** one `!Type:Bank` line, dates as `D2025-06-15`, the memo, tags as the category, no status, nothing that names an account.
- **Not tried:** more than about 25 rows, a blank `accountId`, an archived account's id, and accounts that aren't of type `TEST`. `/apix/accounts` lists only active accounts, so `download_transactions` with no account asks for those ids only and omits archived accounts, while `GET /a/transactions` without `accountId` counts archived accounts too (issue #108).

## Membership (website, read only)

- `GET /settings?type=membership` (also with `__mode=async`, which wraps the same HTML in `{html, ...}`) is server-rendered: no JSON request feeds it. It shows the plan (e.g. PRO), the renewal date, the payment method's type (e.g. Credit Card), and a Payments table: date, type, amount with currency, plan, period, method, and an Invoice link.
  - Each labelled field is a `div.labelledInputContainer` with its label in `div.inputLabel` (`PLAN`, `RENEWS ON`, `PAYMENT METHOD`); links such as Change and Cancel sit beside the value.
  - The table is in `div.UIMembershipPaymentList`. Dates look like `5 Jan 2026`, and a period like `5 Jan 2026 - 5 Jan 2027`. The currency is a short word in front of the number.
  - A refund has the type `Refund`, no minus sign, and no plan, period or invoice.
- `GET /membership/invoice?id=<id>` returns a small printable HTML page (about 4.5 KB), not a PDF, with or without `__mode=async`. `div.invoiceInfoContainer` holds the number, dates and amount due; the page also has the person's name, email address and place.
  - Its look is in one stylesheet, linked with a full address on Buxfer's CloudFront host. The path holds a version number that changes, so read the address from the page. Much of it hangs on the classes of `body`.
  - The logo is a background image in the stylesheet (`.logoContainer`), with an `@2x` one for sharp screens, at an address relative to the stylesheet. The page has no `<img>`.
  - The font is Lato, or Arial without it. No stylesheet has it, so a script probably loads it (not checked).
- The page's other links change the account and are out of scope: `/membership/payment` (change plan), `/membership/cancel/confirm`, `/membership/payment/update`, gifts and `/invoice/settings`.

## Gotcha: Buxfer does not join transfers

Buxfer never turns two one-sided transfers into one. If one account holds a one-sided transfer and the other side is then added (by hand or by a bank sync) as a full transfer, the first account shows a duplicate, and balances are wrong until a person removes it.

**Changing a transfer can silently leave an account out.** Setting the missing account on a one-sided transfer, seen live on 27 Dec 2026:

| Other account has a copy (same amount) | Result |
| --- | --- |
| One-sided transfer or income, same date | `status=OK` with an empty message, but the account isn't saved: the transfer stays one-sided |
| One-sided transfer, 3 days earlier | the same |
| One-sided transfer, 10 days earlier | both accounts saved, so it counts twice |
| None (or the copy was deleted first) | both accounts saved |
| A **new** transfer between both accounts, with copies there | both accounts saved, so it counts twice |

So Buxfer seems to have a check of its own for changes, with a window somewhere between 3 and 10 days. Not tested: the exact window, setting the source, a refund or expense as the copy, and moving a two-sided transfer to another account. Always read the accounts back.

The empty side of a one-sided transfer has no key in the record (`/apix/transaction` and the list), and is `0` in the edit form. `amount` is negative for a transfer with only a source, and positive for one with only a destination or with both.

The two sides of a real transfer rarely look identical:

- Descriptions differ but usually share a unique code, e.g. `Transfer From Account 123 <code>` and `Transfer To Account 321 <code>`.
- Dates can differ by a few days of transit; the source side is usually earlier.
- Amounts can differ when the sender deducts a fee, or for a currency exchange. Treat those as unmatched.

Most duplicates arrive from synced bank imports. The risky write is setting both accounts on an existing one-sided transfer, so `save_transaction` looks in the other account for a likely copy first, and saves nothing if there is one (see [Safeguards](design.md#safeguards-for-destructive-actions)).

## Options for the MCP server without storing a password

Weighed before the server used the website API; option 2 was built.

1. **Browser-side reads (no secrets).** A skill runs the GET calls above inside a browser where the owner is already signed in, and saves the results (for example a rules export). The MCP server would have stayed on the public API.
2. **Session cookie in the OS keyring (chosen).** The owner signs in on Buxfer's own page, and only the resulting session cookie is saved to the OS keyring, where the server reads it. Nothing goes in the Claude config file. It stops working when the session expires (after about six months, in the maintainer's use); `GET /apix/session` tells the server when to ask for a fresh one. See [design.md](design.md).
3. **Password in a keyring or config:** rejected; the server never handles the password.
