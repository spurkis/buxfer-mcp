# 0005: Tools that change budgets

Status: Accepted, 2026-12-25

## Context

`list_budgets` only reads. Budgets also need to be created, changed and deleted (rows 5.1, 5.3 and 5.4 of the [scope](../design.md#5-budgets), issue #43), for one period or all future ones.

What makes budgets different from [repeating transactions](0004-repeating-transactions.md), whose design this one follows:

- **A budget is a target.** It changes no transaction and no balance. A wrong one misleads the person, but doesn't damage the books.
- **It hangs on a tag, not a name.** `/apix/budgets` gives the tag's id and this period's amounts, but not the budget's own id, account, period or rollover. Those are only in the tag's budget details page.
- **A tag may have more than one budget,** such as one per account (to confirm).
- **A change can be for one period or for that period and all later ones,** as with repeats, and picking the wrong one shows only later.
- **A delete can't be undone,** and Buxfer's replies don't say what a write did, or a new budget's id.

The routes are in [website-api.md](../website-api.md#budgets-website). What Buxfer does in some cases is still **to confirm**, marked here, and each has a live check.

## Decision

Two write tools and one more argument on `list_budgets`. The writes are website only, with no public API fallback, and use the same write lock, pacing gate and audit log as the other write tools.

### `list_budgets(tag="")`

Without `tag` it works as today. With a tag (full name or id), it lists that tag's budgets from the details page: budget id, amount, type, account or "all accounts", period, first and last date, and rollover. That is where the ids for the other two tools come from. It is one request for the page and at most one form per budget. Website only when `tag` is given.

### `save_budget`

Without `budget_id` it creates; with it, it changes only the fields given.

| Argument | Type | Notes |
| --- | --- | --- |
| `tag` | text | full name or id of an existing tag. Always required |
| `budget_id` | text | from `list_budgets` with the tag |
| `apply_to` | `one_period` or `this_and_future` | required with `budget_id`, refused without it. **No default** |
| `date` | YYYY-MM-DD | the first day of the period the change is for. Required with `one_period`. With `this_and_future`, left out means the current period, or the first one if the budget hasn't started |
| `amount` | number, more than 0 | required to create |
| `budget_type` | `expense` (default) or `income` | create only |
| `period` | `week`, `two_weeks`, `month`, `year` or `once` | required to create; create only |
| `start_date` | YYYY-MM-DD | create only. Left out: Buxfer's own start for the current period (to confirm) |
| `account_id`, `account_name` | text | one account, or `account_id=all` for all of them. Left out when creating: all accounts |
| `rollover` | true or false | whether what is left moves on to the next period. Left out when creating: false |

- `account_id`, `account_name` and `rollover` belong to the whole budget, so they are refused with `one_period`.
- **The tag, type, period and start can't be changed.** Each would make it another budget, and what Buxfer then does to past periods is unknown. Create a new one, and end the old one with `delete_budget`. A tag's own name is changed with `save_tag`, and its budgets follow.
- **A second budget for the same tag, type and account is refused,** with the one already there shown. Buxfer might replace it or count both (to confirm), and nearly always the person means to change it.
- **Every answer says** the account ("all accounts" included), the period and the rollover, so that a value left out is seen.

### `delete_budget`

`delete_budget(tag, budget_id, apply_to, date="")`, with the arguments as above.

- `one_period` removes the budget for that period only.
- `this_and_future` from the current period ends the budget; from a later one, it ends it before that period. What happens to past periods is to confirm, and the tool description must say it.
- **One budget per call.** Each delete can't be undone, so each gets its own approval in the app. The answer shows the whole budget as it was, so that it can be made again.

### Dates

`date` must be the first day of the current period or a later one, or nothing is sent. Past periods are history: change those in Buxfer. The date must be one that Buxfer shows for this budget. Whether the details page lists later periods, or its form refuses a date off the schedule, is to confirm. If neither, the server works the date out from the start and the period, and checks it against the dates on the form. For budgets that is safe: they have no moved dates, and a month that starts on the 29th, 30th or 31st is refused when creating.

### Limits

Every check passes before the form is posted. For a change, both the budget as it is and as it would be must pass:

| Setting | Create | Change | Delete |
| --- | --- | --- | --- |
| `BUXFER_WRITES` | must turn on `budgets` | same | same |
| `BUXFER_WRITE_TAGS` | the tag | the tag | the tag |
| `BUXFER_WRITE_ACCOUNTS` | the account, or every account | the same, old and new | the same |
| `BUXFER_ALLOW_DELETE=no` | | | refused, one period included |

- **They add up:** a budget must pass the account limit and the tag limit. Neither makes up for the other.
- **A budget for all accounts needs every account allowed.** With `BUXFER_WRITE_ACCOUNTS` set to some accounts it is refused, as a rule without an account filter is. `all` or `*` there, or leaving the setting out, allows it, as today; there is no new setting. The refusal says so, and says that naming an allowed account works too.
- **An account that can't be read** counts as not allowed when accounts are limited.
- **No limit of its own.** There is no `BUXFER_WRITE_BUDGETS`: a budget has no name, and the tag already says which budgets are meant.

### Safeguards

1. **Read first.** Find the tag in `/apix/tags`, check its limit, read its details page, and find the budget there. The form must be for that budget, tag, period and mode, and have every field we expect, or the write stops.
2. **`isRolledOver` is always sent.** Without it Buxfer refuses the save. A change posts it as the form has it, and stops if the form doesn't say.
3. **`accountId` is always set.** If the form starts on a real account (to confirm), one that wasn't asked for and isn't the budget's own is never posted.
4. **Change only what was asked.** Every other field is posted as Buxfer's form had it.
5. **Never send a mode for the whole schedule,** past periods included, if the form offers one.
6. **Never send twice.** After Buxfer accepts, every failure is a ⚠️ that says to look with `list_budgets` first.
7. **Never create a tag.** The form takes a tag's name, so an unknown one is refused before it is opened.
8. **Tell the agent to ask.** The tool descriptions say that when the person didn't say which periods they mean, ask.

### What is read back

The tag's details page and `/apix/budgets` are read before and after every write:

- **Create:** exactly one new budget on the tag, with every field as asked.
- **Change:** the form for that period is read again and compared. With `one_period`, the next period must be as it was; with `this_and_future`, the next period has the change, and the one before is as it was.
- **Delete:** the period, or every period from it on, is gone, and nothing before it.
- **Any other budget that changed** is named in a ⚠️. Only the budgeted amounts are compared, as spending changes by itself, and the tag's parents are left out, as their totals may include it (to confirm).

The answer shows the budget in the format of `list_budgets`, before and after for a change, with Buxfer's text quoted. The audit log gets the ids, field names, `apply_to` and the result.

### Order of work

1. **List by tag, create and delete.** Delete comes with create so that live tests can clean up.
2. **Change:** `budget_id`, `apply_to` and `date` in `save_budget`.

## Rejected

- **Finding the budget by its tag alone,** with one tool call that creates or changes. Shorter, but a mistyped request to change would create, and a tag with two budgets has no right answer.
- **Budget ids in the plain `list_budgets`.** It would take a request for every tag that has a budget.
- **A default for `apply_to`,** and **Buxfer's own words** for it: as in ADR 0004.
- **`one_date`,** the word `save_repeat` uses. A budget is for a period, and the word would suggest a single day.
- **Changing the period, start or type.** It can be added once someone needs it and its effect on past periods has been seen.
- **Allowing all-accounts budgets when accounts are limited,** since a budget writes nothing to an account. The limits would then no longer add up, and a budget would be the one write that gets around the account limit by not naming an account.
- **`delete_budgets` with a list.** Bulk delete isn't in scope, and a period makes sense for one budget only.
- **Leaving delete out,** since a budget can be ended by hand. Live tests couldn't clean up, and it is in scope.

## Consequences

- An agent can keep budgets up to date, within limits it can't change.
- Changing or deleting takes two calls, as `list_budgets` with the tag gives the id.
- With accounts limited to some, budgets for all accounts can't be managed here, and those are Buxfer's ordinary kind.
- With writes on and no limits, an agent can change every budget. The README will say to set `BUXFER_WRITE_TAGS`, and what `BUXFER_WRITE_ACCOUNTS` does to budgets for all accounts.
- Everything rests on forms Buxfer can change. The checks stop the write, and someone has to update the code.

## Acceptance checks

Checks 1 to 9 use a fake Buxfer. The rest are live, on test accounts and a test tag only.

1. Call `save_budget` with `budget_id` and no `apply_to`, with `apply_to` and no `budget_id`, with `one_period` and no `date`, with `one_period` and `rollover`, and with `budget_id` and `period`. Each is refused, names the argument, and sends nothing.
2. Pass an unknown tag, `amount=0`, `period=day`, `apply_to=all`, a past `date` and a date that doesn't start a period. Each is refused and sends nothing.
3. With a tag outside `BUXFER_WRITE_TAGS`, create, change and delete are refused. So are they with an account outside `BUXFER_WRITE_ACCOUNTS`, old or new, and with one that can't be read. So is a budget for all accounts, to create, change or delete, or a change to all accounts. With `BUXFER_WRITE_ACCOUNTS` unset, `all` or `*`, it is allowed.
4. With `BUXFER_ALLOW_DELETE=no`, both kinds of `delete_budget` are refused, and changing still works. With `budgets` missing from `BUXFER_WRITES`, all three are refused.
5. A form without `isRolledOver` or `accountId`, or for another budget, tag, period or mode, stops the write before it is posted. The posted fields never hold an account that wasn't asked for.
6. Create a budget where the tag has one of the same type and account: it's refused, and the answer shows that one.
7. The save is accepted, then the read-back fails, finds no new budget, finds two, or finds another budget changed. Each answer starts with ⚠️ and says not to send it again. An unclear answer to the save itself is an ❌ that says it may have gone through.
8. Hostile text in a tag's and an account's name stays quoted in every new answer (`tests/test_marking.py`), and the audit log holds no name, amount or date.
9. `list_budgets` without `tag` answers as before, with the public API fallback too.
10. **Live.** Try to create a budget on a test tag left out of the limit, then on the test account left out. Each refusal names its setting, and `/apix/budgets` is unchanged.
11. **Live.** Create a monthly budget on one test account, without `rollover`. It reads back as asked, on Buxfer's website too. Then create the same again: it's refused.
12. **Live.** Create one of each other period, and one for income. Each reads back as asked. Delete each. Don't save one for all accounts: the live test rules allow test accounts only. Read the form instead, and note how it offers that choice.
13. **Live.** Change the amount for a later period only. The website shows it there, and the old amount before and after it.
14. **Live.** Change the amount from a later period on, then the account and the rollover from the current one on. The periods before keep the old amount.
15. **Live.** Delete one later period, then from a later one on, then from the current one on. Each time only the periods asked for are gone, and at the end the tag has no budget.
16. **Live.** After every write, all other budgets are the same as in the copy saved before check 10.

### Live set-up

The rules in [testing.md](../testing.md#live-tests) apply. Save all of `/apix/budgets` first, outside the repo. Then set:

```json
"env": {
  "BUXFER_WRITES": "budgets",
  "BUXFER_WRITE_ACCOUNTS": "Test Account A",
  "BUXFER_WRITE_TAGS": "Test / Run",
  "BUXFER_REQUEST_DELAY": "3"
}
```

`Test / Run` stands for a test tag without budgets. Add Test Account B for the account change in check 14 only.
