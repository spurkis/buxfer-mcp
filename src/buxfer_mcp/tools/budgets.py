"""Budgets: list_budgets, save_budget and delete_budget. See docs/ADR/0005-budgets.md."""
import datetime

from .. import apix, audit, credentials, inputs, pacing, public_api, write_policy, writes
from ..app import READ_ONLY, WRITE, logger, tool
from ..formatting import Problem, answer, explain_sent, failure, fmt_amount, ident, name_of, quote
from ..inputs import number_text
from ..website import find_by_name, website_or_public, with_source
from ..writes import check_amount, web_date
from .tags import find_tag, tags_by_name

def amount_of(value):
    """The number inside a budget amount ({amountType, amount}) or a plain value."""
    return value.get("amount") if isinstance(value, dict) else value

def format_web_budget(b):
    amounts = b.get("amounts") or {}
    text = f"• {name_of(b, 'displayName' if b.get('displayName') else 'name')}\n"
    text += f"  Tag ID: {ident(b.get('id'))}\n"
    text += (f"  Budgeted: {fmt_amount(amount_of(amounts.get('budgeted')))}"
             f" | Spent: {fmt_amount(amount_of(amounts.get('activity')))}"
             f" | Available: {fmt_amount(amount_of(amounts.get('available')))}")
    if b.get("isOverlimit"):
        text += "\n  ⚠️ Over budget"
    return text

async def web_budgets():
    budgeted, _ = await apix.fetch_budgets()
    if not budgeted:
        return "ℹ️ No budgets found"
    return answer(f"📊 **Buxfer Budgets** ({len(budgeted)} total, this period)",
                  ["\n\n".join(format_web_budget(b) for b in budgeted)])

# A tag has one budget. It is a row of entries under one id, each a run of periods with its own amount, account and
# rollover. The list has all but the account and the type, which take one form per entry.

FORMS_MAX = 12  # entries whose forms a list reads, and posts per call
SHOWN_MAX = 100  # entries in a list

def is_current(entry):
    """Whether an entry has the current period or a later one."""
    return not entry["last"] or not entry["unit"] or apix.period_at({**entry, "start": entry["last"]}, entry["last"])[1] > datetime.date.today()

def account_text(details):
    if details["account_id"] == NO_ACCOUNT:
        return "no account named, so all accounts"
    if not details["account"]:
        return f"an account that Buxfer no longer lists, probably archived (ID {ident(details['account_id'])})"
    return f"account {quote(details['account'])} (ID {ident(details['account_id'])})"

def format_entry(entry, details=None):
    if entry["last"] == entry["start"]:
        when = f"for one period only, from {entry['start']}"
    else:
        every = entry["every"] if entry["unit"] else quote(entry["every"])
        when = f"{every} from {entry['start']}, " + (f"last period {entry['last']}" if entry["last"] else "no end")
    more = f" | {details['type']} | {account_text(details)}" if details else ""
    return f"• {fmt_amount(entry['amount'])} {when} | rollover {'on' if entry['rollover'] else 'off'}{more}"

async def budget_of_tag(ref):
    by_name, tags = await tags_by_name()
    tag = find_tag(by_name, tags, ref)
    entries = await apix.fetch_budget_entries(tag.get("id"))
    if entries is None:
        return answer("ℹ️ Buxfer shows no budget for this tag.", [f"Tag: {name_of(tag)}"],
                      "Buxfer gives the same answer when something goes wrong on its side.")
    details, unread = {}, 0
    for entry in sorted(entries, key=lambda e: (not is_current(e), e["start"]))[:FORMS_MAX]:
        try:
            details[entry["event_id"]] = await apix.fetch_budget_details(entry, tag.get("id"))
        except (apix.SessionError, pacing.BusyError):
            raise
        except ValueError as e:
            logger.warning(f"Couldn't read a budget entry's form: {type(e).__name__}")
            unread += 1
    return answer(f"📊 **Budget of one tag** ({len(entries)} {'entry' if len(entries) == 1 else 'entries'}, oldest first)",
                  [f"Tag: {name_of(tag)} (ID {ident(tag.get('id'))})",
                   *(format_entry(e, details.get(e["event_id"])) + ("" if e["event_id"] in details else " | type and account not read")
                     for e in entries[-SHOWN_MAX:])],
                  len(entries) > SHOWN_MAX and f"ℹ️ Only the last {SHOWN_MAX} entries are shown. The older ones are in Buxfer.",
                  len(entries) > FORMS_MAX and f"ℹ️ The type and account take a request per entry, so only {FORMS_MAX} were read.",
                  unread and f"⚠️ Buxfer's form for {unread} of them wasn't as expected, so their type and account are unknown.")

@tool(name="list_budgets", title="List budgets", annotations=READ_ONLY)
async def list_budgets(tag: str = "") -> str:
    """Get Buxfer budgets for the current period: each budget's tag, amount budgeted, spent and available. With tag (full name or ID), get that tag's own budget instead, past and future: each entry's amount, how often, first and last period, rollover, type and account. A tag has at most one budget, made of one or more entries. tag needs the Buxfer website session (sign_in)."""
    logger.info("Fetching budgets list")
    if not tag.strip():
        return await website_or_public(web_budgets, public_api.public_tx_budgets)
    return await writing(lambda: budget_of_tag(tag), "reading a budget")

