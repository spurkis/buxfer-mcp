"""Several transactions at once: delete_transactions and edit_transactions (bulk edit)."""
import json

from mcp.server.mcpserver import Context
from pydantic import BaseModel, Field

from .. import apix, audit, inputs, write_policy, writes
from ..app import WRITE, logger, tool
from ..formatting import Problem, answer, day, explain, explain_sent, failure, fmt_amount, format_txn_account, ident, name_of, quote, word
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

async def check_deletable(ids):
    """The transactions, read and checked, or why none can be deleted."""
    write_policy.check_delete()
    found, problems = [], []
    for tid in ids:
        t = await read_transaction(tid, "Nothing was deleted")
        if t is None:
            problems.append(f"{tid}: not found (or the top of a split, which this server can't delete yet)")
            continue
        if t.get("isSplit") or t.get("canEdit") is False:
            problems.append(f"{tid}: part of a split (remove it with unsplit_transaction first)")
        else:
            found.append(t)
    if problems:
        return "❌ Nothing was deleted:\n" + "\n".join(f"• {p}" for p in problems)
    await check_transactions(found)
    return found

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
    try:
        await apix.get_form("/transaction/edit", {"id": tid})
    except apix.BuxferError as e:
        if "deleted" in e.says.lower():
            return
        raise
    raise apix.BuxferError("Buxfer still shows it after the delete")

@tool(name="delete_transactions", title="Delete transactions", annotations=WRITE)
async def delete_transactions(transaction_ids: inputs.Names, ctx: Context = None) -> str:
    """Delete Buxfer transactions by id (a list of up to 50; ids from list_transactions). Buxfer keeps deleted transactions restorable for 45 days. Every transaction is checked first: nothing is deleted if any id is missing, part of a split, or in an account the server's config doesn't allow. Deleting more than one asks the person to confirm in the app's own dialog; where the app has none, one call takes at most 5 (the server's config can change that). Each delete is checked afterwards. Needs the Buxfer website session (sign_in)."""
    logger.info("Deleting transactions")
    try:
        ids = ids_of(joined(transaction_ids), DELETE_MAX)
    except Problem as e:
        return failure(e)
    return await writes.save(lambda: website_delete_transactions(ids, ctx), "deleting transactions")

# === BULK EDIT: several transactions at once, on the website ===

BULK_FIELDS = ("description", "amount", "date", "memo", "url", "status", "tagsToAdd", "tagsToRemove",
               "bulkSelectedTids", "actionName", "hasProvidedEditInputs")

async def check_writable(ids):
    """Read every transaction first: (found, problems). Split transactions can't be bulk-edited or deleted."""
    found, problems = [], []
    for tid in ids:
        t = await read_transaction(tid, "Nothing was changed")
        if t is None:
            problems.append(f"{tid}: not found (or the top of a split)")
            continue
        if t.get("isSplit") or t.get("canEdit") is False:
            problems.append(f"{tid}: part of a split")
        else:
            found.append(t)
    return found, problems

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
        return "❌ Error: Provide at least one field to change"

    add = remove = ""
    async def check():
        """The transactions, read and checked, or why none can be changed. Looks the tags up too."""
        nonlocal add, remove
        add = await check_tags(a["tags_to_add"]) if a["tags_to_add"] else ""
        remove = await check_tags(a["tags_to_remove"]) if a["tags_to_remove"] else ""
        if tag_names(add) & tag_names(remove):
            return "❌ Error: a tag can't be both added and removed"
        found, problems = await check_writable(ids)
        if problems:
            return "❌ Nothing was changed:\n" + "\n".join(f"• {p}: this server can't bulk-edit it" for p in problems)
        await check_transactions(found)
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

    out, bad = [], 0
    for n, t in enumerate(found):
        try:
            after = await apix.fetch_transaction(str(t.get("id")))
            url = await writes.read_url(after.get("id")) if "url" in wanted else None
        except Exception as e:
            return note + writes.unchecked(e, f"Look at transaction {', '.join(ids[n:])} with list_transactions first.",
                                           ["Checked:", *out] if out else (), date_note(wanted.get("date")))
        diffs = [*compare(wanted, readback(after, url)).values(), *account_diffs(kept_accounts(t), after).values()]
        tags = tag_set(after)
        diffs += [f"tag {quote(x)} wasn't added" for x in add.split(",") if x and x.lower() not in tags]
        diffs += [f"tag {quote(x)} is still there" for x in remove.split(",") if x and x.lower() in tags]
        audit.done(after=snapshot(after, url), matches=not diffs)
        if diffs:
            bad += 1
        status = writes.status_change(t, after)
        out.append(delete_line(after) + (f" | {status}" if status else "") + "".join(f"\n  ⚠️ {d}" for d in diffs))
    head = f"✅ Changed {len(found)} transaction{'s' if len(found) != 1 else ''}"
    if bad:
        head = f"⚠️ Changed {len(found)} transactions, but {bad} didn't read back as asked"
    return note + answer(f"{head} (website):", out, date_note(wanted.get("date")))

@tool(name="edit_transactions", title="Edit several transactions", annotations=WRITE)
async def edit_transactions(transaction_ids: inputs.Names, description: str = "", amount: inputs.OptionalNumber = None, date: str = "", status: inputs.Status = "", memo: str = "", url: str = "", tags_to_add: inputs.Names = [], tags_to_remove: inputs.Names = [], ctx: Context = None) -> str:
    """Change several Buxfer transactions at once (a list of up to 50 ids from list_transactions). Only the fields you pass change, on every one of them: description, amount (more than 0), date (YYYY-MM-DD), status (cleared, pending or reconciled), memo (up to 1,000 characters), url. tags_to_add and tags_to_remove are lists of full names of existing tags and leave the other tags alone. Every transaction is checked first: nothing changes if any id is missing, split, or in an account the server's config doesn't allow, or if it doesn't allow a tag to add or remove. Changing more than one asks the person to confirm in the app's own dialog; where the app has none, one call takes at most 5 (the server's config can change that). Each is read back afterwards. Needs the Buxfer website session (sign_in)."""
    logger.info("Bulk-editing transactions")
    a = dict(description=description, amount=number_text(amount), date=date, status=status, memo=memo, url=url,
             tags_to_add=joined(tags_to_add), tags_to_remove=joined(tags_to_remove))
    try:
        ids = ids_of(joined(transaction_ids), BULK_MAX)
    except Problem as e:
        return failure(e)
    return await writes.save(lambda: website_bulk_edit(ids, a, ctx), "bulk-editing transactions")
