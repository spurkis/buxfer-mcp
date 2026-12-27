# 0004: Tools that change repeating transactions

Status: Accepted, 2026-12-25. Amended the same day, after live probes: see [What the probes changed](#what-the-probes-changed). Amended 2026-12-27: a change no longer needs a question first, see [Which dates, when the person didn't say](#which-dates-when-the-person-didnt-say).

## Context

`list_repeats` only reads. Bookkeeping also needs repeats created, changed and deleted (rows 2.1, 2.3 and 2.4 of the [scope](../design.md#2-repeating-transactions-reminders), issue #42), with a limit on which ones the agent may touch, `BUXFER_WRITE_REPEATS`.

What makes repeats different from transactions:

- **A change can be for one date or for that date and all later ones.** Buxfer calls these `event` and `schedule_future`. Picking the wrong one is the likeliest mistake, and it shows only later. A third mode, `schedule_event`, takes the whole schedule, its past included.
- **A repeat may write transactions by itself.** Buxfer's `copyTransaction` box, off by default, is "Automatically add transaction on due date". With it off, a repeat seems to be only a reminder in the calendar and forecast. Adding the transaction is what people want a repeat for, and Buxfer itself now calls the feature repeats, not reminders. A common use is a fixed estimate each month, so the books can be closed, corrected once a statement gives the actual amounts.
- **A delete can't be undone.** Transactions can be restored for 45 days.
- **A repeat goes on acting,** like a rule: a wrong one does harm on every date.
- **Buxfer's answers say little.** The reply is a page, not a status, and a new repeat's id isn't in it. All three account fields of the form start on a real account. The edit form opens for any date, on the schedule or not, without an error.
- **Names aren't unique,** and are free text.

The routes are in [website-api.md](../website-api.md#repeating-transactions-website). The forms were read again for this design, without saving. What a save does in some cases is still **to confirm**, marked here, and each has a live check.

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
| `tags` | list | full names of existing tags; replaces the tags on every date, earlier ones included, and an empty list changes nothing |
| `period` | `day`, `week`, `month`, `year` | required to create |
| `every` | whole number, 1 to 31 | every 2 weeks is `period=week`, `every=2`. Left out when creating: 1 |
| `start_date` | YYYY-MM-DD, today or later | the first date. Required to create. In a change, the date to move to: that one date, or that date and the schedule after it |
| `stop_date` | YYYY-MM-DD or `never` | `never` removes it. Not before the first date the change is for |
| `auto_add` | true or false | whether Buxfer adds the transaction by itself on each date. Left out when creating: **true**, unlike Buxfer's form. `false` makes a reminder only |
| `email_alert` | true or false | whether Buxfer emails the person on each date. Left out when creating: false |

- `period`, `every`, `stop_date`, `auto_add`, `email_alert` and `tags` belong to the whole repeat, so they are refused with `one_date`.
- **A new repeat adds its transactions** unless `auto_add=false`, and the tool's description says so. Every answer says whether the repeat adds transactions by itself. A change never turns it on or off unless asked. `/apix/reminders` doesn't show this or the alert, so both are read from the edit form, and a change posts them back as they were.
- Buxfer's repeats have no memo, URL or status, so there are no arguments for them.

### `delete_repeat`

`delete_repeat(repeat_id, apply_to, date="")`, with `apply_to` and `date` as above.

- `one_date` skips that date and keeps the rest.
- `this_and_future` from the next date deletes the repeat. From a later date it ends the repeat before that date.
- **One repeat per call.** Bulk delete is out of scope (row 2.5), and as this can't be undone, each delete gets its own approval in the app.

### Dates

`date` must be the repeat's next date (`nextExecution`) or a later one that Buxfer's own calendar shows, or nothing is sent. The server has to check this, as Buxfer opens the form for any date.

The calendar is a web page, `/reminders`, one month at a time, whose entries link to `/reminder?id=&eventDate=`. The server reads only those links, never the rest of the page, and up to 12 months ahead (that it goes past two months is to confirm). A date without a link is refused, so a changed page stops the write. Working the dates out ourselves would mean guessing at skipped and moved dates, and at the ends of short months.

### Transactions already added

Once Buxfer has added a transaction, it is an ordinary one: correct it with `save_transaction`, under the `transactions` limits. `save_repeat` changes only dates to come, such as a new estimate from the next date on. The tool descriptions say so. Seen live on 2026-12-26 (check 15): after one was corrected, the repeat had its old amount and the same next date, and changing and then deleting the repeat left the corrected one as it was. The forms of the repeat's later dates weren't opened.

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
2. **Always set all three account fields.** Each starts on a real account. The ones the type doesn't use are blanked, and an account that wasn't asked for and isn't the repeat's own is never posted.
3. **Change only what was asked.** A change starts from Buxfer's filled form. Its `startDate` is the date asked for, not the repeat's start, and is posted as it came unless `start_date` moves it.
4. **Never send `schedule_event`,** Buxfer's "All events in this schedule". It hasn't been tried, and may reach into the past.
5. **Never send twice.** After Buxfer accepts, every failure is a ⚠️ that says to look with `list_repeats` first.
6. **No past dates.** With `auto_add`, Buxfer might add the past transactions at once. Record those with `save_transaction`.
7. **Say when there's a twin.** If a repeat with the same name, amount, account and schedule was there already, the answer to a create says so.
8. **Tell the agent to ask.** The tool descriptions say that when the person didn't say which dates they mean, ask. Since 2026-12-27 only `delete_repeat` says so: see [below](#which-dates-when-the-person-didnt-say).

### What is read back

`/apix/reminders` is read before and after every write, and the two are compared by id:

- **Create:** exactly one new id, with every field as asked, and the two boxes from its edit form. None, or more than one, is a ⚠️. The list may stop at some number of repeats (none seen, to confirm); a new one past it would get this ⚠️ too.
- **Change from a date on:** the edit form of each part changed is read again and compared, and so is one for a date about 12 months ahead, in case a part was missed. The date before the first one changed must be as it was, tags aside. The id stays the same.
- **Change to one date:** the form for that date is read again and compared, and the date next to it must be as it was. The calendar must show the same dates, but for the one moved. The answer says that only this date changed.
- **Delete:** the repeat is gone from the list; or it is still there, and the calendar no longer shows the date skipped, or any date from the one it ends at.
- **Any other repeat that changed** is named in a ⚠️. The write isn't sent again or undone.

The answer shows each repeat in the format of `list_repeats`, before and after for a change, with Buxfer's text quoted. `list_repeats` itself needs both accounts of a transfer and "no amount" for a blank one. The audit log gets the ids, field names, `apply_to` and the result.

### Order of work

1. **Limit, create and delete:** `BUXFER_WRITE_REPEATS`, `save_repeat` for new ones, `delete_repeat`, and the `list_repeats` fixes. Delete comes with create so that live tests can clean up.
2. **Change:** `repeat_id`, `apply_to` and `date` in `save_repeat`. Before writing it, dev has the to-confirm checks run on a throwaway test repeat, and corrects this design's guesses in `website-api.md`.

### What the probes changed

Live probes on test repeats, 2026-12-25, answered most of what was to confirm. The facts are in [website-api.md](../website-api.md#repeating-transactions-website).

- **A repeat comes in parts,** all under one id. Skipping or changing one date, or changing the dates from a later one on, splits it. A save or a delete reaches only the part that has its date, so `this_and_future` sends one for each part, at most 12 per call. Every part is checked against the limits before the first save. If a later part fails, the answer says from which date to call again; parts that are already as asked aren't sent again.
- **Tags are shared by all parts.** One date can't have its own, so `tags` is refused with `one_date`. From a later date on, they change on the earlier dates too, and the answer says so. So new tags need every part inside the limits, whichever dates the change is for, and are refused while a limit is set and there are more than 12 parts.
- **A date that is a part of its own can't be changed again here.** That is one already changed by itself, the only one left, or one between two such dates. Buxfer has only its `schedule_event` form for it, which this server doesn't send (safeguard 4). `one_date` refuses it. `this_and_future` changes the rest and names the dates it left. `delete_repeat` works on it.
- **`period`, `every`, `start_date` and `stop_date` are refused when later dates are in another part,** as only one part would change.
- **What lies more than 12 months ahead can't be seen,** as the calendar isn't read further. A date skipped or changed by itself out there starts a part that the server doesn't know of: it isn't changed, and new tags reach it without a check against the limits. When a repeat has an end, the answer says how far it looked. Moving or removing an end is refused when it's too near the edge to tell whether dates follow.
- **A move stays between the neighbouring dates,** at both ends for one date, and after the date before it for a date and all later ones.
- **The calendar must be readable for every change,** the next date's too: it shows the parts.

### Which dates, when the person didn't say

Decided by the maintainer, 2026-12-27, after agents told to ask mostly didn't ([issue 71](https://github.com/spurkis/buxfer-mcp/issues/71)).

- **A change to a repeat goes from the next date on,** without a question: that's what people mean by it. The agent sends `this_and_future` without `date`, and its reply says from which date on it changed. `apply_to` stays required, so the call and the app's approval show which dates it's for.
- **Transactions already added are never changed by it.** The server sends only dates from the next one on, and refuses earlier ones. Changing past transactions takes the person's own request, with `save_transaction`.
- **A change to an added transaction is for that one only.** It never reaches the repeat.
- **A delete still asks,** as it can't be undone.

## Rejected

- **A default for `apply_to`.** Either one is silently wrong half the time. A refusal costs one more call. Since 2026-12-27 the agent picks `this_and_future` when the person didn't say, but the server still has no default, so the call and the app's approval show the choice.
- **Buxfer's words, `event` and `schedule_future`.** They don't say what they do.
- **A third choice for the whole schedule** (`schedule_event`). For dates still to come it does the same as `this_and_future` without a date. For past ones, what it does to transactions already added is unknown.
- **Leaving out `auto_add`.** The person would have to tick the box in Buxfer for every repeat meant to add transactions, and the scope is all fields.
- **`auto_add` off unless asked for,** as on Buxfer's form. Safer against a mistake, but a request for a monthly bill would quietly make a reminder that never reaches the books.
- **Refusing `auto_add` unless `transactions` is on too.** Rules also change transactions with only `rules` on, and the account limit already holds.
- **Separate tools for one date and for the rest.** Four tools with nearly the same arguments, and easier to mix up than one required choice.
- **`delete_repeats` with a list,** like `delete_rules`. One date makes sense for one repeat only, and bulk delete is out of scope.
- **Only whole-repeat changes, with no one-date option.** Smaller, but a one-off change to a bill is an everyday need, and the agent would change the whole repeat to get it.
- **Creating through the transaction Add form.** It drops the tags.
- **Let a tag outside the limit stay on a repeat.** Easier to edit, but the agent could then set how often and how much is booked under a tag it may not use.
- **`BUXFER_WRITE_REPEATS` by id only.** Safer, as names can be shared, but ids are hard to find and can't cover a new repeat.
- **Repeats without an amount.** Buxfer allows it, but the result on the date is unknown. One that has no amount already keeps it that way when other fields change.

## Consequences

- An agent can keep a set of repeats up to date, inside limits it can't change.
- Correcting the same date twice, or changing one of its dates and then the date between two such ones, has to be done in Buxfer until its `schedule_event` form has been tried.
- Changing the whole repeat and changing one date can't be confused by leaving something out.
- An agent that has to ask "which dates?" before a delete is slower by one question.
- `auto_add` lets one approved call write to the books for years. The app's approval, the answer and the repeat, account and tag limits are what guard it.
- `list_repeats` can't say which repeats add transactions by themselves, as that takes one form per repeat.
- With deletes off, a stop date can still end a repeat. The repeat's record stays, and overwriting isn't deleting, as with rules.
- Everything rests on forms Buxfer can change. The checks stop the write, and someone has to update the code.

## Acceptance checks

Checks 1 to 12 use a fake Buxfer. The rest are live, on test accounts and test tags only, with the settings under [Live set-up](#live-set-up).

1. Call `save_repeat` with `repeat_id` and no `apply_to`, with `apply_to` but no `repeat_id`, with `one_date` and no `date`, and with `one_date` and `auto_add` or `tags`. Each is refused, names the argument, and sends nothing.
2. Pass an unknown argument, `apply_to=all`, `period=fortnight`, `every=0`, `every=32`, `amount=0`, a past `start_date` and a `stop_date` before the start. Each is refused and sends nothing.
3. With `BUXFER_WRITE_REPEATS` set to a name, a pattern and an id in turn: create, change, rename and delete succeed only as the limits table says. A rename is refused when either name is outside the limit, and two repeats with one allowed name are both allowed.
4. With only ids listed, creating is refused, and the refusal says why.
5. A repeat with an allowed name but an account outside the limit is refused; so is one with a tag outside it, even if the change is only to the amount, and one whose account can't be read.
6. A transfer with one account outside the limit is refused, on either side.
7. With `BUXFER_ALLOW_DELETE=no`, both kinds of `delete_repeat` are refused, and changing still works.
8. An empty `BUXFER_WRITE_REPEATS` stops every tool, and so does `BUXFER_WRITE_REPEAT`.
9. A form without `accountId`, or for another repeat, date or mode, stops the write before it is posted. The posted fields never hold an account that wasn't asked for, whatever the form started on, nor the mode `schedule_event`. A create posts `copyTransaction` on unless `auto_add=false`, and a change that leaves `auto_add` out keeps it as it was, on or off.
10. The save is accepted, then the read-back fails, finds no new repeat, finds two, or finds another repeat changed. Each answer starts with ⚠️ and says not to send it again. An unclear answer to the save itself is an ❌ that says it may have gone through.
11. A `date` that is past, or that the calendar has no link for, is refused. So is every later date when the calendar page can't be read.
12. Hostile text in a repeat's name, account and tags stays quoted in every new answer (`tests/test_marking.py`), and the audit log holds no name, amount or date.
13. **Live.** Ask to create a repeat with a name outside `BUXFER_WRITE_REPEATS`, then one on the test account left out, then one with the test tag left out. Each refusal names its setting, and `/apix/reminders` is unchanged.
14. **Live.** Create an expense every month from a date next month, with a test tag, and a transfer between the two test accounts every 2 weeks. Each reads back as asked, on Buxfer's website too.
15. **Live.** Create two daily repeats that start today, one without giving `auto_add` and one with `auto_add=false`. Look at once and the next day: only the first adds transactions. Note their status and tags. Then change one's amount with `save_transaction`: the repeat and its later dates keep the old amount. Change the repeat's amount from the next date on, then delete the repeat: the transactions already added stay as they were.
16. **Live.** Change the amount for the next date only. The website shows the new amount on that date and the old one on the next, and the repeat itself is unchanged.
17. **Live.** Do the same for the date after the next one. The next date keeps the old amount. Then move another date by two days: the calendar shows it there only, and the other dates stay. Change the first one again: it's refused.
18. **Live.** Change the amount and tag from the next date on. Every date to come has them, and the id is the same. Then change the tag from a later date on: the earlier dates have it too, and the answer says so.
19. **Live.** Change the amount from a later date on. Earlier dates keep the old one. Skip a date, change another by itself, and change the amount from the next date on: every date has it but the one changed by itself, which the answer names.
20. **Live.** Skip the next date, then a later one. Only those dates are gone.
21. **Live.** Create a monthly repeat that starts on the 31st. Note the date it gets in a shorter month. Read the calendar 12 months ahead: it has the repeat's date there.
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

`RUN` is the run's name, such as `Test E2E 1224a`; no repeat may start with it beforehand. Test Account B is left out for check 13 only, then added for the transfer in check 14. Delete every test repeat the same day, except those of check 15, which go the next day. Then look for transactions with the run's name, and delete them. Turn `transactions` on for that and for the correction in check 15.