async def writing(work, doing="writing a budget"):
    """Run a write, one save at a time (or a read that needs the website), and turn what goes wrong into an answer."""
    try:
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        async with writes.SAVING:
            return with_source(await work(), "website")
    except (apix.SessionError, write_policy.PolicyError) as e:
        return failure(e, "🔒")
    except (ValueError, apix.BuxferError) as e:
        return failure(e)
    except Exception as e:
        logger.error(f"Error {doing}: {type(e).__name__}")
        return failure(e)

# === WRITES (website only) ===

DELETE_ACTION = "/w/budget/delete"
PERIODS = {"week": ("1", "week", 1), "two_weeks": ("fortnight", "week", 2), "month": ("2", "month", 1),
           "year": ("3", "year", 1), "once": ("never", "", 0)}
MODES = {"one_period": "event", "this_and_future": "schedule_future", "whole_budget": "schedule_all"}
LOOK = "Look with list_budgets and the tag first."
OTHERS_NOTE = "⚠️ The budgets of other tags changed at the same time (in the data above). Tell the person."
NO_ACCOUNT = apix.NO_ACCOUNT  # a budget for all accounts

def check_account(account_id, name, hint=""):
    """Check an entry's account against the limits. None needs every account allowed: write_policy.check skips it."""
    if account_id in ("", NO_ACCOUNT):
        if not write_policy.all_accounts_allowed():
            raise write_policy.PolicyError(
                "A budget that names no account is for all accounts, and BUXFER_WRITE_ACCOUNTS allows only some "
                f"({write_policy.HOW_TO}). {hint}Nothing was changed.")
        return
    write_policy.check({account_id: name}, "budgets")

async def budgeted(tag, tags):
    """What /apix/budgets has budgeted this month: (whether it lists this tag, {tag id: (name, amount)} of the others).
    The tag's parents are left out, as their totals may include it."""
    items, _ = await apix.fetch_budgets()
    parents, own, by_id = set(), tag, {str(t.get("id")): t for t in tags}
    while own and str(own.get("id")) not in parents:
        parents.add(str(own.get("id")))
        own = by_id.get(str(own.get("parentId")))
    return (any(str(b.get("id")) == str(tag.get("id")) for b in items),
            {str(b.get("id")): (b.get("displayName") or b.get("name"), amount_of((b.get("amounts") or {}).get("budgeted")))
             for b in items if str(b.get("id")) not in parents})

def others_changed(before, after):
    """Rows for every other tag's budget that a write should have left alone and that isn't as it was."""
    return [f"Tag {ident(i)} {name_of({'name': (after.get(i) or before[i])[0]})}: budgeted "
            + " → ".join(fmt_amount(x[i][1]) if i in x else "none" for x in (before, after))
            for i in sorted(set(before) | set(after)) if before.get(i, (0, None))[1] != after.get(i, (0, None))[1]]

async def send(action, expected, token, fields):
    """Post a form, once. Without a clear answer, the error also says where to look."""
    if str(action).split("?")[0] != expected:
        raise apix.BuxferError("Buxfer's budget form goes somewhere unexpected; nothing was changed")
    try:
        await apix.post_form(action, token, fields)
    except apix.UnsureError as e:
        e.args = (f"{e} {LOOK}",)
        raise

def snapshot(entry, details=None):
    """An entry's values for the audit log (kept only with BUXFER_AUDIT_LOG_VALUES=on)."""
    return {k: str(v) if isinstance(v, datetime.date) else v
            for k, v in {**entry, **(details or {})}.items() if k not in ("budget_id", "event_id")}

# --- shared by changes and deletes ---

def find_period(entries, date):
    """The entry that has the period starting on this date. Problem for any other date, or a past period."""
    entry = next((e for e in reversed(entries) if e["start"] <= date), None)
    if not entry:
        raise Problem(f"The budget starts later, on {entries[0]['start']}. Nothing was changed")
    if not entry["unit"]:
        raise Problem("How often this budget repeats can't be told, so its periods can't either. The person can change it "
                      "in Buxfer. Nothing was changed", [format_entry(entry)])
    first, following = apix.period_at(entry, date)
    if entry["last"] and first > entry["last"]:
        raise Problem(f"The budget has no period on {date}. Nothing was changed", map(format_entry, entries))
    if following <= datetime.date.today():
        raise Problem("That period is past. Past periods are history: the person can change them in Buxfer. Nothing was changed")
    if entry["unit"] in ("month", "year") and entry["start"].day > 28 and date != entry["start"]:
        raise Problem("This budget starts after the 28th of a month, so the first days of its later periods aren't known. "
                      "The person can change it in Buxfer. Nothing was changed")
    if first != date:
        raise Problem(f"date must be the first day of a period, which is {first} for {date}. Nothing was changed")
    return entry

