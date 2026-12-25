"""Repeating transactions: list_repeats, save_repeat and delete_repeat. See docs/ADR/0004-repeating-transactions.md."""
import datetime
import re

from .. import apix, audit, credentials, inputs, listing, write_policy, writes
from ..app import READ_ONLY, WRITE, logger, tool
from ..formatting import Problem, answer, day, explain, failure, fmt_amount, ident, name_of, quote, word
from ..inputs import joined, number_text
from ..website import find_by_name, with_source
from ..writes import check_amount, check_policy, check_tags, compare, diffs_note, web_date

SIDES = ("account", "fromAccount", "toAccount")

def types_of(r):
    """What a repeat's `type` (a word) and `transactionType` (the form's code) say, as words. They should agree."""
    names = {str(code): name for name, code in apix.TYPE_CODES.items()}
    values = [str(r.get(k) or "").lower() for k in ("type", "transactionType")]
    return [names.get(v, v) for v in values if v]

def type_of(r):
    return next((t for t in types_of(r) if t in apix.TYPE_CODES), r.get("type"))

def side_ids(r, side):
    """The account ids a repeat has on one side, from the account itself and the id beside it."""
    account = r.get(side)
    found = (account.get("id") if isinstance(account, dict) else None, r.get(f"{side}Id"))
    return {str(i) for i in found if i not in (None, "", 0, "0")}

def side_empty(r, side):
    """Whether Buxfer says that a side has no account: a key without a value. A one-sided transfer has null as the
    empty side's id, beside an account of id 0 named "None"."""
    account = r.get(side)
    if account and not (isinstance(account, dict) and str(account.get("id")) == "0" and f"{side}Id" in r):
        return False
    return (side in r or f"{side}Id" in r) and not side_ids(r, side)

def side_name(r, side):
    if side_empty(r, side):
        return "(none)"
    account = r.get(side)
    if isinstance(account, dict) and account.get("name"):
        return name_of(account)
    ids = sorted(side_ids(r, side))
    return ident(ids[0]) if ids else "Unknown"

def account_text(r):
    """The account, or 'From --> To' for a transfer."""
    if type_of(r) == "transfer" and any(r.get(s) or side_ids(r, s) for s in SIDES[1:]):
        return f"{side_name(r, 'fromAccount')} --> {side_name(r, 'toAccount')}"
    return side_name(r, "account") if r.get("account") else ident(r.get("accountId"))

def tag_names(r):
    return ", ".join(str(t.get("name") or "") for t in r.get("tags") or [] if isinstance(t, dict))

def matches(r, needle):
    """Whether the text (lower case) is in a repeat's description, accounts or tags."""
    accounts = [r.get(s) for s in SIDES]
    texts = (r.get("description") or r.get("name"), *(a.get("name") for a in accounts if isinstance(a, dict)), tag_names(r))
    return any(needle in str(t or "").lower() for t in texts)

def format_repeat(r):
    unit = word(r.get("periodUnit"))
    size = r.get("periodSize") or 1
    every = f"every {ident(size)} {unit}s" if size != 1 else f"every {unit}"
    amount = "no amount" if r.get("amount") in (None, "") else fmt_amount(r["amount"])
    text = f"• {name_of(r, 'description' if r.get('description') else 'name')}\n"
    text += f"  ID: {ident(r.get('id'))} | Type: {word(type_of(r))} | Amount: {amount}\n"
    text += f"  Account: {account_text(r)}\n"
    if r.get("only"):  # our own key, for one date of a repeat
        return text + f"  Date: {day(r['only'])}" + (f"\n  Tags: {quote(tag_names(r))}" if tag_names(r) else "")
    text += f"  Repeats {every} from {day(r.get('startDate'))}"
    if r.get("stopDate"):
        text += f" until {day(r['stopDate'])}"
    if r.get("nextExecution"):
        text += f" | Next: {day(r['nextExecution'])}"
    if tag_names(r):
        text += f"\n  Tags: {quote(tag_names(r))}"
    return text

@tool(name="list_repeats", title="List repeating transactions", annotations=READ_ONLY)
async def list_repeats(search: str = "", start: int = 1) -> str:
    """Get Buxfer's repeating transactions (called reminders in Buxfer's API): description, amount, account (both for a transfer), tags, how often, and the next date. It can't say which ones add their transactions by themselves. "until" may be only the end of a part: when a later date was skipped or changed by itself, Buxfer lists the dates before it, and the rest goes on after it. search keeps those whose description, accounts or tags contain the text, case-insensitive. A long list is cut: the answer then gives the start to ask for next. Needs a Buxfer website session from sign_in."""
    logger.info("Fetching repeating transactions")
    if start < 1:
        return listing.BAD_START
    try:
        repeats = await apix.fetch_items("reminders")
    except apix.SessionError as e:
        return failure(e, "🔒")
    except Exception as e:
        logger.error(f"Error listing repeats: {e}")
        return failure(e)
    return listing.whole("🔁 **Buxfer Repeating Transactions**", "repeating transactions", repeats, format_repeat,
                         matches, search, start)

# === WRITES (website only) ===

SAVE_ACTION, DELETE_ACTION = "/w/reminder/save", "/w/reminder/delete"
MODES = {"one_date": "event", "this_and_future": "schedule_future"}  # never schedule_event: untried, may reach the past
UNITS = {"day": "0", "week": "1", "month": "2", "year": "3"}
AUTO_ADD, ALERT = "copyTransaction", "isAlertEnabled"

# Fields the form must have, or the write stops: the website may have changed
FORM_FIELDS = ("description", "startDate", "periodUnit", "periodSize", "customPeriodUnit", "stopDate", "amount",
               "transactionType", "accountId", "fromAccountId", "toAccountId", "tagNames")

# The ones that hold what a date is, rather than when: a date changed by itself has its own, except the tags
OWN_FIELDS = ("description", "transactionType", "accountId", "fromAccountId", "toAccountId", "tagNames")

def tag_list(text):
    return [t.strip() for t in str(text or "").split(",") if t.strip()]

def part_of(r, fields, names=()):
    """An edit form's fields as a repeat from the list would have them. names: {account id: name}."""
    part = {"id": r.get("id"), "description": fields["description"], "transactionType": fields["transactionType"],
            "tags": [{"name": t} for t in tag_list(fields["tagNames"])], "amount": fields.get("amount")}
    # The form starts the accounts that a type doesn't use on some real account
    for side in SIDES[1:] if type_of(part) == "transfer" else SIDES[:1]:
        i = part[f"{side}Id"] = fields[f"{side}Id"]
        if i and i in names:
            part[side] = {"id": i, "name": names[i]}
    return part

def iso(value):
    """A date from Buxfer as YYYY-MM-DD; as it came when it can't be read."""
    date = apix.parse_day(value)
    return date.isoformat() if date else str(value or "")

def details(r):
    """A repeat's own values, for comparing and the audit log. Not all it comes with: an account's balance and the
    days left change by themselves."""
    amount = r.get("amount")
    try:
        amount = abs(float(amount))
    except (TypeError, ValueError):
        pass
    return {"description": r.get("description") or r.get("name"), "amount": amount, "type": type_of(r),
            **{s: ",".join(sorted(side_ids(r, s))) for s in SIDES},
            "tags": sorted(str(t.get("name") if isinstance(t, dict) else t) for t in r.get("tags") or []),
            "period": r.get("periodUnit"), "every": str(r.get("periodSize") or 1),
            "start_date": iso(r.get("startDate")), "stop_date": iso(r.get("stopDate")), "next": iso(r.get("nextExecution"))}

def same_but(a, b, *ignored):
    """Whether two readings of a repeat are the same, apart from the ignored details."""
    a, b = details(a), details(b)
    return all(a[k] == b[k] for k in a if k not in ignored)

def by_id(repeats):
    return {str(r.get("id")): r for r in repeats}

