"""Several transactions at once: delete_transactions and edit_transactions (bulk edit)."""
import json

from mcp.server.mcpserver import Context
from pydantic import BaseModel, Field

from .. import apix, audit, inputs, write_policy, writes
from ..app import WRITE, logger, tool
from ..formatting import Problem, answer, day, explain, explain_sent, failure, fmt_amount, format_txn_account, ident, name_of, quote, quote_memo, word
from ..inputs import joined, number_text
from ..website import web_txn, with_note
from ..writes import BULK_MAX, DELETE_MAX, MEMO_MAX, STATUS_CODES, check_amount, check_tags, check_transactions, compare, date_note, ids_of, readback, snapshot, web_date
from .transactions import FORM_FIELDS, account_diffs, kept_accounts

# === DELETE: transactions on the website ===

class ConfirmDelete(BaseModel):
    confirm: bool = Field(description="Delete these transactions? Buxfer can restore them for 45 days.")

class ConfirmChange(BaseModel):
    confirm: bool = Field(description="Change these transactions?")

def delete_line(t):
    w = web_txn(t)
    return (f"• {ident(w['id'])}: {day(w.get('date'))} {name_of(w, 'description')} | {word(w.get('type'))} "
            f"{fmt_amount(w.get('amount'))} | {format_txn_account(w)} | {word(w.get('status'))}")

def tags_line(t):
    """All of a transaction's tags, each quoted as a tag's name may hold a comma."""
    if t.get("tagNames") is None:
        return "tags: not given by Buxfer"
    return "tags: " + ", ".join(map(quote, t["tagNames"])) if t["tagNames"] else "no tags"

def bulk_question(verb):
    return lambda found: f"{verb} these {len(found)} Buxfer transactions?"

async def read_transaction(tid, undone):
    """The transaction, or None when Buxfer says it has none that can be read. Anything else that goes wrong (a timeout,
    say) stops the call: it says nothing about the transaction. undone: what to say then."""
    try:
        return await apix.fetch_transaction(tid)
    except apix.RefusedError:
        return None
    except ValueError as e:
        text, rows = explain(e)
        raise Problem(f"{undone}, because transaction {tid} couldn't be read: {text}", rows) from None

async def check_whole(ids, done, missing, after=""):
    """The transactions, read and checked, or why none can be deleted or changed: any that's missing, deleted or in a
    split stops the call. done: 'deleted'. missing: what to say about one that isn't found. after: words after each problem."""
    found, problems = [], []
    for tid in ids:
        t = await read_transaction(tid, f"Nothing was {done}")
        if t is None:
            problems.append(f"{tid}: {missing}{after}")
            continue
        locked = await writes.why_locked(t)
        if locked:
            problems.append(f"{tid}: {locked}{after}")
        else:
            found.append(t)
    if problems:
        return f"❌ Nothing was {done}:\n" + "\n".join(f"• {p}" for p in problems)
    await check_transactions(found)
    return found

async def check_deletable(ids):
    """The transactions, read and checked, or why none can be deleted."""
    write_policy.check_delete()
    return await check_whole(ids, "deleted", "not found (or the top of a split, which this server can't delete yet)")

async def website_delete_transactions(ids, ctx):
    found, note, stop = await writes.confirmed(ctx, lambda: check_deletable(ids), delete_line, bulk_question("Delete"),
                                               "deleted", ConfirmDelete)
    if stop:
        return stop
    lines = [delete_line(t) for t in found]

    deleted = []
    for n, t in enumerate(found):
        tid = str(t.get("id"))
        accepted = False
        try:
            token, action, fields = await apix.get_form("/transaction/delete", {"id": tid})
            if str(fields.get("id")) != tid or str(fields.get("tid", tid)) != tid:
                raise apix.BuxferError("Buxfer's delete form is for a different transaction; it wasn't deleted")
            audit.write([tid], before=snapshot(t))
            await apix.post_form(action, token, fields)
            accepted = True
            await check_deleted(tid)
        except Exception as e:  # stop at the first surprise: the website may have changed
            if accepted:
                text, rows = explain_sent(e)
                e = Problem(f"Buxfer accepted the delete, but it couldn't be confirmed: {text}", rows)
            return with_note(note, writes.stopped(len(found), lines[n], e, deleted))
        deleted.append(lines[n])
    return note + answer(f"🗑️ Deleted {len(deleted)} transaction{'s' if len(deleted) != 1 else ''} "
                         "(Buxfer can restore them for 45 days):", deleted)

async def check_deleted(tid):
    """Raise unless Buxfer says the transaction is deleted."""
    if not await writes.is_deleted(tid):
        raise apix.BuxferError("Buxfer still shows it after the delete")