def cut(entry, first, last):
    """An entry from one period to another, or [] when there's nothing between."""
    return [{**entry, "start": first, "last": last}] if last is None or first <= last else []

class Unread(Problem):
    """The budget or the next form couldn't be read between two posts, or isn't as it was."""

async def reread(tag, date):
    """The entry with this period, read again: a write can change the others' ids."""
    try:
        entries = await apix.fetch_budget_entries(tag.get("id"))
        return next(e for e in reversed(entries or ()) if e["start"] <= date and (e["last"] is None or date <= e["last"]))
    except Exception as e:
        text, rows = explain_sent(e) if not isinstance(e, StopIteration) else ("the next entry is no longer in Buxfer's list.", [])
        raise Unread(f"the budget couldn't be read again: {text}", rows) from None

def part_done(error, tag, word, done, stopped, left, date, note=""):
    """The answer when Buxfer accepted one or more of the posts and a later one didn't go through. word: delete or change."""
    audit.done(matches=False)
    text, rows = explain_sent(error)
    unsure, past = isinstance(error, apix.UnsureError), word + "d"
    how = ("Don't call again before looking." if unsure else f"{LOOK} Don't call again before that." if isinstance(error, Unread)
           else f"To {word} the rest, make the same call again, with date={date}.")
    return answer(f"⚠️ {past.capitalize()} {len(done)} of {len(done) + 1 + len(left)} entries of this budget, then stopped: {text}\n\n{how}",
                  [f"Tag: {name_of(tag)}", *rows, f"{past.capitalize()} from the date on (as it was):", *done,
                   f"Unclear whether it was {past}:" if unsure else f"Not {past}:", stopped,
                   *(["Not sent:", *left] if left else [])], f"The date asked for: {date}.{' ' if note else ''}{note}")

async def each_entry(tag, steps, days, get_form, post, stopped):
    """Get and post a form for every entry in steps. days: the period to ask each form for. get_form(entry, day, step)
    checks it; post(form, step) sends it. None when all were sent, else what stopped(error, entries sent, n) makes of it."""
    for step, day in list(zip(steps, days))[1:]:  # a form we don't know must stop it before the first post, not after
        await get_form(step, day, step)
    for n, (step, day) in enumerate(zip(steps, days)):
        try:
            now = await reread(tag, day) if n else step
            if n and (now["start"], now["amount"]) != (step["start"], step["amount"]):
                raise Unread("Buxfer's list no longer has the next entry as it was.")
            try:
                form = await get_form(now, day, step)
            except (apix.SessionError, pacing.BusyError):
                raise
            except apix.BuxferError as e:
                if not n:
                    raise
                raise Unread(*explain_sent(e)) from None
            await post(form, step)
        except Exception as e:
            if not n:
                raise
            return stopped(e, n)
    return None

# --- create ---

def new_account(account_id, account_name, accounts):
    """(id, name) of the account asked for. NO_ACCOUNT for all of them: "all", or nothing given."""
    account_id, account_name = account_id.strip(), account_name.strip()
    if account_id and account_name:
        raise Problem("Give account_id or account_name, not both")
    if account_name:
        account_id = str(find_by_name(accounts, account_name, "account"))
    if account_id.lower() in ("", "all"):
        return NO_ACCOUNT, ""
    for a in accounts:
        if str(a.get("id")) == account_id:
            return account_id, a.get("name")
    raise Problem(f"No account with id {quote(account_id)} (see list_accounts)")

async def free_form(tag, listed, choices):
    """The form for a new budget, once three signs say that the tag has none. Buxfer replaces a tag's budget without a
    word, and only the second and third notice one that has ended or hasn't started. rows: what was found."""
    entries = await apix.fetch_budget_entries(tag.get("id"))
    form = await apix.fetch_budget_form(choices)
    if entries is None and form and not listed:
        return form
    if entries:
        raise Problem("This tag has a budget already (below, past periods included), and a tag has only one: Buxfer would "
                      "replace it. Nothing was changed. To change it, give apply_to. To start again, delete all of it "
                      "first with delete_budget and apply_to=whole_budget; that loses its past amounts",
                      [f"Tag: {name_of(tag)}", *map(format_entry, entries)])
    raise Problem("Buxfer's pages don't agree on whether this tag has a budget, and creating one would replace it. Nothing "
                  "was changed. Look in Buxfer", [f"Tag: {name_of(tag)}"])