def others_changed(before, after, *own):
    """Rows for every repeat that a write should have left alone and that isn't as it was."""
    before, after = by_id(before), by_id(after)
    rows = []
    for i in sorted((set(before) | set(after)) - set(own)):
        if i not in after:
            rows += ["Another one is gone:", format_repeat(before[i])]
        elif i not in before:
            rows += ["Another one is new:", format_repeat(after[i])]
        elif not same_but(before[i], after[i]):
            rows += ["Another one changed. Before:", format_repeat(before[i]), "Now:", format_repeat(after[i])]
    return rows

OTHERS_NOTE = "Other repeating transactions changed at the same time (in the data above). Tell the person."

async def check_limits(r):
    """Raise PolicyError unless a repeat in Buxfer, as it is now, is inside every limit. What can't be read counts as
    not allowed when it's limited."""
    write_policy.check_repeat(r.get("id"), {str(n) for n in (r.get("description"), r.get("name")) if n})
    ids = set().union(*(side_ids(r, s) for s in SIDES))
    if not write_policy.all_accounts_allowed():
        kinds = set(types_of(r))
        unread = len(kinds) > 1 or not ids or any(not i.isdecimal() for i in ids) or any(
            r.get(s) and not side_ids(r, s) and not side_empty(r, s) for s in SIDES)
        if not kinds or kinds - {"expense", "income", "refund"}:
            # A transfer may have one side only, but then Buxfer must say that the other is empty: one that's
            # just missing may be there under a name we don't know
            known = {*SIDES, *(f"{s}Id" for s in SIDES)}
            unread |= any(not side_ids(r, s) and not side_empty(r, s) for s in SIDES[1:])
            unread |= not (side_ids(r, "fromAccount") or side_ids(r, "toAccount"))
            unread |= any("account" in str(k).lower() and v for k, v in r.items() if k not in known)
        if unread:
            raise write_policy.PolicyError(
                "An account of this repeating transaction couldn't be read, so it can't be checked against "
                f"BUXFER_WRITE_ACCOUNTS ({write_policy.HOW_TO}). Nothing was changed.")
    await check_policy(ids, kind="repeats")
    if write_policy.allowed_tags() is not None:
        tags = r.get("tags", "missing")
        if not isinstance(tags or [], list) or any(not isinstance(t, dict) or not t.get("name") for t in tags or []):
            raise write_policy.PolicyError(
                "A tag of this repeating transaction couldn't be read, so it can't be checked against "
                f"BUXFER_WRITE_TAGS ({write_policy.HOW_TO}). Nothing was changed.")
        write_policy.check_tags([t["name"] for t in tags or []], kind="repeats")

async def send(action, token, fields, look):
    """Post a form, once. Without a clear answer, the error also says where to look."""
    try:
        await apix.post_form(action, token, fields)
    except apix.UnsureError as e:
        error = apix.BuxferError(f"{e} {look}", e.rows)
        error.unsure = True
        raise error from None

def check_action(action, expected):
    if str(action).split("?")[0] != expected:
        raise apix.BuxferError("Buxfer's form for repeating transactions goes somewhere unexpected; nothing was changed")

# --- create ---

def new_accounts(a, ttype, accounts):
    """The form's three account ids for a new repeat, checked to exist. The ones its type doesn't use are blank."""
    account_id, from_id, to_id = (a[k].strip() for k in ("account_id", "from_account_id", "to_account_id"))
    if a["account_name"].strip():
        if account_id:
            raise Problem("Give account_id or account_name, not both")
        account_id = str(find_by_name(accounts, a["account_name"], "account"))
    if ttype == "transfer":
        if account_id and from_id:
            raise Problem("Give a transfer's source once: from_account_id, or account_id or account_name")
        from_id, account_id = from_id or account_id, ""
        if not (from_id or to_id):
            raise Problem("A transfer needs from_account_id and/or to_account_id")
        if from_id == to_id:
            raise Problem("A transfer needs two different accounts")
    elif not account_id or from_id or to_id:
        raise Problem("Give account_id or account_name (from_account_id/to_account_id are only for transfers)")
    known = {str(x.get("id")) for x in accounts}
    for i in (account_id, from_id, to_id):
        if i and i not in known:
            raise Problem(f"No account with id {quote(i)} (see list_accounts)")
    return {"accountId": account_id, "fromAccountId": from_id, "toAccountId": to_id}

def check_not_past(start):
    if start < datetime.date.today():
        raise Problem("start_date is in the past: a repeating transaction starts today or later. Record past ones with "
                      "save_transaction")

def new_dates(start_date, stop_date):
    """(start, stop) as YYYY-MM-DD, stop "" for none."""
    web_date(start_date)
    start = apix.parse_day(start_date)
    check_not_past(start)
    if stop_date.strip().lower() in ("", "never"):
        return start.isoformat(), ""
    web_date(stop_date)
    stop = apix.parse_day(stop_date)
    if stop < start:
        raise Problem("stop_date is before start_date")
    return start.isoformat(), stop.isoformat()

def check_options(html, chosen):
    options = apix.parse_form_options(html)
    for field, value in chosen.items():
        if options.get(field) and value not in [v for v, _ in options[field]]:
            raise apix.BuxferError(f"Buxfer's form no longer has our choice for {field}; nothing was changed")

def fill_form(fields, html, wanted, accounts):
    """The add form's fields to post. BuxferError when the form isn't the one we know."""
    boxes, _ = apix.parse_boxes(html)
    missing = [f for f in FORM_FIELDS if f not in fields] + [b for b in (AUTO_ADD, ALERT) if b not in boxes]
    if missing:
        raise apix.BuxferError(f"Buxfer's form is missing {', '.join(missing)}; nothing was changed")
    if fields.get("reminderId") not in (None, "", "0") or fields.get("editMode") == "schedule_event":
        raise apix.BuxferError("Buxfer's form isn't for a new repeating transaction; nothing was changed")
    unit, once = UNITS[wanted["period"]], wanted["every"] == "1"
    chosen = {"transactionType": str(apix.TYPE_CODES[wanted["type"]]), "periodUnit": unit if once else "custom",
              "customPeriodUnit": unit}
    check_options(html, chosen)
    fields = {k: v for k, v in fields.items() if k and k not in (AUTO_ADD, ALERT)}
    fields.update(chosen, **accounts, description=wanted["description"], amount=wanted["amount"],
                  periodSize=wanted["every"], tagNames=wanted["tags"], startDate=web_date(wanted["start_date"]),
                  stopDate=web_date(wanted["stop_date"]) if wanted["stop_date"] else "")
    for box, field in ((AUTO_ADD, "auto_add"), (ALERT, "email_alert")):
        if wanted[field] == "yes":
            fields[box] = boxes[box]
    return fields

async def read_boxes(r):
    """{auto_add, email_alert: yes or no} from a repeat's edit form, the only place that shows them."""
    date = apix.parse_day(r.get("nextExecution")) or apix.parse_day(r.get("startDate"))
    if not date:
        raise Problem("its next date couldn't be read.")
    _, _, fields, html = await apix.get_form_page(
        "/reminder/edit", {"id": r.get("id"), "eventDate": date.isoformat(), "editMode": MODES["this_and_future"]})
    boxes, ticked = apix.parse_boxes(html)
    if str(fields.get("reminderId")) != str(r.get("id")) or AUTO_ADD not in boxes or ALERT not in boxes:
        raise Problem("Buxfer's edit form for it wasn't as expected.")
    return {"auto_add": "yes" if AUTO_ADD in ticked else "no", "email_alert": "yes" if ALERT in ticked else "no"}

def boxes_text(got):
    """What a repeat does on each date, in words."""
    text = ("Buxfer adds the transaction by itself on each date." if got["auto_add"] == "yes" else
            "It's a reminder only: Buxfer doesn't add the transactions.")
    return text + (" Buxfer emails the person on each date." if got["email_alert"] == "yes" else "")

