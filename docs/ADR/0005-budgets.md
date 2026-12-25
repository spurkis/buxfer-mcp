# 0005: Tools that change budgets

Status: Accepted, 2026-12-25

## Context

`list_budgets` only reads. Budgets also need to be created, changed and deleted (rows 5.1, 5.3 and 5.4 of the [scope](../design.md#5-budgets), issue #43), for one period or all future ones.

A live probe on a test tag, 2026-12-25, settled most of how Buxfer behaves; the facts are in [website-api.md](../website-api.md#budgets-website). What shapes this design:

- **A tag has one budget at a time.** Saving a second one, on another account too, replaces the first and all its periods. Buxfer answers OK and says nothing about it.
- **A budget is a row of entries** under one id. Each entry is a run of periods with its own amount, account and rollover. Changing or deleting one period, or from a later one on, splits an entry. A save or a delete reaches one entry only.
- **The edit form hides that rollover is on.** Posting it as it came turns rollover off. Only the tag's list of entries shows it.
- **The form takes its values from the entry, not the date,** and opens for dates that no period starts on.
- **A budget is a target.** It changes no transaction and no balance, so a wrong one misleads the person but doesn't damage the books. Still, a delete can't be undone.

Not tried, and marked **to confirm** here: income budgets, periods other than a month or once, a budget for all accounts, and a start other than this month.

## Decision

Two write tools, and one more argument on `list_budgets`. The writes are website only, with no public API fallback, and use the same write lock, pacing gate and audit log as the other write tools.

As a tag has one budget, **the tag says which budget is meant**. No tool takes a budget id.

### `list_budgets(tag="")`

Without `tag` it works as today. With a tag (full name or id), it lists the entries of that tag's budget: amount, first and last date, rollover, and the account, which is only in each entry's form. Forms are read for at most 12 entries, the current and later ones first; for the rest it says that the account wasn't read. Website only when `tag` is given.

### `save_budget`

Without `apply_to` it creates; with it, it changes only the fields given.

| Argument | Type | Notes |
| --- | --- | --- |
| `tag` | text | full name or id of an existing tag. Required |
| `apply_to` | `one_period` or `this_and_future` | makes it a change |
| `date` | YYYY-MM-DD | the first day of a period. Only with `apply_to`: required with `one_period`; with `this_and_future`, left out means the current period, or the first one if the budget hasn't started |
| `amount` | number, more than 0 | per period. Required to create |
| `account_id`, `account_name` | text | one account, or `account_id=all`. Left out when creating: all accounts |
| `rollover` | true or false | whether what is left moves on to the next period. Left out when creating: false |
| `period` | `week`, `two_weeks`, `month`, `year` or `once` | required to create; create only |
| `budget_type` | `expense` (default) or `income` | create only |
| `start_date` | YYYY-MM-DD | create only, not before the current period. Left out: Buxfer's own start, the first of this month |

- **Creating never replaces.** If the tag has a budget, even one that has ended, a create is refused and the budget is shown. The refusal says to change it with `apply_to`, or to delete all of it first.
- **A change without a budget is refused** too, so a call can't do the other thing by mistake.
- **The tag, type, period and start can't be changed.** For another period, delete the whole budget and create a new one; its past targets are then lost, and the tool description says so. A tag's name is changed with `save_tag`, and its budget follows.
- **`this_and_future` means every later period,** those changed by themselves included. The answer names each entry it changed, with its old values, so that a special month can be set again.
- **Every answer says** the account ("all accounts" included), the period and the rollover, so that a value left out is seen.

### `delete_budget`

`delete_budget(tag, apply_to, date="")`. `apply_to` is required:

- `one_period` removes that period, and keeps those before and after.
- `this_and_future` removes the period and every later one. Earlier ones stay, as history.
- `whole_budget` removes all of it, past periods included. It takes no `date`.

**One budget per call,** as it can't be undone and each should get its own approval in the app. The answer shows every entry as it was, so that it can be made again.

### Dates

`date` must be the first day of the current period or a later one that the budget has, or nothing is sent. Past periods are history: change those in Buxfer. The form doesn't check the date, so the server works out the periods from the entry's first date and its period, up to its last date. A date in the middle of a period is refused, and the refusal gives that period's first day. Where the server can't tell (a custom period, or a monthly start after the 28th), only an entry's own first date is taken.

### Entries

- The server reads the entry list, picks the entry that has the date, and asks for the form with **that entry's `eventId`**.
- `this_and_future` sends one save or delete for the entry that has the date, and one for each later entry. An entry already as asked isn't sent. The list is read again after each one, as the `eventId` can change.
- **Last entry first,** so that if one fails, the same call can be made again. The answer is then a ⚠️ that lists what was done and what is left.
- **At most 12 per call.** With more, nothing is sent, and the refusal names a later date to begin from.
- `whole_budget` sends Buxfer's `schedule_all` once, with an entry's `eventId` and date, without which it fails.

### Limits

Every check passes, for every entry that will be touched, before the first form is posted:

| Setting | Create | Change | Delete |
| --- | --- | --- | --- |
| `BUXFER_WRITES` | must turn on `budgets` | same | same |
| `BUXFER_WRITE_TAGS` | the tag | the tag | the tag |
| `BUXFER_WRITE_ACCOUNTS` | the account, or every account | the same, old and new | the same |
| `BUXFER_ALLOW_DELETE=no` | | | refused, one period included |

- **They add up:** a budget must pass the account limit and the tag limit. Neither makes up for the other.
- **A budget for all accounts needs every account allowed.** With `BUXFER_WRITE_ACCOUNTS` set to some accounts it is refused, as a rule without an account filter is. `all` or `*` there, or leaving the setting out, allows it, as today; there is no new setting. The refusal says so, and that naming an allowed account works too.
- **An account that can't be read** counts as not allowed when accounts are limited. `whole_budget` on a budget with more than 12 entries is then refused, as its accounts can't all be checked.
- **No limit of its own.** There is no `BUXFER_WRITE_BUDGETS`: a budget has no name, and the tag already says which one is meant.

### Safeguards

1. **Two signs that a tag has no budget.** A create goes on only if `/apix/budgets` has no budget for the tag and Buxfer's wizard gives its last step, not the tag's budget list, for that tag. The error Buxfer gives for a tag without a budget is a general one, so it proves nothing by itself.
2. **Never post rollover as the form has it.** `isRolledOver` is always sent, as asked, or else as the entry list shows it. If the list can't be read plainly, the write stops.
3. **Check the form.** It must be for that budget, tag, entry and mode, have every field we expect, and show the amount that the list has for the entry, or the write stops.
4. **Change only what was asked.** Every other field is posted as Buxfer's form had it, with the year added to dates that lack it.
5. **`schedule_all` only for `whole_budget`,** and never Buxfer's Delete All link.
6. **Never send twice.** After Buxfer accepts, every failure is a ⚠️ that says to look with `list_budgets` first.
7. **Never create a tag.** The form takes a tag's name, so an unknown one is refused before the form is opened.
8. **Tell the agent to ask.** The tool descriptions say that when the person didn't say which periods they mean, ask.

### What is read back

The tag's entry list is read again after every write, and the form of each entry written:

- **Create:** the tag has one entry, with every field as asked.
- **Change:** each period from the date on (or only that one) has the new values, and every other entry is as it was.
- **Delete:** the periods asked for are gone, and every other one is as it was. With nothing left, the two signs of safeguard 1 are used.
- **Other tags:** the budgeted amounts in `/apix/budgets` are compared before and after, and any that changed is named in a ⚠️. Spending isn't compared, as it changes by itself. A parent tag is left out, as its total may include this one (to confirm).

The answer shows entries in the format of `list_budgets`, before and after for a change, with Buxfer's text quoted. The audit log gets the ids, field names, `apply_to` and the result.

### Order of work

1. **List by tag, create and delete.** Delete comes with create so that live tests can clean up.
2. **Change:** `apply_to` and `date` in `save_budget`.

## Rejected

- **A budget id,** as repeats have. It adds a call to look it up, and a tag has only one budget.
- **Letting a create replace,** as Buxfer does, or an argument that allows it. The person would lose past targets through a tool that says "save". Deleting first makes it two approvals, and `BUXFER_ALLOW_DELETE=no` holds.
- **A default for `apply_to`** in a delete, and **Buxfer's own words** for it: as in [ADR 0004](0004-repeating-transactions.md).
- **`one_date`,** the word the repeat tools use. A budget is for a period, and the word would suggest a single day.
- **Changing only one entry with `this_and_future`,** as Buxfer does. The later entries would keep the old amount, and the person asked for all of them.
- **Changing the period, start or type.** What it does to past periods is unknown. It can be added once someone needs it.
- **Allowing all-accounts budgets when accounts are limited,** since a budget writes nothing to an account. The limits would then no longer add up.
- **`delete_budgets` with a list.** Bulk delete isn't in scope, and a period makes sense for one budget only.

## Consequences

- An agent can keep budgets up to date, within limits it can't change, and can't wipe one out by creating another.
- A budget that has ended blocks a new one on its tag until all of it is deleted.
- With accounts limited to some, budgets for all accounts can't be managed here.
- With writes on and no limits, an agent can change every budget. The README will say to set `BUXFER_WRITE_TAGS`, and what `BUXFER_WRITE_ACCOUNTS` does to budgets for all accounts.
- Reading a budget's accounts takes a request per entry.
- Everything rests on forms Buxfer can change. The checks stop the write, and someone has to update the code.

## Acceptance checks

Checks 1 to 11 use a fake Buxfer. The rest are live, on test accounts and a test tag only.

1. Call `save_budget` with `date` and no `apply_to`, with `one_period` and no `date`, with `apply_to` and `period`, and with `apply_to` and nothing to change; and `delete_budget` with `whole_budget` and a `date`. Each is refused, names the argument, and sends nothing.
2. Pass an unknown tag, `amount=0`, `period=day`, `apply_to=all`, a past `date`, one in the middle of a period, and one after the budget's end. Each is refused and sends nothing.
3. Create where the tag has a budget now, where it has one that ended, and where the two signs disagree. Each is refused, and nothing is posted.
4. With a tag outside `BUXFER_WRITE_TAGS`, create, change and delete are refused. So are they with an account outside `BUXFER_WRITE_ACCOUNTS`, old or new, on any entry touched, and with one that can't be read. So is a budget for all accounts, to create, change or delete, or a change to all accounts. With `BUXFER_WRITE_ACCOUNTS` unset, `all` or `*`, it is allowed.
5. With `BUXFER_ALLOW_DELETE=no`, every `delete_budget` is refused, and changing still works. With `budgets` missing from `BUXFER_WRITES`, both write tools are refused.
6. Rollover is on and only the amount changes: `isRolledOver=on` is posted, though the form shows it off. With no readable rollover in the list, nothing is posted.
7. A form without an expected field, or for another budget, tag, entry or mode, or with another amount than the list's, stops the write before it is posted.
8. `this_and_future` over three entries sends three posts, the last entry first, each with its own `eventId`. If the second fails, the answer is a ⚠️ that says what was done, and the same call then finishes the rest without posting the first again. With 13 entries, nothing is sent.
9. The save is accepted, then the read-back fails, or finds another entry or another tag's budget changed. Each answer starts with ⚠️ and says not to send it again. An unclear answer to the save itself is an ❌ that says it may have gone through.
10. Hostile text in a tag's and an account's name stays quoted in every new answer (`tests/test_marking.py`), and the audit log holds no name, amount or date.
11. `list_budgets` without `tag` answers as before, with the public API fallback too.
12. **Live.** Try to create a budget on a test tag left out of the limit, then on the test account left out. Each refusal names its setting, and `/apix/budgets` is unchanged.
13. **Live.** Create a monthly budget on one test account, without `rollover`. It reads back as asked, on Buxfer's website too. Create one again, on the other test account: it's refused, and the first is unchanged.
14. **Live.** On an unused test tag, create one of each other period, one for income, and one that starts next month, each deleted with `whole_budget` before the next. Each reads back as asked. Note the first day of each period.
15. **Live.** Turn rollover on from the current period on. Then change the amount for a later period only. The website shows it there, the old amount before and after it, and rollover still on in all of them.
16. **Live.** Change the amount from the current period on, then the account from a later one on. Every later entry has the new amount, and the account changes only from its date on.
17. **Live.** Delete one later period, then from an earlier one on, across the gap. Only the periods before are left. Then create: it's refused. Then delete `whole_budget`: the tag has no budget.
18. **Live, only with the maintainer's yes,** as the live test rules allow test accounts only: create a budget for all accounts on the test tag, change it to one test account and back, and delete it. Until this has passed, both write tools refuse all accounts and say why.
19. **Live.** After every write, all other budgets are the same as in the copy saved before check 12.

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

`Test / Run` stands for a test tag without a budget. Add Test Account B for the refusal in check 13 and the account change in check 16. Check 18 needs `BUXFER_WRITE_ACCOUNTS` set to `all`; put it back right after.