async def website_create_budget(a):
    write_policy.check_on("budgets")
    amount, (code, unit, size) = check_amount(a["amount"]), PERIODS[a["period"]]
    start = None
    if a["start_date"].strip():
        web_date(a["start_date"])
        start = apix.parse_day(a["start_date"])
        if a["period"] == "month" and start.day > 28:
            raise Problem("A monthly budget can't start after the 28th, as some months are shorter")
    by_name, tags = await tags_by_name()
    tag = find_tag(by_name, tags, a["tag"])
    write_policy.check_tags([tag.get("name")], kind="budgets")
    account_id, account = new_account(a["account_id"], a["account_name"], await apix.fetch_items("accounts"))
    check_account(account_id, account, "Give account_id or account_name for a budget with one of those. ")
    first = await apix.fetch_budget_start()
    if start and start < first:
        raise Problem(f"start_date can't be before {first}, the first of this month")
    start = start or first

    listed, before = await budgeted(tag, tags)
    choices = {"startDate": start.isoformat(), "inputType": a["budget_type"], "tagName": tag.get("name"),
               "periodUnit": code, "budgetedAmount": amount}
    token, action, fields, html = await free_form(tag, listed, choices)
    same = all(fields.get(k) == v for k, v in choices.items() if k not in ("startDate", "budgetedAmount"))
    # The form has the first of this month as its start, whatever was asked for. The save takes another one
    if (not same or apix.parse_day(fields.get("startDate")) != first
            or fmt_amount(fields.get("budgetedAmount")) != fmt_amount(amount)
            or "isRolledOver" not in fields or "accountId" not in fields):
        raise apix.BuxferError("Buxfer's form for a new budget isn't as expected; nothing was changed")
    offered = apix.parse_choices(html).get("accountId", ())
    if account_id == NO_ACCOUNT:  # a blank means none only while the form starts blank and has no choice for it
        if fields["accountId"].strip() or any(on or value in ("", NO_ACCOUNT) for value, _, on in offered):
            raise apix.BuxferError("Buxfer's form for a new budget has something else for no account than expected; nothing was "
                                   "changed")
    elif account_id not in [value for value, *_ in offered]:
        raise apix.BuxferError("Buxfer's form for a new budget doesn't offer this account; nothing was changed")
    fields.update(startDate=start.isoformat(), isRolledOver="on" if a["rollover"] else "off")
    fields["accountId"] = "" if account_id == NO_ACCOUNT else account_id  # this form has no choice for none, unlike the edit form
    audit.write([tag.get("id")], [k for k, v in a.items() if v not in ("", None)], action="create")
    await send(action, apix.BUDGET_SAVE, token, fields)
    wanted = {"amount": float(amount), "start_date": start, "rollover": bool(a["rollover"]), "budget_type": a["budget_type"],
              "account_id": account_id, "period": (unit, size), "ends": a["period"] == "once"}
    try:
        return await read_created(tag, tags, wanted, before)
    except Exception as e:  # whatever went wrong, it's saved: never a failure
        return writes.unchecked(e, LOOK, [f"Tag: {name_of(tag)}"])

async def read_created(tag, tags, wanted, before):
    entries = await apix.fetch_budget_entries(tag.get("id"))
    if not entries or len(entries) != 1:
        raise Problem(f"the tag's budget should have one entry, and Buxfer shows {len(entries or ())}.",
                      map(format_entry, entries or ()))
    entry, = entries
    details = await apix.fetch_budget_details(entry, tag.get("id"))
    others = others_changed(before, (await budgeted(tag, tags))[1])
    got = {"amount": entry["amount"], "start_date": entry["start"], "rollover": entry["rollover"],
           "budget_type": details["type"], "account_id": details["account_id"],
           "period": ("", 0) if wanted["ends"] else (entry["unit"], entry["size"]), "ends": entry["last"] is not None}
    wrong = [k for k in wanted if (abs(wanted[k] - got[k]) > 0.005 if k == "amount" else wanted[k] != got[k])]
    audit.done(after={str(tag.get("id")): snapshot(entry, details)}, matches=not (wrong or others))
    head = "✅ Created the budget."
    if wrong or others:
        head = "⚠️ Created the budget, but not everything is as expected. Don't send it again."
    return answer(head, [f"Tag: {name_of(tag)}", format_entry(entry, details), *others],
                  wrong and f"⚠️ Not saved as asked: {', '.join(wrong)}. The data above has what Buxfer has.",
                  others and OTHERS_NOTE)

# --- change ---

def change_date(entries):
    """The first day of the budget's current period, or of its next one when it has none now."""
    today = datetime.date.today()
    for e in entries:
        if e["start"] > today:
            return e["start"]
        if not e["unit"]:
            if e is entries[-1] or entries[entries.index(e) + 1]["start"] > today:
                return e["start"]  # find_period says what's wrong with it
            continue
        first, _ = apix.period_at(e, today)
        if e["last"] is None or first <= e["last"]:
            return first
    raise Problem("This budget has ended, so there's no period to change. To start again, delete all of it with "
                  "delete_budget and apply_to=whole_budget, then create it. Nothing was changed", map(format_entry, entries))

def form_date(text, *known):
    """A form's date with its year, which Buxfer leaves out for this year ('1 Dec'). known: the dates it can be."""
    text = " ".join(str(text or "").split())
    for d in known:
        if d and (apix.parse_day(text) == d or (d.year == datetime.date.today().year and text == f"{d.day} {d:%b}")):
            return d
    raise apix.BuxferError("A date in Buxfer's edit form for a budget isn't as expected; nothing was changed")