def is_twin(r, new):
    return same_but(r, new, "start_date", "stop_date", "next", "tags")

async def website_create_repeat(a):
    missing = [k for k in ("description", "amount", "period", "start_date") if a[k] == ""]
    if missing:
        raise Problem(f"A new repeating transaction needs {', '.join(f'`{k}`' for k in missing)}. To change an existing "
                      "one, give repeat_id")
    a = {**a, "every": a["every"] or 1, "auto_add": a["auto_add"] is not False, "email_alert": bool(a["email_alert"])}
    wanted = {"description": a["description"].strip(), "amount": check_amount(a["amount"]),
              "type": a["transaction_type"] or "expense", "period": a["period"], "every": str(a["every"]),
              "auto_add": "yes" if a["auto_add"] else "no", "email_alert": "yes" if a["email_alert"] else "no"}
    if not wanted["description"]:
        raise Problem("description is required")
    wanted["start_date"], wanted["stop_date"] = new_dates(a["start_date"], a["stop_date"])
    write_policy.check_repeat("", [wanted["description"]])
    known = await apix.fetch_items("accounts")
    accounts = new_accounts(a, wanted["type"], known)
    write_policy.check({str(x.get("id")): x.get("name") for x in known if str(x.get("id")) in accounts.values()}, "repeats")
    wanted["tags"] = await check_tags(a["tags"])
    write_policy.check_tags(wanted["tags"].split(","), kind="repeats")

    before = await apix.fetch_items("reminders")
    token, action, fields, html = await apix.get_form_page("/reminder/add")
    check_action(action, SAVE_ACTION)
    fields = fill_form(fields, html, wanted, accounts)
    look = f"Look for it with list_repeats first (search {quote(wanted['description'][:200])})."
    audit.write([], [k for k, v in a.items() if v not in ("", None)], action="create")
    await send(action, token, fields, look)
    try:
        return await read_created(before, {**wanted, **{s: accounts[f"{s}Id"] for s in SIDES}}, look)
    except Exception as e:  # whatever went wrong, it's saved: never a failure
        return writes.unchecked(e, look)

async def read_created(before, wanted, look):
    after = await apix.fetch_items("reminders")
    new = [r for r in after if str(r.get("id")) not in by_id(before)]
    others = others_changed(before, after, *(str(r.get("id")) for r in new))
    if len(new) != 1:
        found = "the new one isn't in Buxfer's list." if not new else f"Buxfer's list has {len(new)} new ones, not one."
        return writes.unchecked(Problem(found), look, [*map(format_repeat, new), *others], others and OTHERS_NOTE)
    got = new[0]
    boxes, unread = {}, None
    try:
        boxes = await read_boxes(got)
    except Exception as e:  # the list's fields are still compared
        unread = e
        wanted = {k: v for k, v in wanted.items() if k not in ("auto_add", "email_alert")}
    values = {**details(got), **boxes}
    # Buxfer may keep an ordinary repeat's account on a second side too, but it must be the same one
    if wanted["type"] != "transfer":
        sides = {values[s] for s in SIDES if values[s]}
        values.update(account=",".join(sorted(sides)), fromAccount="", toAccount="")
    elif not wanted["account"] and values["account"] in (values["fromAccount"], values["toAccount"]):
        values["account"] = ""
    diffs = compare(wanted, values)
    audit.done([got.get("id")], after={str(got.get("id")): values}, matches=not (diffs or others))
    twins = [r for r in before if is_twin(r, got)]
    rows = [format_repeat(got), *(f"  ⚠️ {line}" for line in diffs.values()), *others]
    if unread:
        return writes.unchecked(unread, "It's in Buxfer's list now (below), but whether it adds its transactions by itself "
                                "couldn't be read. The person can check that in Buxfer.", rows, diffs_note(diffs),
                                others and OTHERS_NOTE)
    if twins:
        rows += ["There already:", *map(format_repeat, twins)]
    head = "✅ Created the repeating transaction."
    if diffs or others:
        head = "⚠️ Created the repeating transaction, but not everything is as expected. Don't send it again."
    return answer(f"{head} {boxes_text(boxes)}", rows, diffs_note(diffs), others and OTHERS_NOTE,
                  twins and "⚠️ One with the same name, type, amount, account and period was there already (in the data "
                            "above). Ask the person whether they want both.")

async def writing(work):
    """Run a write to repeats, one save at a time, and turn what goes wrong into an answer."""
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
        logger.error(f"Error writing a repeating transaction: {type(e).__name__}")
        return failure(e)

# --- delete ---

MONTHS_AHEAD = 12  # how far the calendar is read
MAX_PARTS = 12     # most parts of one repeat that a call deletes

# Skipping a later date splits a repeat into parts under the same id. /apix/reminders shows only the current part, whose
# stopDate is then before the gap, while the calendar shows them all. Changing one date, or the dates from a later one on,
# splits it too, without a gap. A delete or a change acts only on the part that has its date.

def months_to(date):
    today = datetime.date.today()
    return (date.year - today.year) * 12 + date.month - today.month

async def calendar_dates(repeat_id, following, last):
    """{date: its link's eventDate} of a repeat, from the month of its next date (following) to the month `last` months
    from this one. Dates before the next one, which this month's page also shows, are left out."""
    found = {}
    for offset in range(max(0, months_to(following)), min(MONTHS_AHEAD, last) + 1):
        found.update(await apix.fetch_repeat_dates(repeat_id, offset))
    return {d: raw for d, raw in found.items() if d >= following}

async def calendar_past(repeat_id, following, date):
    """As calendar_dates, up to the first month that shows a date after this one: (the dates, that month)."""
    found, offset = {}, max(0, months_to(following))
    while offset <= MONTHS_AHEAD:
        found.update(await apix.fetch_repeat_dates(repeat_id, offset))
        if any(d > date for d in found):
            break
        offset += 1
    return {d: raw for d, raw in found.items() if d >= following}, min(offset, MONTHS_AHEAD)

def next_date(r, date):
    """A repeat's next date, after checking that the date asked for (None: that one) isn't before it or too far ahead."""
    following = apix.parse_day(r.get("nextExecution"))
    if not following:
        raise Problem("Buxfer gives no next date for this repeating transaction, so there's none to change or delete. The "
                      "person can do that in Buxfer. Nothing was changed")
    if date and date < following:
        raise Problem(f"{date} is before the next date, {following}. Only the next date or a later one can be given; a "
                      "transaction Buxfer has already added is an ordinary one (save_transaction, delete_transactions). "
                      "Nothing was changed")
    if date and date != following:
        check_not_far(date)
    return following

def check_not_far(date):
    if months_to(date) > MONTHS_AHEAD:
        raise Problem(f"{date} is more than {MONTHS_AHEAD} months ahead, further than this server checks. Nothing was changed")

def check_shown(date, dates, following):
    if date not in dates:
        raise Problem(f"Buxfer's calendar doesn't show this repeating transaction on {date} (its next date is "
                      f"{following}). Nothing was changed")

async def find_date(r, date, apply_to):
    """(the date a delete is for, the repeat's next date, the calendar's dates up to it, or None when there are none to
    compare with, the last month read). Buxfer opens its form for any date, on the schedule or not, so the date is
    checked here."""
    repeat_id, following = r.get("id"), next_date(r, date)
    if not date or date == following:
        if apply_to == "this_and_future":
            return following, following, None, 0  # nothing should be left to compare
        try:
            dates, last = await calendar_past(repeat_id, following, following)
        except ValueError as e:  # the list has vouched for the date; the answer says what wasn't checked
            logger.warning(f"Couldn't read the calendar before a skip: {type(e).__name__}")
            dates, last = {}, 0
        return following, following, dates if following in dates else None, last
    if apply_to == "one_date":
        dates, last = await calendar_past(repeat_id, following, date)
    else:
        last = months_to(date)
        dates = await calendar_dates(repeat_id, following, last)
    check_shown(date, dates, following)
    return date, following, dates, last

