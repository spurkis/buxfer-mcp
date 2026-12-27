# 0005: Tools that change budgets

Status: Accepted, 2026-12-25. Amended 2026-12-26: [budgets for all accounts](#budgets-for-all-accounts)

## Context

`list_budgets` only reads. Budgets also need to be created, changed and deleted (rows 5.1, 5.3 and 5.4 of the [scope](../design.md#5-budgets), issue #43), for one period or all future ones.

A live probe on a test tag, 2026-12-25, settled most of how Buxfer behaves; the facts are in [website-api.md](../website-api.md#budgets-website). What shapes this design:

- **A tag has one budget at a time.** Saving a second one, on another account too, replaces the first and all its periods. Buxfer answers OK and says nothing about it.
- **A budget is a row of entries** under one id. Each entry is a run of periods with its own amount, account and rollover. Changing or deleting one period, or from a later one on, splits an entry. A save or a delete reaches one entry only.
- **The edit form hides that rollover is on.** Posting it as it came turns rollover off. Only the tag's list of entries shows it.
- **The form takes its values from the entry, not the date,** and opens for dates that no period starts on.
- **A budget is a target.** It changes no transaction and no balance, so a wrong one misleads the person but doesn't damage the books. Still, a delete can't be undone.

A second probe the same day saw a budget that hasn't started, one that has ended, and income, weekly, fortnightly and yearly ones.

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
| `date` | YYYY-MM-DD | the first day of a period. Only with `apply_to`: required with `one_period`; with `this_and_future`, left out means the current period, or the budget's next one if it has none now (not started, or this period was deleted); the answer gives the date used |
| `amount` | number, more than 0 | per period. Required to create |
| `account_id`, `account_name` | text | one account, or `account_id=all`. Left out when creating: all accounts |
| `rollover` | true or false | whether what is left moves on to the next period. Left out when creating: false |
| `period` | `week`, `two_weeks`, `month`, `year` or `once` | required to create; create only |
| `budget_type` | `expense` (default) or `income` | create only |
| `start_date` | YYYY-MM-DD | create only, not before the first of this month, and for a month not after the 28th. Left out: Buxfer's own start, the first of this month |

- **Creating never replaces.** If the tag has a budget, even one that has ended, a create is refused and the budget is shown. The refusal says to change it with `apply_to`, or to delete all of it first.
- **A change without a budget is refused** too, so a call can't do the other thing by mistake.
- **The tag, type, period and start can't be changed.** For another period, delete the whole budget and create a new one; its past targets are then lost, and the tool description says so. A tag's name is changed with `save_tag`, and its budget follows.
- **`this_and_future` means every later period,** those changed by themselves included. The answer names each entry it changed, with its old values, so that a special month can be set again.
- **Every answer says** the account, the period and the rollover, so that a value left out is seen.

### `delete_budget`

`delete_budget(tag, apply_to, date="")`. `apply_to` is required, and so is `date` unless it is `whole_budget`: nothing is left to a default, as a delete can't be undone.

- `one_period` removes that period, and keeps those before and after.
- `this_and_future` removes the period and every later one. Earlier ones stay, as history.
- `whole_budget` removes all of it, past periods included. It takes no `date`. Every entry's form is read first, however many there are. If one can't be read, nothing is deleted.

**One budget per call,** as it can't be undone and each should get its own approval in the app. The answer shows every entry it touched as it was, account included.

**A removed period can't be put back here.** While the tag still has a budget, a create is refused, and a change reaches only periods the budget has. So a budget that was cut short can't be continued without deleting all of it, its history too. The tool description and the answer say so.

### Dates

`date` must be the first day of the current period or a later one that the budget has, or nothing is sent. Past periods are history: change those in Buxfer. The form doesn't check the date, so the server works out the periods from the entry's first date and its period, up to its last date. A date in the middle of a period is refused, and the refusal gives that period's first day. Where the server can't tell (a custom period, or a monthly start after the 28th), only an entry's own first date is taken.

### Entries

- The server reads the entry list, picks the entry that has the date, and asks for the form with **that entry's `eventId`**.
- `this_and_future` sends one save or delete for the entry that has the date, and one for each later entry. An entry already as asked isn't sent. The list is read again after each one, as the `eventId` can change.
- **Every form is read before the first delete.** A form that isn't as expected for any of the entries stops the call while nothing has changed. Each is read again right before its own post.
- **Last entry first,** so that after a clear refusal part-way the same call can be made again.
- **Once Buxfer has accepted any of them, the answer is never an ❌.** It's a ✅ (🗑️ for a delete) only when every entry was done and read back as asked, and otherwise a ⚠️. After a stop part-way it lists the entries done, unclear and not sent. After a clear refusal, or a lost connection before the next one was sent, it says that the same call finishes the rest. After an unclear answer, a list that can't be read between two posts, or a form that Buxfer refuses or that isn't as expected, it says to look with `list_budgets` first.
- **At most 12 posts per call,** counting only entries still to be sent. With more, nothing is sent, and the refusal names a later date to begin from.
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
- **A budget for all accounts needs every account allowed.** With `BUXFER_WRITE_ACCOUNTS` set to some accounts it is refused, as a rule without an account filter is. The build must call `write_policy.all_accounts_allowed()` for this, as `write_policy.check` skips an empty account id. `all` or `*` there, or leaving the setting out, allows it; there is no new setting. The refusal says so, and that naming an allowed account works too.
- **An account that can't be read** stops the write, with accounts limited or not (safeguard 4).
- **No limit of its own.** There is no `BUXFER_WRITE_BUDGETS`: a budget has no name, and the tag already says which one is meant.

### Safeguards

1. **Three signs that a tag has no budget.** A create goes on only if all three hold:
   - `/apix/budgets` has no budget for the tag.
   - The tag's own list, `GET /budget/edit?tagId=`, gives Buxfer's known "no budget" error. A list, or any other answer, refuses. The error is a general one, so it proves little by itself, but a list proves that there is a budget.
   - Buxfer's wizard gives its last step for the tag, not the budget list.

   **For a budget that has ended or hasn't started,** `/apix/budgets` has nothing, but the other two signs show it (second probe, 2026-12-25). If all three missed one, the create would wipe it, and the read-back couldn't tell. So checks 14 and 19 must pass with the real tool before it is merged.
2. **Never post rollover as the form has it.** `isRolledOver` is always sent, as asked, or else as the entry list shows it. No Rollover column counts as off only when the headers are exactly the other ones we know. An unknown header, or a cell that is neither ticked nor empty, stops the write.
3. **Check the form.** It must be for that budget, tag, entry and mode, have every field we expect, and show the amount that the list has for the entry, or the write stops.
4. **Know the account.** The form's account list must have exactly one choice selected. Nothing selected stops the write, except in the two forms described [below](#budgets-for-all-accounts): for all accounts, and for an archived one.
5. **Change only what was asked.** Every other field is posted as Buxfer's form had it, with the year added to dates that lack it.
6. **`schedule_all` only for `whole_budget`,** and never Buxfer's Delete All link.
7. **Never send an accepted post again.** After Buxfer accepts, every failure is a ⚠️, and the server itself never retries a post. What the answer tells the agent to do is under [Entries](#entries); for a create or a single entry, it is to look with `list_budgets` first.
8. **Never create a tag.** The form takes a tag's name, so an unknown one is refused before the form is opened.
9. **Tell the agent to ask.** The tool descriptions say that when the person didn't say which periods they mean, ask.

### What is read back

The tag's entry list is read again after every write, and the form of each entry written:

- **Create:** the tag has one entry, with every field as asked.
- **Change:** each period from the date on (or only that one) has the new values, and every other entry is as it was.
- **Delete:** the periods asked for are gone, and every other one is as it was. With nothing left, the three signs of safeguard 1 are used.
- **Other tags:** the budgeted amounts in `/apix/budgets` are compared before and after, and any that changed is named in a ⚠️. Spending isn't compared, as it changes by itself. A parent tag is left out, as its total may include this one (to confirm).

The answer shows entries in the format of `list_budgets`, before and after for a change, with Buxfer's text quoted. The audit log gets the ids, field names, `apply_to` and the result.

### Budgets for all accounts

This is Buxfer's default: its wizard starts with the account blank. Seen live, a budget saved that way, or changed to "No account", comes back with an edit form that has no account selected, no "No account" choice and a blank `accountId`.

- **Exactly that form counts as all accounts,** so with accounts limited such a budget is refused. Any other form without a selected account stops the write, except an archived account's.
- **With every account allowed** it can be created, changed and deleted. A change that doesn't ask for another account posts the blank as it came, as Buxfer's own form does.
- **An archived account looks different:** the field has its id, though it isn't among the choices, and "No account" is offered. So such a budget is known by its account's id. It can be changed and deleted when the limit has that id, or allows every account. A limit by name doesn't match it, as `/apix/accounts` leaves archived accounts out.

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
- **Refusing every budget without an account.** It would leave out Buxfer's default kind of budget.
- **`delete_budgets` with a list.** Bulk delete isn't in scope, and a period makes sense for one budget only.

## Consequences

- An agent can keep budgets up to date, within limits it can't change, and can't wipe one out by creating another.
- A period that was deleted can't be put back, and a budget that has ended or was cut short can't be continued. Either blocks a new budget on its tag until all of it is deleted, history included.
- With accounts limited to some, budgets for all accounts can't be managed here.
- With writes on and no limits, an agent can change every budget. The README will say to set `BUXFER_WRITE_TAGS`.
- Reading a budget's accounts takes a request per entry.
- Everything rests on forms Buxfer can change. The checks stop the write, and someone has to update the code.

## Acceptance checks

Checks 1 to 11 use a fake Buxfer. The rest are live, on test accounts and a test tag only.

1. Call `save_budget` with `date` and no `apply_to`, with `one_period` and no `date`, with `apply_to` and `period`, and with `apply_to` and nothing to change; and `delete_budget` with `whole_budget` and a `date`, and with either other choice and no `date`. Each is refused, names the argument, and sends nothing.
2. Pass an unknown tag, `amount=0`, `period=day`, `apply_to=all`, a `start_date` before this month, a past `date`, one in the middle of a period, and one after the budget's end. Each is refused and sends nothing. A change with `this_and_future` and no `date`, where the current period was deleted, starts at the next one and says so.
3. Create where the tag has a budget now, where it has one that ended, and where any one of the three signs says there is a budget, or gives an answer we don't know. Each is refused, and nothing is posted.
4. With a tag outside `BUXFER_WRITE_TAGS`, create, change and delete are refused. So are they with an account outside `BUXFER_WRITE_ACCOUNTS`, old or new, on any entry touched. So is a budget for all accounts, to create, change or delete, or a change to all accounts. With `BUXFER_WRITE_ACCOUNTS` unset, `all` or `*`, it is allowed.
5. With `BUXFER_ALLOW_DELETE=no`, every `delete_budget` is refused, and changing still works. With `budgets` missing from `BUXFER_WRITES`, both write tools are refused.
6. Rollover is on and only the amount changes: `isRolledOver=on` is posted, though the form shows it off. With no Rollover column and only known headers, `off` is posted. With an unknown header, or an unknown cell in the column, nothing is posted.
7. A form without an expected field, or for another budget, tag, entry or mode, or with another amount than the list's, stops the write before it is posted. So does an account list with nothing selected, with no limits set. `whole_budget` with one unreadable form among 13 deletes nothing.
8. `this_and_future` over three entries sends three posts, the last entry first, each with its own `eventId`. If Buxfer plainly refuses the second, the answer is a ⚠️ that lists what was done, and the same call then finishes the rest without posting the first again. If the second gets an unclear answer, or the list can't be read after the first, the answer is a ⚠️ that says to look first. With 13 entries to send, nothing is sent; with 13 of which one is already as asked, 12 are.
9. The only save is accepted, then the read-back fails, or finds another entry or another tag's budget changed. Each answer starts with ⚠️ and says not to send it again. An unclear answer to the first post is an ❌ that says it may have gone through.
10. Hostile text in a tag's and an account's name stays quoted in every new answer (`tests/test_marking.py`), and the audit log holds no name, amount or date.
11. `list_budgets` without `tag` answers as before, with the public API fallback too.
12. **Live.** Try to create a budget on a test tag left out of the limit, then on the test account left out. Each refusal names its setting, and `/apix/budgets` is unchanged.
13. **Live.** Create a monthly budget on one test account, without `rollover`. It reads back as asked, on Buxfer's website too. Create one again, on the other test account: it's refused, and the first is unchanged.
14. **Live, before the create tool is merged.** On an unused test tag, create a budget that starts next month. Read each of the three signs by itself and note what it says. Then create again: it's refused, and the first is unchanged.
15. **Live.** On an unused test tag, create one of each other period, one for income, and one with rollover on, each deleted with `whole_budget` before the next. Each reads back as asked. Note the first day of each period.
16. **Live.** Turn rollover on from the current period on, and note the amounts carried over in later periods. Then change the amount for a later period only. The website shows it there, the old amount before and after it, and rollover still on in all of them. The carried amounts differ only by what the change explains.
17. **Live.** Change the amount from the current period on, then the account from a later one on. Every later entry has the new amount, and the account changes only from its date on. Then delete one later period, and from an earlier one on, across the gap. Only the periods before are left. Then create: it's refused. Then delete `whole_budget`: the tag has no budget.
18. Done live once, 2026-12-26 (Toronto time), with the maintainer's yes, and passed. It isn't to be repeated: live tests use test accounts only.
19. **Live, before the create tool is merged.** With Buxfer's own forms, create a monthly budget that started last month and delete it from this month on, so that it has ended (Buxfer accepts a start in the past, the tool doesn't). Read each of the three signs by itself and note what it says. Then create again: it's refused, and the old one is still listed. Delete `whole_budget`.
20. **Live.** After every write, all other budgets are the same as in the copy saved before check 12.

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

`Test / Run` stands for a test tag without a budget. Add Test Account B for the refusal in check 13 and the account change in check 17.