async def edit_form(tag, entry, date, apply_to, details, wanted):
    """Buxfer's edit form for a period, checked and with the changes made: (token, action, fields)."""
    mode = MODES[apply_to]
    token, action, fields, html, got = await apix.fetch_budget_edit(entry, tag.get("id"), date, mode)
    # On an entry's last period "event" does the same as "schedule_future"
    if fields.get("editMode") != mode and not (fields.get("editMode") == "event" and date == entry["last"]):
        raise apix.BuxferError("Buxfer's edit form isn't for the periods asked for; nothing was changed")
    needed = {"originalPeriodUnit", "periodUnit", "startDate", "stopDate"}
    if fields["editMode"] != "event" and fields.get("periodUnit") != "never":
        needed |= {"periodSize", "customPeriodUnit"}
    if not needed <= set(fields) or (got["type"], got["account_id"]) != (details["type"], details["account_id"]):
        raise apix.BuxferError("Buxfer's edit form for a budget entry isn't as expected; nothing was changed")
    move = wanted["account_id"] not in ("", got["account_id"])  # a form without an account has no choice for none
    if move and wanted["account_id"] not in [v for v, *_ in apix.parse_choices(html).get("accountId", ())]:
        raise apix.BuxferError("Buxfer's edit form for a budget doesn't offer this account; nothing was changed")
    # Never another start, such as the entry's own: saving that might change earlier periods too
    fields["startDate"] = form_date(fields["startDate"], date).isoformat()
    if fields["stopDate"].strip():
        only = [date] if fields["editMode"] == "event" else []
        fields["stopDate"] = form_date(fields["stopDate"], entry["until"], entry["last"], *only).isoformat()
    elif entry["last"]:
        raise apix.BuxferError("Buxfer's edit form for a budget has no end, and its list has one; nothing was changed")
    if wanted["amount"] is not None:
        fields["budgetedAmount"] = f"{wanted['amount']:.2f}"
    if move:
        fields["accountId"] = wanted["account_id"]
    # The form never shows that rollover is on, so posting it as it came would turn it off
    rollover = entry["rollover"] if wanted["rollover"] is None else wanted["rollover"]
    fields["isRolledOver"] = "on" if rollover else "off"
    return token, action, fields

def changed(entry, wanted):
    """The entry with the new amount and rollover."""
    return {**entry, **{k: wanted[k] for k in ("amount", "rollover") if wanted[k] is not None}}

def runs(entries, base):
    """The entries in a form that can be compared: neighbours with the same values joined, as Buxfer may split them in
    other places. base: the entry whose period counts for those that have a single one."""
    out = []
    for e in sorted(entries, key=lambda e: e["start"]):
        every = (base if e["start"] == e["last"] else e)
        run = {"start": e["start"], "last": e["last"], "unit": every["unit"], "size": every["size"],
               "values": (round(e["amount"], 2), e["rollover"])}
        before = out[-1] if out else None
        if (before and before["last"] and all(before[k] == run[k] for k in ("unit", "size", "values"))
                and apix.add_periods({**before, "start": before["last"]}, 1) == run["start"]):
            before["last"] = run["last"]
        else:
            out.append(run)
    return out

async def website_change_budget(a):
    write_policy.check_on("budgets")
    wanted = {"amount": None if a["amount"] is None else float(check_amount(a["amount"])), "rollover": a["rollover"], "account_id": ""}
    date = None
    if a["date"].strip():
        web_date(a["date"])
        date = apix.parse_day(a["date"])
    by_name, tags = await tags_by_name()
    tag = find_tag(by_name, tags, a["tag"])
    write_policy.check_tags([tag.get("name")], kind="budgets")
    entries = await apix.fetch_budget_entries(tag.get("id"))
    if entries is None:
        raise Problem("Buxfer shows no budget for this tag, so there's none to change. To create one, leave out apply_to. "
                      "Nothing was changed", [f"Tag: {name_of(tag)}"])
    accounts = await apix.fetch_items("accounts")
    names = {str(x.get("id")): x.get("name") for x in accounts}
    if a["account_id"].strip() or a["account_name"].strip():
        account_id, account = new_account(a["account_id"], a["account_name"], accounts)
        check_account(account_id, account, "Give one of those accounts. ")
        wanted["account_id"] = account_id
    date = date or change_date(entries)
    entry = find_period(entries, date)
    touched = [entry] if a["apply_to"] == "one_period" else [e for e in entries if e["start"] >= entry["start"]]
    details = {}
    for e in touched:
        got = details[e["start"]] = await apix.fetch_budget_details(e, tag.get("id"))
        check_account(got["account_id"], names.get(got["account_id"]))

    was = {e["start"]: format_entry(e, details[e["start"]]) for e in touched}
    # Last first, so that the same call can be made again after a refusal. One that is as asked already isn't sent
    steps = [e for e in touched[::-1] if run_of(changed(e, wanted)) != run_of(e)
             or wanted["account_id"] not in ("", details[e["start"]]["account_id"])]
    if not steps:
        return answer(f"ℹ️ The budget is like that already from {date} on; nothing was changed." if a["apply_to"] != "one_period"
                      else f"ℹ️ The budget is like that already for the period from {date}; nothing was changed.",
                      [f"Tag: {name_of(tag)}", *was.values()])
    if len(steps) > FORMS_MAX:
        raise Problem(f"That's {len(steps)} entries to change, and one call changes at most {FORMS_MAX}. Nothing was changed. "
                      f"Begin with date={steps[FORMS_MAX - 1]['start']}, then make this call again with date={date}")
    _, before = await budgeted(tag, tags)

    async def get_form(now, day, step):
        return await edit_form(tag, now, day, a["apply_to"], details[step["start"]], wanted)

    async def post(form, step):
        token, action, fields = form
        audit.write([tag.get("id")], [k for k in ("amount", "rollover", "account_id") if wanted[k] not in (None, "")],
                    before={f"{tag.get('id')} {step['start']}": snapshot(step, details[step["start"]])}, action="change",
                    apply_to=a["apply_to"])
        await send(action, apix.BUDGET_SAVE, token, fields)

    def stopped(e, n):
        lines = [was[step["start"]] for step in steps]
        return part_done(e, tag, "change", lines[:n], lines[n], lines[n + 1:], date)

    days = [date if step is entry else step["start"] for step in steps]
    if part := await each_entry(tag, steps, days, get_form, post, stopped):
        return part
    old = [was[e["start"]] for e in steps[::-1]]
    try:
        return await read_changed(tag, tags, entries, entry, date, a["apply_to"], wanted, details, old, before)
    except Exception as e:
        return writes.unchecked(e, LOOK, [f"Tag: {name_of(tag)}", "It was:", *old])