async def check_part_limits(r, date):
    """Check the limits for the part of a repeat that has this date. The list shows only the current part, and another
    could have other accounts, tags or a name of its own, so for those the edit form is read."""
    stop = apix.parse_day(r.get("stopDate"))
    if not r.get("stopDate") or (stop and date <= stop) or not write_policy.repeats_limited():
        return
    _, _, fields = await apix.get_form(
        "/reminder/edit", {"id": r.get("id"), "eventDate": date.isoformat(), "editMode": MODES["this_and_future"]})
    if str(fields.get("reminderId")) != str(r.get("id")) or any(f not in fields for f in OWN_FIELDS):
        raise Problem(f"Buxfer's edit form for {date} wasn't as expected, so the limits can't be checked")
    await check_limits(part_of(r, fields))

async def post_delete(r, date, raw, apply_to, look):
    """Get Buxfer's delete form for a date, check it and post it. raw: the date for the form's address, or "" for the
    next date, which Buxfer starts on."""
    repeat_id = str(r.get("id"))
    token, action, fields, html = await apix.get_form_page("/reminder/delete", {"id": repeat_id, **({"eventDate": raw} if raw else {})})
    check_action(action, DELETE_ACTION)
    if str(fields.get("id")) != repeat_id or apix.parse_day(fields.get("eventDate")) != date:
        raise apix.BuxferError("Buxfer's delete form is for a different repeating transaction or date; nothing was changed")
    # On a part's only date Buxfer gives no choice, just a hidden "event": that date is all there is to delete. The next
    # part may follow without a gap, when this date was changed by itself.
    # A form that has a choice, but not ours, has changed: "event" would then skip a single date
    only_date = fields.get("editMode") == "event" and apix.is_fixed(html, "editMode")
    mode = "event" if only_date else MODES[apply_to]
    if "editMode" not in fields or f'value="{mode}"' not in html:
        raise apix.BuxferError("Buxfer's delete form doesn't have the choice of dates we expect; nothing was changed")
    audit.write([repeat_id], before={repeat_id: details(r)}, action="delete", apply_to=apply_to)
    await send(action, token, {**fields, "editMode": mode}, look)

async def read_left(repeat_id, date, following, last, apply_to):
    """(all repeats, this one or None, its dates in the calendar) after a delete. When nothing from the date on should
    be left, the first such date is enough, so reading stops there."""
    after = await apix.fetch_items("reminders")
    now = by_id(after).get(repeat_id)
    if not now:
        return after, None, set()
    if apply_to == "one_date":
        return after, now, set(await calendar_dates(repeat_id, following, last))
    left = set()
    if first_left(now, left, date):
        return after, now, left
    for offset in range(max(0, months_to(following)), MONTHS_AHEAD + 1):
        left |= {d for d in await apix.fetch_repeat_dates(repeat_id, offset) if d >= following}
        if first_left(now, left, date):
            break
    return after, now, left

def first_left(now, left, date):
    """The first date from this one on that Buxfer still has, or None."""
    upcoming = apix.parse_day(now.get("nextExecution")) if now else None
    return min((d for d in (*left, upcoming) if d and d >= date), default=None)

async def website_delete_repeat(repeat_id, apply_to, date):
    write_policy.check_delete("repeats")
    before = await apix.fetch_items("reminders")
    old = by_id(before).get(repeat_id)
    if not old:
        raise Problem(f"No repeating transaction with id {repeat_id} (see list_repeats); nothing was changed")
    await check_limits(old)
    date, following, dates, last = await find_date(old, date, apply_to)
    await check_part_limits(old, date)

    look = f"Look for repeat {repeat_id} with list_repeats, and at its dates in Buxfer's calendar, first."
    target, raw = date, dates[date] if date != following else ""
    now, rest, posted = old, None, 0
    try:
        while True:
            if posted:  # the next part, which may not be like the first
                await check_limits(now)
                await check_part_limits(now, target)
            await post_delete(old, target, raw, apply_to, look)
            posted, rest = posted + 1, None
            after, now, left = await read_left(repeat_id, date, following, last, apply_to)
            found = first_left(now, left, date) if apply_to == "this_and_future" else None
            if not found or found <= target:
                break
            rest = target = found
            raw = found.isoformat()
            if posted == MAX_PARTS:
                raise Problem(f"It has more than {MAX_PARTS} parts, the most for one call.")
    except Exception as e:
        if not posted:
            raise
        return part_deleted(e, date, rest, old, look) if rest else writes.unchecked(e, look, [format_repeat(old)])
    wrong = what_is_wrong(apply_to, date, following, old, now, None if dates is None else set(dates), left)
    others = others_changed(before, after, repeat_id)
    rows = ["Before:", format_repeat(old), "Now:", format_repeat(now)] if now else [format_repeat(old)]
    if wrong or others:
        return writes.unchecked(Problem(wrong or "other repeating transactions changed."), look, [*rows, *others],
                                others and OTHERS_NOTE)
    audit.done([repeat_id], after={repeat_id: details(now)} if now else None)
    note = ""
    if apply_to == "one_date":
        upcoming = apix.parse_day(now.get("nextExecution"))
        done = f"Skipped {date}. " + (f"The next date is {upcoming}" if upcoming else "It was the last one, so no date is left")
        if dates is None:
            note = ("⚠️ Buxfer's calendar couldn't be compared before and after, so the person should check there "
                    "that no other date is gone.")
        elif any(d > date for d in left) and now.get("stopDate") and iso(now["stopDate"]) < date.isoformat():
            note = ("ℹ️ Buxfer now lists only the dates before the skipped one, so it seems to end there. Its calendar "
                    "still has the later dates.")
    elif not now:
        done = "Deleted the repeating transaction"
    elif date == following:
        done = "Deleted all dates to come. Buxfer still lists the repeating transaction, without any"
    else:
        done = (f"Ended the repeating transaction before {date}. Its earlier dates stay, and Buxfer's calendar shows "
                f"none from then on, {MONTHS_AHEAD} months ahead")
    return answer(f"🗑️ {done} (this can't be undone).", rows, note)

def part_deleted(error, date, rest, old, look):
    """The answer when some parts of a repeat are deleted and a later one isn't. Unlike other unclear writes, this one
    needs another call, which starts at the date that's left."""
    audit.done(matches=False)
    text, rows = explain(error)
    how = (f"{look} To delete the rest, call delete_repeat again with apply_to=this_and_future and date={rest}."
           if not isinstance(error, write_policy.PolicyError) else
           "The rest can't be deleted here unless the person changes that limit. They can also delete it in Buxfer.")
    return answer(f"⚠️ Deleted only in part. Dates from {date} on are gone, but not the ones from {rest} on: a date "
                  f"skipped or changed by itself splits a repeating transaction into parts, and a later part couldn't be deleted: "
                  f"{text}\n\n{how}", ["Before:", format_repeat(old), *rows])

def what_is_wrong(apply_to, date, following, old, now, dates, left):
    """Why a delete didn't read back as asked, or "". dates, left: the calendar's dates before (None when it wasn't
    read) and after."""
    first = date == following
    if not now:
        if apply_to == "this_and_future" and first:
            return ""
        return "the whole repeating transaction is gone from Buxfer's list, not only what was asked."
    upcoming = apix.parse_day(now.get("nextExecution"))
    later = [d for d in dates or () if d > date]
    # A skip may split the repeat, which moves its start and stop. That's fine only when the calendar shows that the
    # dates after the gap are still there, or there were none.
    moved = ["start_date", "next"]
    if apply_to == "this_and_future" or later or (dates is not None and old.get("stopDate")):
        moved.append("stop_date")
    if apply_to == "one_date":
        still, same = date in left or upcoming == date, dates is None or left == dates - {date}
    else:
        still = first_left(now, left, date) is not None
        same = {d for d in left if d < date} == {d for d in dates or () if d < date}
    if still:
        return "Buxfer still shows a date that should be gone."
    if not same or (not first and upcoming != following):
        return "other dates of this repeating transaction changed too."
    if apply_to == "one_date" and first and ((later and upcoming != min(later)) or (not upcoming and not old.get("stopDate"))):
        return "the next date isn't the one that should follow."
    # When the next date was a part of its own, the list has moved on to the next part, which has its own details
    if apply_to == "one_date" and first and iso(old.get("stopDate")) == date.isoformat():
        return "" if details(old)["tags"] == details(now)["tags"] else "its tags changed too."
    if not same_but(old, now, *moved):
        return "other details of this repeating transaction changed too."
    return ""

