# 0004: Tools that change repeating transactions

Status: Accepted, 2026-12-25

## Context

`list_repeats` only reads. Bookkeeping also needs repeats created, changed and deleted (rows 2.1, 2.3 and 2.4 of the [scope](../design.md#2-repeating-transactions-reminders), issue #42), with a limit on which ones the agent may touch, `BUXFER_WRITE_REPEATS`.

What makes repeats different from transactions:

- **A change can be for one date or for that date and all later ones.** Buxfer calls these `event` and `schedule_future`. Picking the wrong one is the likeliest mistake, and it shows only later.
- **A delete can't be undone.** Transactions can be restored for 45 days.
- **A repeat goes on acting,** like a rule: a wrong one does harm on every date.
- **Buxfer's answers say little.** The reply is a page, not a status, and a new repeat's id isn't in it. The form starts on a real account.
- **Names aren't unique,** and are free text.

The routes are in [website-api.md](../website-api.md#repeating-transactions-website). They were tried on test accounts, but some details weren't recorded; those are marked **to confirm** here, and each has a check.

## Decision

Two tools, both website only, with no public API fallback. They use the write lock that `save_transaction` uses, the pacing gate and the audit log.

### `save_repeat`

Without `repeat_id` it creates; with it, it changes only the fields given.

| Argument | Type | Notes |
| --- | --- | --- |
| `repeat_id` | text | from `list_repeats` |
| `apply_to` | `one_date` or `this_and_future` | required with `repeat_id`, refused without it. **No default** |
| `date` | YYYY-MM-DD | the date the change is for. Required with `one_date`. With `this_and_future`, left out means the next date, so every date still to come |
| `description` | text | the repeat's name. Required to create |
| `amount` | number, more than 0 | required to create |
| `transaction_type` | `expense` (default), `income`, `refund`, `transfer` | |
| `account_id`, `account_name`, `from_account_id`, `to_account_id` | text | as in `save_transaction` |
| `tags` | list | full names of existing tags; replaces the tags, and an empty list changes nothing |
| `period` | `day`, `week`, `month`, `year` | required to create |
| `every` | whole number, 1 or more | every 2 weeks is `period=week`, `every=2`. 1 when creating |
| `start_date` | YYYY-MM-DD | required to create, today or later |
| `stop_date` | YYYY-MM-DD or `never` | `never` removes it. Not before the first date the change is for |

- `period`, `every`, `start_date` and `stop_date` describe the schedule, so they are refused with `one_date`.
- Buxfer's repeats have no memo, URL or status, so there are no arguments for them. Alert, due-date and other form fields the tool doesn't offer are posted as the form had them.

### `delete_repeat`

`delete_repeat(repeat_id, apply_to, date="")`, with `apply_to` and `date` as above.

- `one_date` skips that date and keeps the rest.
- `this_and_future` from the next date deletes the repeat. From a later date it ends the repeat before that date.
- **One repeat per call.** Bulk delete is out of scope (row 2.5), and as this can't be undone, each delete gets its own approval in the app.

### Dates

`date` must be the repeat's next date or a later one on its schedule, or nothing is sent. The server works the dates out from `nextExecution`, `periodUnit` and `periodSize`, and stops at `stopDate`. How Buxfer moves the 29th to 31st in a shorter month is to confirm; until it is, only the next date is accepted for a monthly or yearly repeat that starts on one of those days. The form must then come back for the same repeat, date and mode, or the write stops.

### Limits

Every check passes before the form is posted, and for a change both the repeat as it is now and as it would be must pass:

| Setting | Create | Change | Delete or skip |
| --- | --- | --- | --- |
| `BUXFER_WRITES` | must turn on `repeats` | same | same |
| `BUXFER_WRITE_REPEATS` | the new name | the old and the new name | the name |
| `BUXFER_WRITE_ACCOUNTS` | every account on it | every account, old and new | every account |
| `BUXFER_WRITE_TAGS` | every tag on it | every tag, old and new | every tag |
| `BUXFER_ALLOW_DELETE=no` | | | refused, one date included |
| `BUXFER_ALLOW_RECONCILE` | no effect: a repeat has no status | | |

- **They add up:** a repeat must pass all of them. None makes up for another.
- **`BUXFER_WRITE_REPEATS` matches like `BUXFER_WRITE_ACCOUNTS`:** whole names, `*` patterns or ids, ignoring case; unset, `all` or `*` means every repeat; an empty value stops every tool. An entry of digits only is an id, never a name. A name with a comma needs a pattern or the id.
- **An id covers that repeat whatever its name,** a rename included. A new repeat has no id yet, so with only ids listed, creating is refused.
- **A name allows every repeat that has it,** as names aren't unique. The account limit is the stronger one, and the README will say so.
- **Tags are stricter here than on transactions,** where a tag outside the limit may stay. A repeat puts its tags on every future transaction, so it follows the rules' version: all its tags must be allowed.
- **An account that can't be read** counts as not allowed when accounts are limited. So does a missing one, except the empty side of a one-sided transfer.
- The setting is accepted from the PR that adds the first of these tools. Until then it stays refused as unknown.

### Safeguards

1. **Read first.** Fetch `/apix/reminders`, find the repeat, check the limits, then get the form. A form that lacks an expected field, or is for another repeat, date or mode, stops the write.
2. **Always send the account.** The Add form starts on a real one. A form's account that wasn't asked for and isn't the repeat's own is never posted.
3. **Change only what was asked.** A change starts from Buxfer's filled form.
4. **Never send twice.** After Buxfer accepts, every failure is a ⚠️ that says to look with `list_repeats` first.
5. **No past dates on create.** Buxfer might add the past transactions at once (to confirm). Record those with `save_transaction`.
6. **Say when there's a twin.** If a repeat with the same name, amount, account and schedule was there already, the answer to a create says so.
7. **Tell the agent to ask.** The tool descriptions say that when the person didn't say which dates they mean, ask.

### What is read back

`/apix/reminders` is read before and after every write, and the two are compared by id:

- **Create:** exactly one new id, with every field as asked. None, or more than one, is a ⚠️.
- **Change from a date on:** the repeat has the new fields. If Buxfer made a second repeat instead and ended the first (to confirm), both are shown, with the new id. If `BUXFER_WRITE_REPEATS` lists the old id only, the answer says that the new one isn't covered.
- **Change to one date:** the one-date form for that date is read again and compared, and the repeat itself must be unchanged. The answer says "this date only".
- **Delete:** the repeat is gone; or it is still there with a later next date (one skipped) or an end before the date (ended).
- **Any other repeat that changed** is named in a ⚠️. The write isn't sent again or undone.

The answer shows each repeat in the format of `list_repeats`, before and after for a change, with Buxfer's text quoted. `list_repeats` itself needs both accounts of a transfer and "no amount" for a blank one. The audit log gets the ids, field names, `apply_to` and the result.

### Order of work

1. **Limit, create and delete:** `BUXFER_WRITE_REPEATS`, `save_repeat` for new ones, `delete_repeat`, and the `list_repeats` fixes. Delete comes with create so that live tests can clean up.
2. **Change:** `repeat_id`, `apply_to` and `date` in `save_repeat`. Before writing it, dev has the to-confirm checks run on a throwaway test repeat, and corrects this design's guesses in `website-api.md`.

## Rejected

- **A default for `apply_to`.** Either one is silently wrong half the time. A refusal costs one more call.
- **Buxfer's words, `event` and `schedule_future`.** They don't say what they do.
- **Separate tools for one date and for the rest.** Four tools with nearly the same arguments, and easier to mix up than one required choice.
- **`delete_repeats` with a list,** like `delete_rules`. One date makes sense for one repeat only, and bulk delete is out of scope.
- **Only whole-repeat changes, with no one-date option.** Smaller, but a one-off change to a bill is an everyday need, and the agent would change the whole repeat to get it.
- **Creating through the transaction Add form.** It drops the tags.
- **Let a tag outside the limit stay on a repeat.** Easier to edit, but the agent could then set how often and how much is booked under a tag it may not use.
- **`BUXFER_WRITE_REPEATS` by id only.** Safer, as names can be shared, but ids are hard to find and can't cover a new repeat.
- **Repeats without an amount.** Buxfer allows it, but the result on the date is unknown. One that has no amount already keeps it that way when other fields change.

## Consequences

- An agent can keep a set of repeats up to date, inside limits it can't change.
- Changing the whole repeat and changing one date can't be confused by leaving something out.
- An agent that has to ask "which dates?" is slower by one question.
- With deletes off, a stop date can still end a repeat. The repeat's record stays, and overwriting isn't deleting, as with rules.
- Everything rests on forms Buxfer can change. The checks stop the write, and someone has to update the code.

## Acceptance checks

Checks 1 to 12 use a fake Buxfer. The rest are live, on test accounts and test tags only, with the settings under [Live set-up](#live-set-up).

1. Call `save_repeat` with `repeat_id` and no `apply_to`, with `apply_to` but no `repeat_id`, with `one_date` and no `date`, and with `one_date` and `period`. Each is refused, names the argument, and sends nothing.
2. Pass an unknown argument, `apply_to=all`, `period=fortnight`, `every=0`, `amount=0`, a past `start_date` and a `stop_date` before the start. Each is refused and sends nothing.
3. With `BUXFER_WRITE_REPEATS` set to a name, a pattern and an id in turn: create, change, rename and delete succeed only as the limits table says. A rename is refused when either name is outside the limit, and two repeats with one allowed name are both allowed.
4. With only ids listed, creating is refused, and the refusal says why.
5. A repeat with an allowed name but an account outside the limit is refused; so is one with a tag outside it, even if the change is only to the amount, and one whose account can't be read.
6. A transfer with one account outside the limit is refused, on either side.
7. With `BUXFER_ALLOW_DELETE=no`, both kinds of `delete_repeat` are refused, and changing still works.
8. An empty `BUXFER_WRITE_REPEATS` stops every tool, and so does `BUXFER_WRITE_REPEAT`.
9. A form without `accountId`, or for another repeat, date or mode, stops the write before it is posted.
10. The save is accepted, then the read-back fails, finds no new repeat, finds two, or finds another repeat changed. Each answer starts with ⚠️ and says not to send it again. An unclear answer to the save itself is an ❌ that says it may have gone through.
11. A `date` that isn't on the schedule, is past, or is after the stop date is refused.
12. Hostile text in a repeat's name, account and tags stays quoted in every new answer (`tests/test_marking.py`), and the audit log holds no name, amount or date.
13. **Live.** Ask to create a repeat with a name outside `BUXFER_WRITE_REPEATS`, then one on the test account left out, then one with the test tag left out. Each refusal names its setting, and `/apix/reminders` is unchanged.
14. **Live.** Create an expense every month from a date next month, with a test tag, and a transfer between the two test accounts every 2 weeks. Each reads back as asked, on Buxfer's website too.
15. **Live.** Create one that starts today. Note whether Buxfer adds a transaction at once.
16. **Live.** Change the amount for the next date only. The website shows the new amount on that date and the old one on the next, and the repeat itself is unchanged.
17. **Live.** Do the same for the date after the next one. The next date keeps the old amount.
18. **Live.** Change the amount and tag from the next date on. Every date to come has them, and the id is the same (to confirm).
19. **Live.** Change the amount from a later date on. Earlier dates keep the old one. Note whether Buxfer makes a second repeat.
20. **Live.** Skip the next date, then a later one. Only those dates are gone.
21. **Live.** Create a monthly repeat that starts on the 31st. Note the date it gets in a shorter month.
22. **Live.** End a repeat from a later date, then delete each test repeat from its next date. They are gone, and every other repeat is the same as in the copy saved before the first check.

### Live set-up

The rules in [testing.md](../testing.md#live-tests) apply. Save all of `/apix/reminders` first, outside the repo, and compare it after every write. Then set:

```json
"env": {
  "BUXFER_WRITES": "repeats",
  "BUXFER_WRITE_REPEATS": "RUN *",
  "BUXFER_WRITE_ACCOUNTS": "Test Account A",
  "BUXFER_WRITE_TAGS": "Test",
  "BUXFER_REQUEST_DELAY": "3"
}
```

`RUN` is the run's name, such as `E2E 1224a`; no repeat may start with it beforehand. Test Account B is left out for check 13 only, then added for the transfer in check 14. A repeat may add transactions to the test accounts on its dates, so delete every test repeat the same day, and look for transactions with the run's name afterwards.