async def read_changed(tag, tags, entries, entry, date, apply_to, wanted, details, old, before):
    one = apply_to == "one_period"
    # What a delete would leave, and the new values where it would delete
    expected = expected_after(entries, entry, date, apply_to)
    if one:
        expected.append(changed({**entry, "start": date, "last": date}, wanted))
    else:
        expected += [changed({**e, "start": max(e["start"], date)}, wanted) for e in entries if e["start"] >= entry["start"]]
    got = await apix.fetch_budget_entries(tag.get("id"))
    if not got:
        raise Problem("Buxfer shows no budget for this tag any more.")
    # Every entry with a period that was to change, also when Buxfer joined it to the one before
    written = [e for e in got if (e["last"] is None or e["last"] >= date) and (not one or e["start"] <= date)]
    if not written:
        raise Problem("Buxfer's list has no entry for the periods that were to change.", map(format_entry, got))
    wrong = ["periods, amounts or rollover"] if runs(got, entry) != runs(expected, entry) else []
    now, shown = [], {}
    for e in written:
        d = shown[e["start"]] = await apix.fetch_budget_details(e, tag.get("id"))
        now.append(format_entry(e, d))
        source = details[max(s for s in details if s <= max(e["start"], date))]  # the entry it was before
        if d["account_id"] != (wanted["account_id"] or source["account_id"]):
            wrong.append(f"account of the entry from {e['start']}")
        if d["type"] != source["type"]:
            wrong.append(f"type of the entry from {e['start']}")
    others = others_changed(before, (await budgeted(tag, tags))[1])
    audit.done(after={f"{tag.get('id')} {e['start']}": snapshot(e, shown[e["start"]]) for e in written}, matches=not (wrong or others))
    what = f"the budget for the period from {date}" if one else f"the budget from {date} on"
    head = f"✅ Changed {what}."
    if wrong or others:
        head = f"⚠️ Buxfer accepted the change to {what}, but not everything is as expected. Don't send it again."
    return answer(head, [f"Tag: {name_of(tag)}", "It was:", *old, "Now:", *now,
                         *(["All entries now:", *map(format_entry, got)] if wrong else []), *others],
                  wrong and f"⚠️ Not as asked: {', '.join(wrong)}. The data above has what Buxfer has. Tell the person.",
                  others and OTHERS_NOTE)