@tool(name="delete_repeat", title="Delete or skip a repeating transaction", annotations=WRITE)
async def delete_repeat(repeat_id: str, apply_to: inputs.ApplyTo, date: str = "") -> str:
    """Delete one of Buxfer's repeating transactions, or skip one of its dates. Can't be undone. repeat_id comes from list_repeats. apply_to has no default: one_date skips only that date (date is then required) and keeps the rest; this_and_future without a date deletes it from its next date on, so the whole repeat, and with a later date ends it before that date (dates after an earlier skip included). If the person didn't say which dates they mean, ask. date (YYYY-MM-DD) is the next date, or a later one in Buxfer's calendar up to 12 months ahead. A transaction Buxfer has already added is an ordinary one: use delete_transactions or save_transaction for it. One repeat per call. Only works when the server's config allows deletes, writes to repeats, and this one's name or id, accounts and tags. Needs the Buxfer website session (sign_in)."""
    logger.info("Deleting a repeating transaction")
    repeat_id = repeat_id.strip()
    if not (repeat_id.isascii() and repeat_id.isdigit()):
        return "❌ Error: repeat_id is a number from list_repeats"
    if apply_to == "one_date" and not date.strip():
        return "❌ Error: apply_to=one_date needs date, the one date to skip"

    async def work():
        if date.strip():
            web_date(date)
        return await website_delete_repeat(repeat_id, apply_to, apix.parse_day(date))
    return await writing(work)

# --- change ---

WHOLE_ONLY = ("period", "every", "stop_date", "auto_add", "email_alert")  # belong to the schedule, not to one date

def check_change(repeat_id, apply_to, date, a):
    """Raise Problem when the arguments don't make a change, before anything is asked of Buxfer."""
    if not (repeat_id.isascii() and repeat_id.isdigit()):
        raise Problem("repeat_id is a number from list_repeats")
    given = [k for k, v in a.items() if v not in ("", None)]
    if not apply_to:
        raise Problem("With repeat_id, give `apply_to`: one_date, or this_and_future for that date and all later ones. "
                      "If the person didn't say which, ask")
    if not given:
        raise Problem("Nothing to change: give at least one field")
    if apply_to == "one_date":
        if not date:
            raise Problem("apply_to=one_date needs `date`, the one date to change")
        whole = [f"`{k}`" for k in WHOLE_ONLY if k in given]
        if whole:
            raise Problem(f"{', '.join(whole)} can't change for one date only: use apply_to=this_and_future, or leave it out")
        if "tags" in given:
            raise Problem("`tags` can't change for one date only: Buxfer keeps one set of tags for the whole repeating "
                          "transaction. apply_to=this_and_future changes them on all its dates")
    if a["description"] and not a["description"].strip():
        raise Problem("description can't be blank")
    if a["amount"]:
        check_amount(a["amount"])
    for value in (date, a["start_date"], a["stop_date"] if a["stop_date"].lower() != "never" else ""):
        if value:
            web_date(value)
    if a["start_date"]:
        check_not_past(apix.parse_day(a["start_date"]))

class Calendar:
    """One repeat's dates from its next one on, read a month at a time and only as far as needed."""

    def __init__(self, repeat_id, following):
        self.id, self.following, self.dates = repeat_id, following, set()
        self.month = max(0, months_to(following))  # the next one to read

    async def read(self, month):
        while self.month <= min(month, MONTHS_AHEAD):
            self.dates |= {d for d in await apix.fetch_repeat_dates(self.id, self.month) if d >= self.following}
            self.month += 1

    async def after(self, date):
        """The first date after this one, or None when there's none as far ahead as is read."""
        while not any(d > date for d in self.dates) and self.month <= MONTHS_AHEAD:
            await self.read(self.month)
        return min((d for d in self.dates if d > date), default=None)

class Form:
    """Buxfer's edit form for one date of a repeat. alone: the date is a part of its own (changed by itself before, or
    the only one left). Buxfer then has only its "whole schedule" form for it, which this server never sends."""

    def __init__(self, r, date, mode, page):
        self.date, self.mode = date, mode
        self.token, self.action, fields, html = page
        boxes, self.ticked = apix.parse_boxes(html)
        self.alone = fields.get("editMode") == "schedule_event" and fields.get("periodUnit") == "never"
        needed = [*OWN_FIELDS, "startDate", "stopDate", "amount", "periodUnit"]
        if mode == MODES["this_and_future"] and not self.alone:
            needed += ["periodSize", "customPeriodUnit"]
        missing = [f for f in needed if f not in fields] + [b for b in (AUTO_ADD, ALERT) if b not in boxes]
        if missing:
            raise apix.BuxferError(f"Buxfer's edit form for {date} is missing {', '.join(missing)}")
        fields = {**fields, **{f: with_year(fields[f], date) for f in ("startDate", "stopDate")}}
        if (str(fields.get("reminderId")) != str(r.get("id")) or apix.parse_day(fields.get("eventDate")) != date
                or apix.parse_day(fields["startDate"]) != date or not (self.alone or fields.get("editMode") == mode)):
            raise apix.BuxferError(f"Buxfer's edit form for {date} is for something else than was asked for")
        self.boxes, self.html = boxes, html
        self.fields = {k: v for k, v in fields.items() if k and k not in (AUTO_ADD, ALERT)}

    def values(self):
        """What it holds, in the terms of the tool's arguments."""
        return form_values(self.fields, self.ticked, self.mode == MODES["this_and_future"] and not self.alone)

def with_year(text, date):
    """A form's date with its year. Buxfer leaves the current year out ('28 Dec'). A part's end is never before the date
    its form is for, so both are then in that date's year."""
    text = str(text or "").strip()
    full = apix.parse_day(f"{text} {date.year}") if re.fullmatch(r"\d{1,2} [A-Za-z]+", text) else None
    if not full:
        return text
    if full < date:
        raise apix.BuxferError(f"A date in Buxfer's edit form for {date} couldn't be read; nothing was changed")
    return web_date(full.isoformat())

async def read_form(r, date, apply_to):
    mode = MODES[apply_to]
    return Form(r, date, mode, await apix.get_form_page(
        "/reminder/edit", {"id": r.get("id"), "eventDate": date.isoformat(), "editMode": mode}))

def form_period(fields):
    """(unit's code, how many) from the form's three period fields."""
    unit = fields["periodUnit"]
    if unit == "fortnight":
        return UNITS["week"], "2"
    if unit == "custom":
        unit, size = fields["customPeriodUnit"], fields["periodSize"]
    else:
        size = "1"
    if unit not in UNITS.values() or not size.isdecimal():
        raise apix.BuxferError("How often this repeats couldn't be read from Buxfer's edit form")
    return unit, size

def account_id_of(value):
    return "" if value in (None, "", 0, "0") else str(value)

def form_values(fields, ticked, schedule):
    part = part_of({}, fields)
    amount = str(fields["amount"] or "").replace(",", "").strip()
    try:
        amount = f"{abs(float(amount)):.2f}"
    except ValueError:
        pass
    values = {"description": fields["description"], "amount": amount, "type": type_of(part) or fields["transactionType"],
              **{s: account_id_of(part.get(f"{s}Id")) for s in SIDES}, "tags": sorted(tag_list(fields["tagNames"])),
              "auto_add": "yes" if AUTO_ADD in ticked else "no", "email_alert": "yes" if ALERT in ticked else "no"}
    if schedule:
        unit, size = form_period(fields)
        values.update(period=next(k for k, v in UNITS.items() if v == unit), every=size, stop_date=iso(fields["stopDate"]))
    return values