@tool(name="delete_transactions", title="Delete transactions", annotations=WRITE)
async def delete_transactions(
        transaction_ids: inputs.about(inputs.Names, "Up to 50, from list_transactions"),
        ctx: Context = None,
) -> str:
    """Delete Buxfer transactions. The person can restore them in Buxfer for 45 days. Each is checked first: if any is missing, part of a split or not allowed, nothing is deleted. More than one needs the person's OK in the app's own dialog; in an app without one, a call takes at most 5 (the server's config can change that)."""
    logger.info("Deleting transactions")
    try:
        ids = ids_of(joined(transaction_ids), DELETE_MAX)
    except Problem as e:
        return failure(e)
    return await writes.save(lambda: website_delete_transactions(ids, ctx), "deleting transactions")

# === BULK EDIT: several transactions at once, on the website ===

BULK_FIELDS = ("description", "amount", "date", "memo", "url", "status", "tagsToAdd", "tagsToRemove",
               "bulkSelectedTids", "actionName", "hasProvidedEditInputs")

def tag_set(t):
    return {x.lower() for x in t.get("tagNames") or []}

def tag_names(text):
    """The names in a comma-separated list of tags, to compare."""
    return {x.lower() for x in text.split(",") if x}

def fill_wanted(fields, wanted):
    """Put the fields to change on an edit form."""
    for field in ("description", "amount", "memo", "url"):
        if field in wanted:
            fields[field] = wanted[field]
    if "date" in wanted:
        fields["date"] = web_date(wanted["date"])
    if "status" in wanted:
        fields["status"] = STATUS_CODES[wanted["status"]]

def single_edit_fields(t, fields, wanted, add, remove_set):
    """One transaction's own edit form, filled in: Buxfer's bulk-edit dialog only works for two or more."""
    if str(fields.get("parentTid")) != str(t.get("id")):
        raise apix.BuxferError("Buxfer's edit form is for a different transaction; nothing was changed")
    missing = [f for f in FORM_FIELDS if f not in fields]
    if missing:
        raise apix.BuxferError(f"Buxfer's form is missing {', '.join(missing)}; nothing was changed")
    fields = dict(fields)
    if "periodUnit" in fields:
        fields["periodUnit"] = "never"  # any other value makes a repeating transaction
    # Always send the full date: the form shows this year's dates without a year
    fields["date"] = web_date(t["date"])
    fill_wanted(fields, wanted)
    old_tags = t["tagNames"] if t.get("tagNames") is not None else [x for x in fields["tagNames"].split(",") if x]
    tags = [x for x in old_tags if x.lower() not in remove_set]
    have = {x.lower() for x in tags}
    fields["tagNames"] = ",".join(tags + [x for x in add.split(",") if x and x.lower() not in have])
    return fields

async def bulk_edit_form(token, ids, wanted, add, remove):
    """Buxfer's bulk-edit dialog for these transactions, filled in: (token, action, fields)."""
    tids = ",".join(ids)
    token, action, fields = await apix.post_for_form("/w/transaction/bulk/action", token, {
        "select-all": "off", "isReconcileMode": "false", "hasSelectedAllInView": "false",
        "bulkSelectedTids": tids, "numTotalTransactions": str(len(ids)), "target": "bulk-edit",  # Buxfer errors when blank
        "filterParams": json.dumps({"amountType": "paid"}), "actionName": "edit"})
    missing = [f for f in BULK_FIELDS if f not in fields]
    if missing:
        raise apix.BuxferError(f"Buxfer's bulk-edit form is missing {', '.join(missing)}; nothing was changed")
    if fields["bulkSelectedTids"] != tids or fields["actionName"] != "edit":
        raise apix.BuxferError("Buxfer's bulk-edit form is for other transactions; nothing was changed")
    fields = {k: v for k, v in fields.items() if k}
    fill_wanted(fields, wanted)
    fields["tagsToAdd"], fields["tagsToRemove"] = add, remove
    return token, action, fields