@tool(name="save_budget", title="Add or change a budget", annotations=WRITE)
async def save_budget(tag: str, apply_to: inputs.ApplyToBudgetChange = "", date: str = "", amount: inputs.OptionalNumber = None, period: inputs.BudgetPeriod = "", account_id: str = "", account_name: str = "", rollover: inputs.YesNo = None, budget_type: inputs.BudgetType = "", start_date: str = "") -> str:
    """Create a budget in Buxfer, or change the one a tag has: a target amount per period for one tag. It changes no transaction. tag is the full name or ID of an existing tag, which has at most one budget.

    To create, leave out apply_to. Refused when the tag has a budget already, even one that has ended or hasn't started. amount (more than 0, per period) and period (week, two_weeks, month, year or once) are required. Give account_id or account_name when all this spending comes from one account; without either, or with account_id=all, the budget is for all accounts, which the server's config must then allow. rollover=true moves what's left to the next period (default false). budget_type is expense (default) or income. start_date (YYYY-MM-DD) is the first day of the first period, not before the first of this month, which is the default. If the person didn't say how often, ask.

    To change it, give apply_to and only what changes: amount, account_id (all for all accounts) or account_name, rollover. apply_to=one_period changes only the period that starts on date. this_and_future changes that period and every later one, those changed by themselves before included; without date it starts at the current period. If the person didn't say which periods they mean, ask. date (YYYY-MM-DD) is the first day of the current period or a later one (see list_budgets with the tag). The period, type and start can't be changed: that takes delete_budget with whole_budget and a new budget, which loses past amounts.

    The answer shows the budget as Buxfer reads it back, and what it was. Only works when the server's config allows writes to budgets, this tag and every account on it, old and new. Needs the Buxfer website session (sign_in)."""
    logger.info("Saving a budget")
    a = dict(tag=tag, amount=None if amount is None else number_text(amount), account_id=account_id, account_name=account_name,
             rollover=rollover)

    async def work():
        if apply_to:
            fixed = [k for k, v in (("period", period), ("budget_type", budget_type), ("start_date", start_date.strip())) if v]
            if fixed:
                raise Problem(f"{', '.join(fixed)} can't be used with apply_to: they can't be changed. Nothing was changed")
            if apply_to == "one_period" and not date.strip():
                raise Problem("date is required with apply_to=one_period: the first day of the period (see list_budgets with the tag)")
            if amount is None and rollover is None and not account_id.strip() and not account_name.strip():
                raise Problem("Give something to change: amount, account_id, account_name or rollover")
            return await website_change_budget({**a, "apply_to": apply_to, "date": date})
        if date.strip():
            raise Problem("date is only for a change, with apply_to. For a new budget use start_date")
        missing = [k for k, v in (("amount", amount is not None), ("period", period)) if not v]
        if missing:
            raise Problem(f"{' and '.join(missing)} required to create a budget. To change one, give apply_to")
        return await website_create_budget({**a, "rollover": bool(rollover), "period": period,
                                            "budget_type": budget_type or "expense", "start_date": start_date})
    return await writing(work)

# --- delete ---

CANT_PUT_BACK = ("A deleted period can't be put back here: while the tag still has a budget, a new one is refused. To start "
                 "again, delete all of it with apply_to=whole_budget, which loses its past amounts too.")

def expected_after(entries, entry, date, apply_to):
    """What should be left of a budget."""
    if apply_to == "whole_budget":
        return []
    n = 0
    while apix.add_periods(entry, n) < date:
        n += 1
    left = [e for e in entries if e["start"] < entry["start"]] + (cut(entry, entry["start"], apix.add_periods(entry, n - 1)) if n else [])
    if apply_to == "one_period":
        left += cut(entry, apix.add_periods(entry, n + 1), entry["last"]) + [e for e in entries if e["start"] > entry["start"]]
    return left

def run_of(entry):
    """What must match when an entry is read back. How often doesn't matter for a single period."""
    once = entry["start"] == entry["last"]
    return (entry["start"], entry["last"], entry["amount"], entry["rollover"], None if once else (entry["unit"], entry["size"]))

async def delete_form(entry, date, apply_to, alone):
    """Buxfer's delete form for a period, checked: (token, action, fields). alone: whether it's the budget's one entry."""
    mode = MODES[apply_to]
    # When a single period is all there is to delete, the form may come back as "event", which then does the same
    only = date == entry["last"] and (apply_to != "whole_budget" or (alone and entry["start"] == date))
    token, action, fields, html = await apix.get_form_page("/budget/delete", {
        "budgetId": entry["budget_id"], "eventId": entry["event_id"], "eventDate": date.isoformat(), "editMode": mode})
    got = fields.get("editMode")
    if apply_to == "whole_budget" and got == "event" and not only:
        raise apix.BuxferError("Buxfer's form would delete only one period of this budget, not all of it. The person can "
                               "delete the budget in Buxfer. Nothing was changed")
    if str(action).split("?")[0] != DELETE_ACTION or fields.get("id") != entry["budget_id"] or apix.parse_day(fields.get("eventDate")) != date or not (
            got == mode or (only and got == "event")):
        raise apix.BuxferError("Buxfer's delete form isn't for this budget, period or choice; nothing was changed by it")
    return token, action, fields

async def post_delete(tag, entry, form, apply_to, details):
    token, action, fields = form
    audit.write([tag.get("id")], before={f"{tag.get('id')} {entry['start']}": snapshot(entry, details)}, action="delete",
                apply_to=apply_to)
    await send(action, DELETE_ACTION, token, fields)