def differences(wanted, got, *ignored):
    """compare() for two readings of a form. A field that only one of them has can't be compared."""
    wanted = {k: ",".join(v) if k == "tags" else v for k, v in wanted.items() if k in got and k not in ignored}
    if wanted.get("amount") == got["amount"]:  # both may be blank
        wanted.pop("amount", None)
    return compare(wanted, got)

def changed_accounts(form, a, ttype, known):
    """(the three account ids to post, the sides that were given)."""
    current, part = type_of(part_of({}, form.fields)), {s: account_id_of(form.fields[f"{s}Id"]) for s in SIDES}
    args = {k: a[k] for k in ("account_id", "account_name", "from_account_id", "to_account_id")}
    source = args["account_id"] or args["account_name"]
    if ttype not in apix.TYPE_CODES:
        raise apix.BuxferError("Buxfer's edit form has a type this server doesn't know; nothing was changed")
    if ttype == "transfer":
        given = {s for s, v in (("fromAccount", args["from_account_id"] or source), ("toAccount", args["to_account_id"])) if v}
        if current == "transfer":
            if "fromAccount" not in given:
                args["from_account_id"] = part["fromAccount"]
            args["to_account_id"] = args["to_account_id"] or part["toAccount"]
    else:
        given = {"account"} if source else set()
        if not source:
            if current == "transfer":
                raise Problem("Changing a transfer to another type needs account_id or account_name")
            args["account_id"] = part["account"]
    if given or ttype != current or any(args[k] for k in ("from_account_id", "to_account_id") if ttype != "transfer"):
        return new_accounts(args, ttype, known), given
    used = SIDES[1:] if ttype == "transfer" else SIDES[:1]
    return {f"{s}Id": part[s] if s in used else "" for s in SIDES}, given

def changed_fields(r, form, a, known, listed):
    """(the form's fields with the changes made, the boxes ticked). listed: whether Buxfer's list shows the part this
    form is for. Then an account that stays must be the one in the list, as the form may start on some other account."""
    fields, ticked = dict(form.fields), set(form.ticked)
    ttype = a["transaction_type"] or type_of(part_of({}, fields))
    accounts, given = changed_accounts(form, a, ttype, known)
    for side in SIDES[1:] if ttype == "transfer" else SIDES[:1]:
        have = {accounts[f"{side}Id"]} - {""}
        if side not in given and ((listed and have != side_ids(r, side)) or (have and side_empty(r, side))):
            raise apix.BuxferError("Buxfer's edit form has another account than this repeating transaction, which would "
                                   "be saved with the change. Nothing was changed")
    fields.update(accounts)
    chosen = {}
    if a["transaction_type"]:
        chosen["transactionType"] = str(apix.TYPE_CODES[ttype])
    if a["period"] or a["every"]:
        unit, size = form_period(fields)
        unit, size = UNITS.get(a["period"], unit), str(a["every"] or size)
        chosen.update(periodUnit=unit if size == "1" else "custom", customPeriodUnit=unit)
        fields["periodSize"] = size
    check_options(form.html, chosen)
    fields.update(chosen)
    if a["description"]:
        fields["description"] = a["description"].strip()
    if a["amount"]:
        fields["amount"] = check_amount(a["amount"])
    if a["tags"]:
        fields["tagNames"] = a["tags"]
    if a["start_date"]:
        fields["startDate"] = web_date(a["start_date"])
    if a["stop_date"]:
        fields["stopDate"] = "" if a["stop_date"].lower() == "never" else web_date(a["stop_date"])
    if (a["start_date"] or a["stop_date"]) and not form.alone:
        stop = apix.parse_day(fields["stopDate"])
        if form.mode == MODES["this_and_future"] and stop and stop < apix.parse_day(fields["startDate"]):
            raise Problem(f"It would stop on {stop}, before its first date. Nothing was changed")
    for box, field in ((AUTO_ADD, "auto_add"), (ALERT, "email_alert")):
        if a[field] is not None:
            (ticked.add if a[field] else ticked.discard)(box)
    return fields, ticked

class Change:
    """The change to one part of a repeat: its form as it was, and what to post."""

    def __init__(self, r, form, a, known, listed):
        self.date, self.form = form.date, form
        self.fields, ticked = changed_fields(r, form, a, known, listed)
        self.post = {**self.fields, "editMode": form.mode, **{b: form.boxes[b] for b in ticked}}
        self.before = form.values()
        self.wanted = form_values(self.fields, ticked, "every" in self.before)
        self.day = apix.parse_day(self.fields["startDate"])

    def needed(self, *ignored):
        return self.day != self.date or bool(differences(self.wanted, self.before, *ignored))

class Limits:
    """check_limits for the parts of one repeat, once for each different content."""

    def __init__(self, r):
        self.r, self.passed = r, []

    async def check(self, *contents):
        for fields in contents:
            part = part_of(self.r, fields)
            del part["amount"]
            if part not in self.passed:
                await check_limits(part)
                self.passed.append(part)

SCHEDULE = ("period", "every", "start_date", "stop_date")

class Parts:
    """A repeat's edit forms before a change, each read once, and where its parts end."""

    def __init__(self, r, calendar, apply_to):
        self.r, self.calendar, self.apply_to, self.forms = r, calendar, apply_to, {}
        self.listed_to = apix.parse_day(r.get("stopDate"))
        if r.get("stopDate") and not self.listed_to:
            raise apix.BuxferError("The date this repeating transaction ends couldn't be read; nothing was changed")

    def listed(self, date):
        """Whether the list shows the part that has this date."""
        return not self.listed_to or date <= self.listed_to

    async def form(self, date):
        if date not in self.forms:
            self.forms[date] = await read_form(self.r, date, self.apply_to)
        return self.forms[date]

    async def after(self, form):
        """(the last date of this form's part, or None when it has no end; the next part's first date, or None)."""
        if form.alone:
            end = form.date
        else:
            end = apix.parse_day(form.fields["stopDate"])
            if not end and (form.fields["stopDate"] or (self.listed(form.date) and self.listed_to)):
                raise apix.BuxferError("The date this repeating transaction ends isn't as expected in Buxfer's edit form; "
                                       "nothing was changed")
        return end, await self.calendar.after(max(end, form.date)) if end else None

class Plan:
    """changes: what to send. stuck: dates that need a change but can't get it. rest: where to go on, when there are
    more parts than one call takes. end: the last date of the last part, when it has one."""

    def __init__(self, changes=(), stuck=(), rest=None, end=None):
        self.changes, self.stuck, self.rest, self.end = list(changes), list(stuck), rest, end

    def not_changed(self):
        """Notes on the dates that nothing was sent for, for every answer after a save."""
        return (self.stuck and f"⚠️ {STUCK.format(day_list(self.stuck))}.",
                self.rest and f"⚠️ Nothing was sent for the dates from {self.rest} on. {self.go_on()}")

    def go_on(self):
        return (f"This has more than {MAX_PARTS} parts, the most for one call. For the rest, call save_repeat with the same "
                f"fields, apply_to=this_and_future and date={self.rest}.")

async def check_tag_limits(parts, following, tags, limits):
    """Check the limits for every part, as new tags reach them all, whichever dates the change is for."""
    if not write_policy.repeats_limited():
        return
    date, count = following, 0
    while date:
        if count == MAX_PARTS:
            raise Problem(f"Its tags can't change here: they're shared by all its parts, and it has more than {MAX_PARTS}, "
                          "the most that are checked against the limits. Nothing was changed")
        form = await parts.form(date)
        await limits.check(form.fields, {**form.fields, "tagNames": tags})
        _, date = await parts.after(form)
        count += 1