async def website_bulk_edit(ids, a, ctx):
    wanted = {}
    if a["description"]:
        wanted["description"] = a["description"]
    if a["amount"]:
        wanted["amount"] = check_amount(a["amount"])
    if a["date"]:
        web_date(a["date"])
        wanted["date"] = a["date"]
    if a["status"]:
        if a["status"].lower() not in STATUS_CODES:
            return "❌ Error: status must be cleared, pending or reconciled"
        wanted["status"] = a["status"].lower()
    if a["memo"]:
        if len(a["memo"]) > MEMO_MAX:
            return f"❌ Error: memo is {len(a['memo'])} characters; Buxfer keeps at most {MEMO_MAX}"
        wanted["memo"] = a["memo"]
    if a["url"]:
        wanted["url"] = a["url"]
    if not wanted and not a["tags_to_add"] and not a["tags_to_remove"]:
        return "❌ Error: Nothing to change: give at least one field"

    add = remove = ""
    async def check():
        """The transactions, read and checked, or why none can be changed. Looks the tags up too."""
        nonlocal add, remove
        add = await check_tags(a["tags_to_add"]) if a["tags_to_add"] else ""
        remove = await check_tags(a["tags_to_remove"]) if a["tags_to_remove"] else ""
        if tag_names(add) & tag_names(remove):
            return "❌ Error: a tag can't be both added and removed"
        found = await check_whole(ids, "changed", "not found (or the top of a split)", ": this server can't bulk-edit it")
        if isinstance(found, str):
            return found
        write_policy.check_transaction_tags([((), add.split(",")), (remove.split(","), ())])
        if wanted.get("status") == "reconciled":
            write_policy.check_reconcile([t.get("status") for t in found])
        return found

    found, note, stop = await writes.confirmed(ctx, check, delete_line, bulk_question("Change"), "changed", ConfirmChange)
    if stop:
        return stop

    token, action, fields = await apix.get_form("/transaction/edit", {"id": ids[0]})
    if len(ids) == 1:
        fields = single_edit_fields(found[0], fields, wanted, add, tag_names(remove))
    else:
        token, action, fields = await bulk_edit_form(token, ids, wanted, add, remove)
    changed = list(wanted) + (["tags"] if add or remove else [])
    audit.write(ids, changed, before={k: v for t in found for k, v in snapshot(t).items()})
    await apix.post_form(action, token, fields)

    out, bad, same = [], 0, {}  # same: the new memo and URL, as read back
    for n, t in enumerate(found):
        try:
            after = await apix.fetch_transaction(str(t.get("id")))
            url = await writes.read_url(after.get("id")) if "url" in wanted else None
        except Exception as e:
            return note + writes.unchecked(e, f"Look at transaction {', '.join(ids[n:])} with list_transactions first.",
                                           ["Checked:", *out, *same.values()] if out else (), date_note(wanted.get("date")))
        got = readback(after, url)
        wrong = compare(wanted, got)
        # Said once, as it's the same on every one: 50 long memos would make the answer too long
        same.update({f: f"New {label}, where it saved: {show(got[f])}"
                     for f, label, show in (("memo", "memo", quote_memo), ("url", "URL", quote)) if f in wanted and f not in wrong})
        diffs = [*wrong.values(), *account_diffs(kept_accounts(t), after).values()]
        tags = tag_set(after)
        diffs += [f"tag {quote(x)} wasn't added" for x in add.split(",") if x and x.lower() not in tags]
        diffs += [f"tag {quote(x)} is still there" for x in remove.split(",") if x and x.lower() in tags]
        if remove and after.get("tagNames") is None:
            diffs.append("Buxfer didn't give the tags, so removing them couldn't be checked")
        audit.done(after=snapshot(after, url), matches=not diffs)
        if diffs:
            bad += 1
        status = writes.status_change(t, after)
        out.append(f"{delete_line(after)} | {tags_line(after)}" + (f" | {status}" if status else "") + "".join(f"\n  ⚠️ {d}" for d in diffs))
    head = f"✅ Changed {len(found)} transaction{'s' if len(found) != 1 else ''}"
    if bad:
        head = f"⚠️ Changed {len(found)} transactions, but {bad} didn't read back as asked"
    return note + answer(f"{head} (website):", [*out, *same.values()], date_note(wanted.get("date")))

@tool(name="edit_transactions", title="Edit several transactions", annotations=WRITE)
async def edit_transactions(
        transaction_ids: inputs.about(inputs.Names, "Up to 50, from list_transactions"),
        description: str = "",
        amount: inputs.about(inputs.OptionalNumber, "More than 0") = None,
        date: inputs.about(str, "YYYY-MM-DD") = "",
        status: inputs.Status = "",
        memo: inputs.about(str, "Up to 1,000 characters") = "",
        url: str = "",
        tags_to_add: inputs.about(inputs.Names, "Full names of existing tags; the other tags stay") = [],
        tags_to_remove: inputs.about(inputs.Names, "Full names; the other tags stay") = [],
        ctx: Context = None,
) -> str:
    """Change several Buxfer transactions at once. Only the fields you pass change, to the same value on every one. Each is checked first: if any is missing, split or not allowed, nothing changes. More than one needs the person's OK in the app's own dialog; in an app without one, a call takes at most 5 (the server's config can change that)."""
    logger.info("Bulk-editing transactions")
    a = dict(description=description, amount=number_text(amount), date=date, status=status, memo=memo, url=url,
             tags_to_add=joined(tags_to_add), tags_to_remove=joined(tags_to_remove))
    try:
        ids = ids_of(joined(transaction_ids), BULK_MAX)
    except Problem as e:
        return failure(e)
    return await writes.save(lambda: website_bulk_edit(ids, a, ctx), "bulk-editing transactions")