async def website_delete_budget(ref, apply_to, date):
    write_policy.check_delete("budgets")
    by_name, tags = await tags_by_name()
    tag = find_tag(by_name, tags, ref)
    write_policy.check_tags([tag.get("name")], kind="budgets")
    entries = await apix.fetch_budget_entries(tag.get("id"))
    if entries is None:
        raise Problem("Buxfer shows no budget for this tag; nothing was changed", [f"Tag: {name_of(tag)}"])
    if apply_to == "whole_budget":  # on an entry of a single period Buxfer may offer to delete only that
        entry = next((e for e in entries if e["start"] != e["last"]), entries[0])
    else:
        entry = find_period(entries, date)
    touched = {"whole_budget": entries, "one_period": [entry],
               "this_and_future": [e for e in entries if e["start"] >= entry["start"]]}[apply_to]
    if apply_to != "whole_budget" and len(touched) > FORMS_MAX:
        raise Problem(f"That's {len(touched)} entries, and one call deletes at most {FORMS_MAX}. Nothing was changed. Begin "
                      f"with date={touched[-FORMS_MAX]['start']}, then make this call again")
    names = {str(x.get("id")): x.get("name") for x in await apix.fetch_items("accounts")} if write_policy.needs_names() else {}
    details = {}
    for e in touched:
        got = details[e["start"]] = await apix.fetch_budget_details(e, tag.get("id"))
        check_account(got["account_id"], names.get(got["account_id"]))
    _, before = await budgeted(tag, tags)

    was = {e["start"]: format_entry(e, details[e["start"]]) for e in touched}
    # Last first, so that the same call can be made again after a refusal
    steps = [entry] if apply_to in ("whole_budget", "one_period") else touched[::-1]
    days = [date if step is entry and date else step["start"] for step in steps]

    async def get_form(now, day, step):
        return await delete_form(now, day, apply_to, len(entries) == 1)

    async def post(form, step):
        await post_delete(tag, step, form, apply_to, details[step["start"]])

    def stopped(e, n):
        lines = [was[step["start"]] for step in steps]
        return part_done(e, tag, "delete", lines[:n], lines[n], lines[n + 1:], date, CANT_PUT_BACK)

    if part := await each_entry(tag, steps, days, get_form, post, stopped):
        return part
    try:
        return await read_deleted(tag, tags, entries, entry, date, apply_to, list(was.values()), before)
    except Exception as e:
        return writes.unchecked(e, LOOK, [f"Tag: {name_of(tag)}", "It was:", *was.values()], CANT_PUT_BACK)

async def read_deleted(tag, tags, entries, entry, date, apply_to, was, before):
    expected = expected_after(entries, entry, date, apply_to)
    left = await apix.fetch_budget_entries(tag.get("id"))
    listed, after = await budgeted(tag, tags)
    if not expected and left is None:
        # The error for "no budget" proves little, so the wizard must agree
        if listed or not await apix.offers_new_budget(tag.get("name")):
            raise Problem("Buxfer's pages don't agree on whether the budget is gone.")
    left = left or []
    others = others_changed(before, after)
    wrong = sorted(map(repr, map(run_of, left))) != sorted(map(repr, map(run_of, expected)))
    audit.done(after={str(tag.get("id")): [snapshot(e) for e in left]}, matches=not (wrong or others))
    what = {"whole_budget": "the whole budget", "one_period": f"the period from {date}",
            "this_and_future": f"the budget from {date} on"}[apply_to]
    head = f"🗑️ Deleted {what}. This can't be undone."
    if wrong or others:
        head = f"⚠️ Buxfer accepted deleting {what}, but not everything is as expected. Don't send it again."
    return answer(head, [f"Tag: {name_of(tag)}", "It was:", *was, *(["Left now:", *map(format_entry, left)] if left else []),
                         *(["Expected to be left:", *map(format_entry, expected)] if wrong and expected else []), *others],
                  wrong and "⚠️ What's left isn't what it should be (in the data above). Tell the person.",
                  others and OTHERS_NOTE, CANT_PUT_BACK if left else "")

@tool(name="delete_budget", title="Delete a budget", annotations=WRITE)
async def delete_budget(tag: str, apply_to: inputs.ApplyToBudget, date: str = "") -> str:
    """Delete a tag's budget in Buxfer, or some of its periods. Can't be undone. It changes no transaction. tag is the tag's full name or ID; list_budgets with the tag shows its budget. apply_to has no default: one_period deletes only the period that starts on date; this_and_future deletes that period and every later one, and keeps earlier ones as history; whole_budget deletes all of it, past periods included, and takes no date. If the person didn't say which periods they mean, ask. date (YYYY-MM-DD) is the first day of the current period or a later one. A deleted period can't be put back, and a budget cut short can't be continued, without deleting the whole budget and creating it again. One budget per call. Only works when the server's config allows deletes and writes to budgets, the tag and every account on the entries. Needs the Buxfer website session (sign_in)."""
    logger.info("Deleting a budget")

    async def work():
        if apply_to == "whole_budget":
            if date.strip():
                raise Problem("date can't be used with apply_to=whole_budget, which deletes every period")
            return await website_delete_budget(tag, apply_to, None)
        if not date.strip():
            raise Problem(f"date is required with apply_to={apply_to}: the first day of the period (see list_budgets with the tag)")
        web_date(date)
        return await website_delete_budget(tag, apply_to, apix.parse_day(date))
    return await writing(work)