PERIOD_MONTHS = {"day": 0, "week": 0, "month": 1, "year": 12}

def check_can_extend(form, end, stop_date):
    """Refuse to move or remove an end when a later part could be past what the calendar shows: they would overlap."""
    if not end or not stop_date or (stop_date.lower() != "never" and apix.parse_day(stop_date) <= end):
        return
    values = form.values()
    if months_to(end) + 2 * max(1, PERIOD_MONTHS[values["period"]] * int(values["every"])) > MONTHS_AHEAD:
        raise Problem(f"Its end, {end}, can't move later here: a date after it may only have been skipped, and Buxfer's "
                      f"calendar is read {MONTHS_AHEAD} months ahead, too few to tell. The person can change it in Buxfer. "
                      "Nothing was changed")

async def plan_changes(parts, date, a, known, limits):
    """A repeat may be in parts, and a save reaches only the part that has its date, so there's a change for each."""
    given = [f"`{k}`" for k in SCHEDULE if a[k] not in ("", None)]
    changes, alone, count, end = [], [], 0, None
    while date and count < MAX_PARTS:
        form = await parts.form(date)
        if form.alone and given:
            return Plan(stuck=[date])
        change = Change(parts.r, form, a, known, parts.listed(date))
        await limits.check(form.fields, change.fields)
        count += 1
        if form.alone:
            alone.append(change)
        elif change.needed():
            changes.append(change)
        if parts.apply_to == "one_date":
            date = None
            break
        end, date = await parts.after(form)
        if date and given:
            raise Problem(f"{', '.join(given)} can't change here: a date of this repeating transaction was skipped or "
                          "changed by itself, so Buxfer keeps the later dates apart, and only some would change. Instead, "
                          "delete_repeat can end it and save_repeat make a new one. Nothing was changed")
        if given:
            check_can_extend(form, end, a["stop_date"])
    # The tags of a date that's alone change with those of the other dates, if any are sent
    ignored = ["tags"] if changes else []
    return Plan(changes, [c.date for c in alone if c.needed(*ignored)], date, end)

def day_list(dates):
    return ", ".join(map(str, dates))

STUCK = ("{} can't be changed here: Buxfer keeps a date that was changed by itself, or that is the only one left, apart, "
         "with a form this server doesn't use. The person can change it in Buxfer")

FAR_NOTE = (f"It has an end, and later dates were looked for only {MONTHS_AHEAD} months ahead. If a date further on was "
            "skipped or changed by itself, the ones after it weren't changed.")

def shown(r, day_, fields, values, names, one_date):
    """format_repeat for a part, from an edit form's fields and values."""
    part = {**part_of(r, fields, names), "amount": values["amount"]}
    if one_date or "every" not in values:
        return format_repeat({**part, "only": day_.isoformat()})
    return format_repeat({**part, "periodUnit": values["period"], "periodSize": int(values["every"]),
                          "startDate": day_.isoformat(), "stopDate": values["stop_date"]})

async def website_change_repeat(repeat_id, apply_to, date, a):
    write_policy.check_on("repeats")
    before = await apix.fetch_items("reminders")
    old = by_id(before).get(repeat_id)
    if not old:
        raise Problem(f"No repeating transaction with id {repeat_id} (see list_repeats); nothing was changed")
    await check_limits(old)
    following = next_date(old, date)
    date, one_date = date or following, apply_to == "one_date"
    a = {**a, "tags": await check_tags(a["tags"])}
    day_ = apix.parse_day(a["start_date"]) or date  # where the date goes
    if day_ == date:
        a["start_date"] = ""
    calendar = Calendar(repeat_id, following)
    upcoming = await calendar.after(date)
    check_shown(date, calendar.dates, following)
    earlier = max((d for d in calendar.dates if d < date), default=None)
    if day_ != date:
        check_not_far(day_)
        if (earlier and day_ <= earlier) or (one_date and upcoming and day_ >= upcoming):
            raise Problem(f"{date} can't move to {day_}: it must stay "
                          + " and ".join([f"after {earlier}"] * bool(earlier) + [f"before {upcoming}"] * bool(one_date and upcoming))
                          + ", its nearest other dates. Nothing was changed")
    known = await apix.fetch_items("accounts")
    limits = Limits(old)
    parts = Parts(old, calendar, apply_to)
    if a["tags"]:
        await check_tag_limits(parts, following, a["tags"], limits)
    plan = await plan_changes(parts, date, a, known, limits)
    changes = plan.changes
    if not changes:
        stuck = f"{STUCK.format(day_list(plan.stuck))}. " if plan.stuck else ""
        if plan.rest:
            raise Problem(f"{stuck}Nothing was sent: up to {plan.rest} there's nothing {'else ' if stuck else ''}to change. "
                          f"{plan.go_on()}")
        far = f". {FAR_NOTE}" if plan.end and not one_date else ""
        if stuck:
            raise Problem(f"{stuck}Nothing was changed{far}")
        raise Problem(f"It's already like that, so nothing was sent{far}")
    nearby = upcoming or earlier if one_date else earlier  # a date that must stay as it is
    neighbour = (await read_form(old, nearby, "one_date")).values() if nearby else None
    last = max(months_to(d) for d in (upcoming or date, day_, changes[-1].date))
    await calendar.read(last)

    look = f"Look at repeat {repeat_id} with list_repeats, and at its dates in Buxfer's calendar, first."
    given = [k for k, v in a.items() if v not in ("", None)]
    sent, change = [], None
    try:
        for change in changes:
            if sent:  # the saves so far may have changed this part's form, and set its tags
                change = Change(old, await read_form(old, change.date, apply_to), a, known, False)
                if change.form.alone:
                    raise Problem("Buxfer's edit form for it changed meanwhile.")
                await limits.check(change.form.fields, change.fields)
                if not change.needed():
                    continue
            check_action(change.form.action, SAVE_ACTION)
            audit.write([repeat_id], given, before={repeat_id: changes[0].before}, action="edit", apply_to=apply_to)
            await send(change.form.action, change.form.token, change.post, look)
            sent.append(change)
    except Exception as e:
        if not sent:
            raise
        return part_changed(e, date, change.date, ["Before:", format_repeat(old)], look, plan, bool(a["tags"]))
    try:
        return await read_changed(before, old, date, sent, plan, calendar, last, nearby, neighbour, one_date, look,
                                  {str(x.get("id")): x.get("name") for x in known}, bool(a["tags"]))
    except Exception as e:  # whatever went wrong, it's saved: never a failure
        return writes.unchecked(e, look, ["Before:", format_repeat(old)], *plan.not_changed())

def part_changed(error, date, rest, rows, look, plan, tagged):
    """The answer when a part of a repeat couldn't be saved after others were. The same call again is safe: parts that
    are as asked aren't sent again."""
    audit.done(matches=False)
    text, own = explain(error)
    unsure = getattr(error, "unsure", False)
    how = ("The rest can't be changed here unless the person changes that limit. They can also change it in Buxfer."
           if isinstance(error, write_policy.PolicyError) else
           f"{'' if unsure else look + ' '}To change the rest, call save_repeat again with the same fields, "
           f"apply_to=this_and_future and date={rest}.")
    return answer(f"⚠️ Changed only in part: a date skipped or changed by itself splits a repeating transaction into parts. "
                  f"Buxfer accepted the change for the dates from {date} up to {rest}, but it wasn't checked. "
                  + (f"Whether the part from {rest} on was changed isn't clear" if unsure else
                     f"The dates from {rest} on weren't changed") + f": {text}\n\n{how}", [*rows, *own],
                  plan.stuck and f"⚠️ {STUCK.format(day_list(plan.stuck))}.",
                  tagged and "ℹ️ Tags belong to the whole repeating transaction, so all its dates should have the new ones.")

async def read_changed(before, old, asked, sent, plan, calendar, last, nearby, neighbour, one_date, look, names, tagged):
    repeat_id, first = str(old.get("id")), sent[0]
    date, day_, following = first.date, first.day, calendar.following
    apply_to = "one_date" if one_date else "this_and_future"
    after = await apix.fetch_items("reminders")
    now, others = by_id(after).get(repeat_id), others_changed(before, after, repeat_id)
    if not now:
        return writes.unchecked(Problem("the repeating transaction is gone from Buxfer's list."), look,
                                ["Before:", format_repeat(old), *others], others and OTHERS_NOTE, *plan.not_changed())
    wrong, rows, diffs = [], [], {}
    for change in sent:
        form = await read_form(old, change.day, apply_to)
        got = form.values()
        diffs.update(differences(change.wanted, got))
        rows += ["Before:", shown(old, change.date, change.form.fields, change.before, names, one_date),
                 "Now:", shown(old, change.day, form.fields, got, names, one_date)]
        if change is first:
            boxes = got
    if neighbour is not None and differences(neighbour, (await read_form(old, nearby, "one_date")).values(),
                                             *(["tags"] if tagged else [])):
        wrong.append(f"another date, {nearby}, changed too")

    # The calendar: the dates before this one stay, and so do the later ones unless the schedule itself was changed
    seen = Calendar(repeat_id, min(following, day_))
    await seen.read(last)
    kept = {d for d in calendar.dates if months_to(d) <= last}
    reschedule = not one_date and any(first.wanted.get(k) != first.before.get(k) for k in ("period", "every", "stop_date"))
    if one_date or (day_ == date and not reschedule):
        right = seen.dates == (kept - {date}) | {day_}
    else:
        left = {d for d in seen.dates if d < day_ or d == date != day_ and (date - day_).days < 28
                and first.wanted.get("period") in ("month", "year")}  # the old date must be gone
        stop = apix.parse_day(first.wanted.get("stop_date"))
        ends = set(seen.dates)
        if stop:
            for month in {months_to(stop), months_to(stop) + 1}:
                if 0 <= month <= MONTHS_AHEAD:
                    ends |= set(await apix.fetch_repeat_dates(repeat_id, month))
        right = day_ in seen.dates and left == {d for d in kept if d < date} and not (stop and any(d > stop for d in ends))
    if not right:
        wrong.append("its dates in Buxfer's calendar aren't as expected")

    # The list shows the part with the next date
    upcoming = apix.parse_day(now.get("nextExecution"))
    if date > following:
        if upcoming != following or not same_but(old, now, "stop_date", *(["tags"] if tagged else [])):
            wrong.append("its earlier dates changed too")
    elif upcoming != day_ and day_ != datetime.date.today():  # one that starts today has a later next date
        wrong.append("its next date isn't as expected")

    # A part that this server didn't notice would still be as it was: look at a date far ahead
    end = sent[-1]
    if not one_date and not plan.rest and not end.fields["stopDate"]:
        far = max(await apix.fetch_repeat_dates(repeat_id, MONTHS_AHEAD), default=None)
        if far and far > end.day and far not in plan.stuck:
            form = await read_form(old, far, apply_to)
            if not form.alone and differences(end.wanted, form.values()):
                wrong.append(f"a later date, {far}, isn't as asked")

    audit.done([repeat_id], after={repeat_id: boxes}, matches=not (diffs or wrong or others or plan.rest))
    rows += [*(f"  ⚠️ {line}" for line in diffs.values()), *others]
    if diffs or wrong or others:
        what = "; ".join(wrong) or ("not everything was saved as asked" if diffs else "other repeating transactions changed")
        return answer(f"⚠️ Buxfer accepted the change, but {what}. Don't send it again. {look}", rows, diffs_note(diffs),
                      others and OTHERS_NOTE, *plan.not_changed())
    moved = f", now on {day_}" if day_ != date else ""
    head = (f"✅ Changed {date} only{moved}. The other dates stay as they were." if one_date else
            f"⚠️ Changed only in part: the dates from {asked} up to {plan.rest}"
            + (f", but not {day_list(plan.stuck)}." if plan.stuck else ".") if plan.rest else
            f"⚠️ Changed the dates from {asked} on, but not {day_list(plan.stuck)}." if plan.stuck else
            f"✅ Changed {date}{moved} and the dates after it.")
    return answer(f"{head} {boxes_text(boxes)}", rows, *plan.not_changed(),
                  plan.end and end.fields["stopDate"] and not one_date and not plan.rest and f"ℹ️ {FAR_NOTE}",
                  tagged and asked > following and "ℹ️ Tags belong to the whole repeating transaction, so its earlier "
                                                  "dates have the new ones too.")

@tool(name="save_repeat", title="Add or change a repeating transaction", annotations=WRITE)
async def save_repeat(repeat_id: str = "", apply_to: inputs.ApplyToChange = "", date: str = "", description: str = "", amount: inputs.OptionalNumber = None, period: inputs.Period = "", every: inputs.Every = None, start_date: str = "", stop_date: str = "", transaction_type: inputs.SaveType = "", account_id: str = "", account_name: str = "", from_account_id: str = "", to_account_id: str = "", tags: inputs.Names = [], auto_add: inputs.YesNo = None, email_alert: inputs.YesNo = None) -> str:
    """Create or change a repeating transaction in Buxfer; repeat_id (from list_repeats) decides.
    Without repeat_id a new one is made: description (its name), amount (more than 0), period, start_date and an account are required. Buxfer then ADDS THE TRANSACTION BY ITSELF on each date, unless auto_add=false, which makes a reminder only. transaction_type is expense (default), income, refund or transfer. Give account_id or account_name; for a transfer, from_account_id and/or to_account_id. period is day, week, month or year, and every (1 to 31, default 1) how many of them: every 2 weeks is period=week, every=2. start_date (YYYY-MM-DD, today or later) is the first date; stop_date is optional. tags: a list of full names of existing tags. email_alert=true makes Buxfer email the person on each date.
    With repeat_id, only the fields you pass change, and apply_to is required, with no default: one_date changes only date (then required); this_and_future changes that date and all later ones, or every date still to come when date is left out. If the person didn't say which dates they mean, ask. date is the next date, or a later one in Buxfer's calendar up to 12 months ahead. To change period, give every too, or it keeps the old one. start_date then moves that date (with this_and_future, the ones after it too), and stop_date=never removes the end. one_date can't change period, every, stop_date, auto_add, email_alert or tags. Tags belong to the whole repeating transaction: with this_and_future and a later date, they change on its earlier dates too. A date that was changed by itself can't be changed again here; the answer names any that were left as they are.
    A transaction Buxfer has already added is an ordinary one: correct it with save_transaction. If the person didn't say when it starts or how often it repeats, ask. The answer shows it as Buxfer reads it back. Only works when the server's config allows writes to repeats, and this name, account and tags, old and new. Needs the Buxfer website session (sign_in)."""
    logger.info("Saving a repeating transaction")
    a = dict(description=description, amount=number_text(amount), period=period, start_date=start_date, every=every,
             stop_date=stop_date, transaction_type=transaction_type, account_id=account_id, account_name=account_name,
             from_account_id=from_account_id, to_account_id=to_account_id, tags=joined(tags), auto_add=auto_add,
             email_alert=email_alert)
    a = {k: v.strip() if isinstance(v, str) and k != "description" else v for k, v in a.items()}
    repeat_id, date = repeat_id.strip(), date.strip()
    if not repeat_id and (apply_to or date):
        return "❌ Error: apply_to and date are for changing a repeating transaction: give its repeat_id too, or leave them out to create one"
    if not repeat_id:
        return await writing(lambda: website_create_repeat(a))
    try:
        check_change(repeat_id, apply_to, date, a)
    except Problem as e:
        return failure(e)
    return await writing(lambda: website_change_repeat(repeat_id, apply_to, apix.parse_day(date), a))
