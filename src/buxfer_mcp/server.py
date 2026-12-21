#!/usr/bin/env python3
"""
Simple Buxfer MCP Server - Manage your Buxfer transactions and accounts
"""
import asyncio
import json
import os
import re
import sys

from mcp.server.mcpserver import Context
from mcp.types import ClientCapabilities, ElicitationCapability
from pydantic import BaseModel, Field

from . import apix, credentials, public_api, tools, write_policy, writes
from .app import READ_ONLY, SIGN_IN, WRITE, logger, mcp
from .public_api import format_transaction
from .website import AMOUNT_MATCHES, MATCH_TYPES, find_by_name, web_txn, with_source
from .version import __version__
from .writes import (BULK_MAX, DELETE_MAX, MEMO_MAX, STATUS_CODES, check_amount, check_policy, check_tags, compare,
                     confirm_items, parse_ids, readback, split_refs, txn_accounts, web_date)

# Importing tools registers every tool with mcp.
__all__ = ["main", "mcp", "tools"]


# Configuration
LOGIN_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "login.py")
LOGIN_TIMEOUT = 330  # seconds; the script itself gives up after 300

# === DELETE: transactions on the website ===

class ConfirmDelete(BaseModel):
    confirm: bool = Field(description="Delete these transactions? Buxfer can restore them for 45 days.")

class ConfirmChange(BaseModel):
    confirm: bool = Field(description="Change these transactions?")

def delete_line(t):
    w = web_txn(t)
    account = w.get("accountName")
    if w.get("fromAccount") or w.get("toAccount"):
        account = f"{(w.get('fromAccount') or {}).get('name', '')} --> {(w.get('toAccount') or {}).get('name', '')}"
    return f"• {w['id']}: {w.get('date')} {w.get('description')} | {w.get('type')} {w.get('amount')} | {account} | {w.get('status')}"

async def confirm_bulk(ctx, lines, verb="Delete"):
    """Ask the person in the app's own dialog (MCP elicitation). Returns (go_ahead, note)."""
    session = ctx.request_context.session if ctx else None
    if not session or not session.check_client_capability(ClientCapabilities(elicitation=ElicitationCapability())):
        return True, ("ℹ️ This app can't show a confirmation dialog (MCP elicitation), so this relied on "
                      "its tool approval alone.\n\n")
    result = await ctx.elicit(f"{verb} these {len(lines)} Buxfer transactions?\n" + "\n".join(lines),
                              ConfirmDelete if verb == "Delete" else ConfirmChange)
    if result.action == "accept" and result.data.confirm:
        return True, ""
    return False, ""

async def website_delete_transactions(ids, ctx):
    found, problems = [], []
    for n, tid in enumerate(ids):
        if n:
            await asyncio.sleep(apix.PAGE_DELAY)
        try:
            t = await apix.fetch_transaction(tid)
        except apix.SessionError:
            raise
        except ValueError:
            problems.append(f"{tid}: not found (or the top of a split, which this server can't delete yet)")
            continue
        if t.get("isSplit") or t.get("canEdit") is False:
            problems.append(f"{tid}: part of a split (remove it with unsplit_transaction first)")
        else:
            found.append(t)
    if problems:
        return "❌ Nothing was deleted:\n" + "\n".join(f"• {p}" for p in problems)

    accounts = set()
    for t in found:
        accounts |= txn_accounts(t)
    await check_policy(accounts)

    lines = [delete_line(t) for t in found]
    note = ""
    if len(found) > 1:
        go, note = await confirm_bulk(ctx, lines)
        if not go:
            return "🛑 Not confirmed, so nothing was deleted."

    deleted, failed = [], []
    for n, t in enumerate(found):
        tid = str(t.get("id"))
        if n:
            await asyncio.sleep(writes.WRITE_DELAY)
        try:
            token, action, fields = await apix.get_form("/transaction/delete", {"id": tid})
            if str(fields.get("id")) != tid or str(fields.get("tid", tid)) != tid:
                raise apix.BuxferError("Buxfer's delete form is for a different transaction; it wasn't deleted")
            await apix.post_form(action, token, fields)
            await asyncio.sleep(writes.WRITE_DELAY)
            try:
                await apix.get_form("/transaction/edit", {"id": tid})
                raise apix.BuxferError("Buxfer still shows it after the delete")
            except apix.BuxferError as e:
                if "deleted" not in str(e).lower():
                    raise
            deleted.append(lines[n])
        except apix.BuxferError as e:
            failed.append(f"{lines[n]}\n  ❌ {e}")
            break  # stop at the first surprise: the website may have changed

    text = note
    if deleted:
        text += f"🗑️ Deleted {len(deleted)} transaction{'s' if len(deleted) != 1 else ''} (Buxfer can restore them for 45 days):\n" + "\n".join(deleted)
    if failed:
        text += ("\n\n" if deleted else "") + "Stopped at:\n" + "\n".join(failed)
        left = len(found) - len(deleted) - len(failed)
        if left:
            text += f"\n\n{left} more were not tried."
    return text

@mcp.tool(name="delete_transactions", title="Delete transactions", annotations=WRITE)
async def delete_transactions(transaction_ids: str, ctx: Context = None) -> str:
    """Delete Buxfer transactions by id (comma-separated, up to 50; ids from list_transactions). Buxfer keeps deleted transactions restorable for 45 days. Every transaction is checked first: nothing is deleted if any id is missing, part of a split, or in an account the server's config doesn't allow. Deleting more than one asks the person to confirm in the app's own dialog where the app supports it. Each delete is checked afterwards. Needs the Buxfer website session (sign_in)."""
    logger.info("Deleting transactions")
    try:
        ids = parse_ids(transaction_ids)
        if not ids:
            return "❌ Error: Give at least one transaction id"
        if len(ids) > DELETE_MAX:
            return f"❌ Error: At most {DELETE_MAX} transactions per call"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_delete_transactions(ids, ctx), "website")
    except apix.SessionError as e:
        return f"🔒 {e}"
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error deleting transactions: {e}")
        return f"❌ Error: {str(e)}"

# === BULK EDIT: several transactions at once, on the website ===

BULK_FIELDS = ("description", "amount", "date", "memo", "url", "status", "tagsToAdd", "tagsToRemove",
               "bulkSelectedTids", "actionName", "hasProvidedEditInputs")

async def check_writable(ids):
    """Read every transaction first: (found, problems). Split transactions can't be bulk-edited or deleted."""
    found, problems = [], []
    for n, tid in enumerate(ids):
        if n:
            await asyncio.sleep(apix.PAGE_DELAY)
        try:
            t = await apix.fetch_transaction(tid)
        except apix.SessionError:
            raise
        except ValueError:
            problems.append(f"{tid}: not found (or the top of a split)")
            continue
        if t.get("isSplit") or t.get("canEdit") is False:
            problems.append(f"{tid}: part of a split")
        else:
            found.append(t)
    return found, problems

def tag_set(t):
    return {x.lower() for x in t.get("tagNames") or []}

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
    add = await check_tags(a["tags_to_add"]) if a["tags_to_add"] else ""
    remove = await check_tags(a["tags_to_remove"]) if a["tags_to_remove"] else ""
    add_set = {x.lower() for x in add.split(",") if x}
    remove_set = {x.lower() for x in remove.split(",") if x}
    if add_set & remove_set:
        return "❌ Error: a tag can't be both added and removed"
    if not wanted and not add and not remove:
        return "❌ Error: Provide at least one field to change"

    found, problems = await check_writable(ids)
    if problems:
        return "❌ Nothing was changed:\n" + "\n".join(f"• {p}: this server can't bulk-edit it" for p in problems)
    accounts = set()
    for t in found:
        accounts |= txn_accounts(t)
    await check_policy(accounts)

    lines = [delete_line(t) for t in found]
    note = ""
    if len(found) > 1:
        go, note = await confirm_bulk(ctx, lines, "Change")
        if not go:
            return "🛑 Not confirmed, so nothing was changed."

    token, _, _ = await apix.get_form("/transaction/edit", {"id": ids[0]})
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
    for field in ("description", "amount", "memo", "url"):
        if field in wanted:
            fields[field] = wanted[field]
    if "date" in wanted:
        fields["date"] = web_date(wanted["date"])
    if "status" in wanted:
        fields["status"] = STATUS_CODES[wanted["status"]]
    fields["tagsToAdd"], fields["tagsToRemove"] = add, remove
    await apix.post_form(action, token, fields)

    out, bad = [], 0
    for n, t in enumerate(found):
        await asyncio.sleep(apix.PAGE_DELAY)
        after = await apix.fetch_transaction(str(t.get("id")))
        url = await writes.read_url(after.get("id")) if "url" in wanted else None
        diffs = compare(wanted, readback(after, url))
        tags = tag_set(after)
        diffs += [f"⚠️ tag {x!r} wasn't added" for x in add.split(",") if x and x.lower() not in tags]
        diffs += [f"⚠️ tag {x!r} is still there" for x in remove.split(",") if x and x.lower() in tags]
        if diffs:
            bad += 1
        status = f" | status {t.get('status')} → {after.get('status')}"
        out.append(delete_line(after) + status + "".join(f"\n  {d}" for d in diffs))
    head = f"✅ Changed {len(found)} transaction{'s' if len(found) != 1 else ''}"
    if bad:
        head = f"⚠️ Changed {len(found)} transactions, but {bad} didn't read back as asked"
    return f"{note}{head} (website):\n" + "\n".join(out)

@mcp.tool(name="edit_transactions", title="Edit several transactions", annotations=WRITE)
async def edit_transactions(transaction_ids: str, description: str = "", amount: str = "", date: str = "", status: str = "", memo: str = "", url: str = "", tags_to_add: str = "", tags_to_remove: str = "", ctx: Context = None) -> str:
    """Change several Buxfer transactions at once (comma-separated ids from list_transactions, up to 50). Only the fields you pass change, on every one of them: description, amount (more than 0), date (YYYY-MM-DD), status (cleared, pending or reconciled), memo (up to 1,000 characters), url. tags_to_add and tags_to_remove take comma-separated full names of existing tags and leave the other tags alone. Every transaction is checked first: nothing changes if any id is missing, split, or in an account the server's config doesn't allow. Changing more than one asks the person to confirm in the app's own dialog where the app supports it. Each is read back afterwards. Needs the Buxfer website session (sign_in)."""
    logger.info("Bulk-editing transactions")
    a = dict(description=description, amount=amount, date=date, status=status, memo=memo, url=url,
             tags_to_add=tags_to_add, tags_to_remove=tags_to_remove)
    try:
        ids = parse_ids(transaction_ids)
        if not ids:
            return "❌ Error: Give at least one transaction id"
        if len(ids) > BULK_MAX:
            return f"❌ Error: At most {BULK_MAX} transactions per call"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_bulk_edit(ids, a, ctx), "website")
    except apix.SessionError as e:
        return f"🔒 {e}"
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error bulk-editing transactions: {e}")
        return f"❌ Error: {str(e)}"

# === SPLIT: one transaction into pieces, on the website ===

SPLIT_ROWS = 50   # the split form's rows
SPLIT_TYPES = {"expense": "3:-", "income": "4:+", "refund": "9:+"}
SPLIT_TYPE_NAMES = {"3:-": "expense", "4:+": "income", "9:+": "refund", "6:-": "transfer out", "6:+": "transfer in"}

class SplitPiece(BaseModel):
    amount: str = Field(description="More than 0; the type sets the direction")
    description: str = Field(default="", description="Defaults to the transaction's description")
    tags: str = Field(default="", description="Comma-separated full names of existing tags")
    transaction_type: str = Field(default="", description="expense, income or refund; defaults to the transaction's type")

def signed(type_code, amount):
    return float(amount) * (-1 if type_code.endswith("-") else 1)

def split_rows(fields):
    """The pieces a split form already holds: [(type, amount, description, tags, piece id)].
    Buxfer names each piece's own id parentTid-N."""
    rows = []
    for i in range(SPLIT_ROWS):
        amount = str(fields.get(f"transaction-{i}-amount", "")).strip()
        if amount:
            rows.append((fields.get(f"transaction-{i}-type", ""), amount, fields.get(f"desc-{i}", ""),
                         fields.get(f"tags-{i}", ""), fields.get(f"parentTid-{i}", "")))
    return rows

def split_line(type_code, amount, description, tags, piece_id=""):
    sign = "-" if type_code.endswith("-") else "+"
    head = f"• {piece_id}: " if piece_id else "• "
    return f"{head}{sign}{float(amount):,.2f} {description} | {SPLIT_TYPE_NAMES.get(type_code, type_code)}" + (f" | {tags}" if tags else "")

async def get_split_form(tid):
    """The split form of tid, or of the split that tid is a piece of; fields["tid"] is the split transaction."""
    token, action, fields = await apix.get_form("/transaction/split", {"tid": tid})
    piece_ids = {str(r[4]) for r in split_rows(fields)}
    if action != "/w/transaction/split" or str(tid) not in {str(fields.get("tid"))} | piece_ids:
        raise apix.BuxferError("Buxfer's split form is for a different transaction; nothing was changed")
    for f in ("transaction-type", "transaction-amount", "description", "date-0", "transaction-0-amount",
              "transaction-0-type", "desc-0", "tags-0"):
        if f not in fields:
            raise apix.BuxferError(f"Buxfer's split form is missing {f}; nothing was changed")
    return token, action, fields

async def split_accounts(fields):
    """Accounts of the transaction in a split form. A split transaction can't be read on /apix/transaction,
    but its pieces can, and they share its account."""
    try:
        return txn_accounts(await apix.fetch_transaction(str(fields["tid"])))
    except apix.SessionError:
        raise
    except ValueError:
        ids = set()
        for row in split_rows(fields):
            if row[4]:
                await asyncio.sleep(apix.PAGE_DELAY)
                ids |= txn_accounts(await apix.fetch_transaction(str(row[4])))
        if not ids:
            raise apix.BuxferError("Couldn't tell which account this split transaction is in, so nothing was changed")
        return ids

async def website_set_split(tid, pieces):
    if not 2 <= len(pieces) <= SPLIT_ROWS:
        return f"❌ Error: Give 2 to {SPLIT_ROWS} pieces"
    token, action, fields = await get_split_form(tid)
    top = str(fields["tid"])
    await check_policy(await split_accounts(fields))
    before = split_rows(fields)
    top_type, top_amount = fields["transaction-type"], fields["transaction-amount"]
    if top_type not in SPLIT_TYPE_NAMES or top_type.startswith("6:"):
        return f"❌ Error: this server can only split expenses, income and refunds (this is {SPLIT_TYPE_NAMES.get(top_type, top_type)})"
    rows = []
    for n, p in enumerate(pieces, 1):
        code = SPLIT_TYPES.get(p.transaction_type.lower()) if p.transaction_type else top_type
        if not code:
            return f"❌ Error: piece {n}: transaction_type must be expense, income or refund"
        try:
            amount = check_amount(p.amount)
        except ValueError as e:
            return f"❌ Error: piece {n}: {e}"
        tags = await check_tags(p.tags) if p.tags else ""
        rows.append((code, amount, p.description or fields["description"], tags))
    total = sum(signed(c, a) for c, a, _, _ in rows)
    want = signed(top_type, top_amount)
    if abs(total - want) >= 0.005:
        return (f"❌ Error: the pieces add up to {total:,.2f}, but the transaction is {want:,.2f} "
                "(expenses count as negative). Nothing was changed.")

    note = ""
    if len(rows) < len(before):
        # Buxfer ignores a blank row that holds an existing piece, so it can't drop single pieces:
        # remove the split, then split again
        statuses = {fields.get(f"status-{i}", "0") for i in range(len(before))}
        await remove_split(top)
        await asyncio.sleep(writes.WRITE_DELAY)
        try:
            token, action, fields = await get_split_form(top)
        except apix.BuxferError as e:
            raise apix.BuxferError(f"The old split was removed, so the transaction is whole again, but splitting it again failed: {e}")
        if split_rows(fields):
            raise apix.BuxferError("Buxfer still shows the old pieces after removing the split; nothing more was changed")
        note = ("\n\nℹ️ Buxfer can't drop single pieces, so the old split was removed and made again: "
                "the pieces have new ids" + (", and start as cleared." if statuses - {"0"} else "."))
    # Row N with a parentTid-N changes that existing piece; its status-N is kept
    for i in range(SPLIT_ROWS):
        fields[f"transaction-{i}-amount"] = fields[f"desc-{i}"] = fields[f"tags-{i}"] = ""
        fields[f"transaction-{i}-type"] = top_type
    for i, (code, amount, desc, tags) in enumerate(rows):
        fields[f"transaction-{i}-type"], fields[f"transaction-{i}-amount"] = code, amount
        fields[f"desc-{i}"], fields[f"tags-{i}"] = desc, tags
    await apix.post_form(action, token, fields)

    await asyncio.sleep(writes.WRITE_DELAY)
    _, _, after = await get_split_form(top)
    now = split_rows(after)
    got = [(c, f"{float(a):.2f}", d, ",".join(sorted(x.strip().lower() for x in t.split(",") if x.strip())))
           for c, a, d, t, _ in now]
    asked = [(c, a, d, ",".join(sorted(x.lower() for x in t.split(",") if x))) for c, a, d, t in rows]
    head = "✅ Split changed" if before else "✅ Transaction split"
    text = f"{head} (website): {top} {fields['description']}, {want:,.2f}\n" + "\n".join(split_line(*r) for r in now)
    if before:
        text += "\n\nWas:\n" + "\n".join(split_line(*r) for r in before)
    text += note
    if sorted(got) != sorted(asked):
        text += "\n\n⚠️ Buxfer's split doesn't read back as asked. Asked for:\n" + "\n".join(split_line(*r) for r in rows)
    return text

@mcp.tool(name="split_transaction", title="Split a transaction", annotations=WRITE)
async def split_transaction(transaction_id: str, pieces: list[SplitPiece]) -> str:
    """Split one Buxfer transaction into pieces, or replace its existing pieces (transaction_id may be the split transaction or any of its pieces; existing pieces are changed in place, keeping their status, but giving fewer pieces than before makes the split again, with new piece ids). Each piece has an amount (more than 0) and optionally a description (default: the transaction's), tags (comma-separated full names of existing tags) and transaction_type (expense, income or refund; default: the transaction's). The pieces must add up to the transaction's amount exactly, counting expenses as negative; give 2 to 50. Each piece becomes its own transaction in Buxfer. Expenses, income and refunds only, not transfers. Set the memo and url before splitting: Buxfer can't change them on a split transaction. The answer shows the pieces, with their ids, as Buxfer reads them back. Only works when the server's config allows writes to that account; needs the Buxfer website session (sign_in)."""
    logger.info(f"Splitting transaction {transaction_id}")
    try:
        tid = parse_ids(transaction_id)
        if len(tid) != 1:
            return "❌ Error: Give one transaction id"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_set_split(tid[0], pieces), "website")
    except apix.SessionError as e:
        return f"🔒 {e}"
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error splitting transaction: {e}")
        return f"❌ Error: {str(e)}"

async def remove_split(tid):
    token, action, form = await apix.get_form("/split/remove", {"tid": tid})
    if action != "/w/split/remove" or str(form.get("tid")) != str(tid):
        raise apix.BuxferError("Buxfer's remove-splits form is for a different transaction; nothing was changed")
    await apix.post_form(action, token, form)

async def website_delete_split(tid):
    _, _, fields = await get_split_form(tid)
    tid = str(fields["tid"])
    before = split_rows(fields)
    if not before:
        return "ℹ️ This transaction isn't split, so nothing was changed."
    await check_policy(await split_accounts(fields))
    await remove_split(tid)
    await asyncio.sleep(writes.WRITE_DELAY)
    try:
        after = await apix.fetch_transaction(tid)
    except ValueError:
        return "⚠️ Buxfer accepted the change, but the transaction still reads as split."
    text = (f"✅ Splits removed (website): the transaction is whole again\n\n{format_transaction(web_txn(after), after)}"
            "\n\nRemoved pieces:\n" + "\n".join(split_line(*r) for r in before))
    if after.get("isSplit"):
        text += "\n\n⚠️ Buxfer still marks it as split."
    return text

@mcp.tool(name="unsplit_transaction", title="Remove splits", annotations=WRITE)
async def unsplit_transaction(transaction_id: str) -> str:
    """Remove all the pieces of a split Buxfer transaction (give its id or any piece's id), so it is one transaction again (same id, same amount). Its memo and url can then be changed with save_transaction, and it can be split again with split_transaction. The answer lists the pieces that were removed. Only works when the server's config allows writes to that account; needs the Buxfer website session (sign_in)."""
    logger.info(f"Removing splits of {transaction_id}")
    try:
        tid = parse_ids(transaction_id)
        if len(tid) != 1:
            return "❌ Error: Give one transaction id"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_delete_split(tid[0]), "website")
    except apix.SessionError as e:
        return f"🔒 {e}"
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error removing splits: {e}")
        return f"❌ Error: {str(e)}"


# === UPLOAD: a statement file into one account, on the website ===

UPLOAD_TYPES = ("auto", "ofx", "qfx", "csv", "qif", "iif", "json")
UPLOAD_MAX = 5 * 1024 * 1024
CSV_COLUMNS = {"date": "1", "description": "2", "amount": "3", "tags": "4", "debit": "5", "credit": "6",
               "balance": "7", "type": "8", "memo": "9", "ignore": "-1", "": "-1"}
CSV_NAMES = {v: k for k, v in CSV_COLUMNS.items() if k}

def read_statement(file_path, content, file_name):
    """(name, bytes) of the statement, from a path on this computer or from the text given."""
    if file_path and content:
        raise ValueError("Give file_path or content, not both")
    if file_path:
        path = os.path.expanduser(file_path)
        if not os.path.isfile(path):
            raise ValueError(f"No file at {file_path} on the computer running the Buxfer server")
        if os.path.getsize(path) > UPLOAD_MAX:
            raise ValueError("The file is over 5 MB")
        with open(path, "rb") as fh:
            return os.path.basename(path), fh.read()
    if content:
        data = content.encode("utf-8")
        if len(data) > UPLOAD_MAX:
            raise ValueError("The content is over 5 MB")
        if not file_name:
            raise ValueError("Give file_name (e.g. statement.ofx) with content, so Buxfer knows the format")
        return os.path.basename(file_name), data
    raise ValueError("Give file_path (a file on the computer running the Buxfer server) or content")

def date_format_hint(html):
    """Buxfer's date-format control when it isn't a plain select: the HTML around it, for diagnosis."""
    html = html or ""
    i = html.find("dateFormat")
    if i < 0:
        return " (no date-format control found)"
    snippet = re.sub(r"\s+", " ", html[max(0, i - 300): i + 900])
    return f" (date-format control, raw: {apix._redact(snippet, 1200)!r})"


def csv_map_lines(fields):
    cols = sorted((int(k[6:]), v) for k, v in fields.items() if k.startswith("field-") and k[6:].isdigit())
    return [f"column {n + 1}: {CSV_NAMES.get(str(v), v) or '(not set)'}" for n, v in cols]

async def website_upload(account_id, account_name, upload_type, file_path, content, file_name, csv_columns, date_format):
    if account_name:
        if account_id:
            raise ValueError("Give account_id or account_name, not both")
        account_id = str(find_by_name(await apix.fetch_items("accounts"), account_name, "account"))
    if not account_id:
        raise ValueError("Give account_id or account_name: the account the statement belongs to")
    kind = (upload_type or "auto").lower()
    if kind not in UPLOAD_TYPES:
        raise ValueError(f"upload_type must be one of {', '.join(UPLOAD_TYPES)}")
    if kind == "qfx":
        kind = "ofx"
    name, data = read_statement(file_path, content, file_name)
    is_csv = kind == "csv" or (kind == "auto" and name.lower().endswith(".csv"))
    columns = [c.strip().lower() for c in csv_columns.split(",")] if csv_columns else []
    bad = [c for c in columns if c not in CSV_COLUMNS]
    if bad:
        raise ValueError(f"csv_columns: unknown {', '.join(repr(b) for b in bad)}; use {', '.join(k for k in CSV_COLUMNS if k)}")
    if columns and not is_csv:
        raise ValueError("csv_columns only applies to CSV files")
    await check_policy({account_id})

    before = await apix.fetch_total({"accountId": account_id})
    upload_id = await apix.upload_file(name, data)
    await asyncio.sleep(writes.WRITE_DELAY)
    token, action, fields = await apix.get_form("/upload", {"accountId": account_id})
    if action != "/w/upload" or "uploadId" in fields and fields["uploadId"]:
        raise apix.BuxferError("Buxfer's upload dialog wasn't as expected; nothing was imported")
    if str(fields.get("accountId")) != str(account_id):
        raise apix.BuxferError("Buxfer's upload dialog is for another account; nothing was imported")
    fields = {k: v for k, v in fields.items() if k}
    fields.pop("shouldCreateReminder", None)  # never make repeating transactions from a statement
    if is_csv:
        # A saved map makes Buxfer skip the column map and can import nothing; always see it
        fields.pop("shouldUsePreviousFieldMap", None)
    fields.update({"accountId": str(account_id), "uploadType": kind, "uploadId": upload_id})
    try:
        body = await apix.post_form_body(action, token, fields)
    except apix.BuxferError as e:
        raise apix.BuxferError(f"the file was staged, but Buxfer refused the Upload dialog: {e}") from None
    map_action, mapping = apix.parse_form(body.get("html"))
    if is_csv and not any(k.startswith("field-") for k in mapping):
        # Buxfer didn't ask for a column map; say what it answered so the flow can be fixed
        script = apix._redact(str(body.get("script") or ""))[:300]
        logger.info("CSV upload: no column map in Buxfer's reply")
        form_path = (map_action or "none").split("?")[0]  # the query holds an auth token: never show it
        csv_note = (f"\nℹ️ Buxfer didn't ask for a CSV column map. Its reply: form {form_path} "
                    f"with fields {', '.join(sorted(k for k in mapping if k and k != '__authToken')) or 'none'}"
                    + (f"; script {script!r}" if script else "") + ".")
    else:
        csv_note = ""
    if any(k.startswith("field-") for k in mapping):
        # CSV: Buxfer asks how to read the columns
        formats = apix.parse_form_options(body.get("html")).get("dateFormat", [])
        labels = {v: (l or v) for v, l in formats}
        if not columns:
            return ("ℹ️ Nothing was imported yet: Buxfer needs to know what each CSV column holds. It suggests:\n"
                    + "\n".join(f"• {line}" for line in csv_map_lines(mapping))
                    + f"\n• date format: {labels.get(mapping.get('dateFormat')) or ('(not set)' if labels else mapping.get('dateFormat') or '?')}"
                    + (f" (choices: {', '.join(labels.values())})" if labels else date_format_hint(body.get("html"))) + "\n\n"
                    "Call again with csv_columns (in column order, e.g. 'date,description,amount,ignore') "
                    "and date_format (one of the choices) if it's wrong.")
        n_cols = len([k for k in mapping if k.startswith("field-")])
        if len(columns) != n_cols:
            raise ValueError(f"csv_columns names {len(columns)} columns, but the file has {n_cols}; nothing was imported")
        for n, c in enumerate(columns):
            mapping[f"field-{n}"] = CSV_COLUMNS[c]
        if not date_format and formats and mapping.get("dateFormat") not in labels:
            raise ValueError(f"Buxfer can't tell the dates' format: give date_format, one of {', '.join(labels.values())}; nothing was imported")
        if date_format:
            match = [v for v, l in formats if date_format.strip().lower() in (v.lower(), (l or "").lower())]
            if formats and not match:
                raise ValueError(f"date_format {date_format!r} isn't one of Buxfer's: {', '.join(labels.values())}; nothing was imported")
            mapping["dateFormat"] = match[0] if match else date_format
        mapping = {k: v for k, v in mapping.items() if k}
        mapping.pop("shouldCreateReminder", None)
        mapping.update({"accountId": str(account_id), "uploadId": upload_id})
        await asyncio.sleep(writes.WRITE_DELAY)
        body = await apix.post_form_body(action, body.get("authToken") or token, mapping)
    await asyncio.sleep(writes.WRITE_DELAY)
    after = await apix.fetch_total({"accountId": account_id})
    added = after - before
    msg = str(body.get("mesg") or "").strip()
    text = f"✅ Uploaded {name} to account {account_id} (website): {added} new transaction{'s' if added != 1 else ''} in the account ({before:,} → {after:,})."
    if msg:
        text += f"\nBuxfer says: {msg}"
    text += csv_note
    text += "\nRows already in the account are matched, not added again. Buxfer's rules may have tagged the new ones; review them with list_transactions."
    return text

@mcp.tool(name="upload_statement", title="Upload a statement", annotations=WRITE)
async def upload_statement(account_id: str = "", account_name: str = "", file_path: str = "", content: str = "", file_name: str = "", upload_type: str = "auto", csv_columns: str = "", date_format: str = "") -> str:
    """Upload a bank statement (OFX/QFX, CSV, QIF, IIF or JSON) into one Buxfer account, like Buxfer's Upload button. Give the account (account_id or account_name) and the file: file_path is a file on the computer running this server; or pass the file's text as content with a file_name such as 'statement.ofx'. upload_type is auto (default, from the file) or the format. Rows already in the account are matched, not duplicated. A CSV needs a column map: the first call returns Buxfer's suggestion and imports nothing; call again with csv_columns, the role of each column in order (date, description, amount, debit, credit, tags, memo, type, balance or ignore), and date_format if needed (e.g. 'MM/DD/YYYY'). Never creates repeating transactions. The answer gives how many transactions were added. Only works when the server's config allows writes to that account; needs the Buxfer website session (sign_in)."""
    logger.info("Uploading a statement")
    try:
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_upload(account_id, account_name, upload_type, file_path, content,
                                                file_name, csv_columns, date_format), "website")
    except apix.SessionError as e:
        return f"🔒 {e}"
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error uploading a statement: {e}")
        return f"❌ Error: {str(e)}"

# === WEBSITE SESSION (website API) ===

def format_rule(rule):
    """Format one rule from /apix/rules: its filters (all must match) and actions."""
    data = rule.get("data", {}) or {}
    filters = []
    for f in data.get("filters", []) or []:
        value = f.get("valueForDisplay", f.get("value", ""))
        filters.append(f"{f.get('filter', '?')} {f.get('matchType', '?')} \"{value}\"")
    actions = []
    for a in data.get("actions", []) or []:
        value = a.get("valueForDisplay")
        if value is None:
            raw = a.get("value")
            if isinstance(raw, list):
                value = ", ".join(str(v.get("name", v)) if isinstance(v, dict) else str(v) for v in raw)
            elif isinstance(raw, dict):
                value = raw.get("name", raw.get("id", ""))
            else:
                value = raw
        actions.append(f"{a.get('action', '?')} \"{value}\"")
    text = f"• Rule {rule.get('id', 'N/A')}\n"
    text += f"  If: {' AND '.join(filters) if filters else '(no filters)'}\n"
    text += f"  Then: {'; '.join(actions) if actions else '(no actions)'}"
    return text

@mcp.tool(name="list_rules", title="List rules", annotations=READ_ONLY)
async def list_rules(search: str = "") -> str:
    """Get Buxfer's auto-categorisation rules: each rule's filters (description, account, amount, type, date; all must match) and actions (add tags, set description, type or status). search keeps rules whose filters or actions contain the text, case-insensitive (e.g. a supplier name or a tag). Read-only; needs a Buxfer website session from sign_in."""
    logger.info("Fetching rules")
    try:
        rules = await apix.fetch_rules()
    except apix.SessionError as e:
        return f"🔒 {e}"
    except Exception as e:
        logger.error(f"Error listing rules: {e}")
        return f"❌ Error: {str(e)}"

    total = len(rules)
    if search:
        needle = search.lower()
        rules = [r for r in rules if needle in json.dumps(r.get("data", {}), ensure_ascii=False).lower()]
    if not rules:
        return f"ℹ️ No rules found{' matching ' + repr(search) if search else ''} ({total} rules in total)"

    heading = f"⚙️ **Buxfer Rules** ({len(rules)} of {total}" + (f" matching '{search}'" if search else "") + ")\n\n"
    return heading + "\n\n".join(format_rule(r) for r in rules)

# === RULES: create, replace, delete (website) ===

RULE_ROWS = 5
RULE_FILTERS = {"description": None, "amount": "amount", "date": "amount", "account": "account", "transaction_type": "account"}
RULE_ACTIONS = ("tag_add", "description_edit", "description_remove", "type_edit", "status_edit",
                "transfer_set_source", "transfer_set_destination")
EQUALITY = {"=": "equal", "equal": "equal", "is": "equal", "!=": "not_equal", "not_equal": "not_equal", "is not": "not_equal"}

class RuleFilter(BaseModel):
    field: str = Field(description="description, amount, date, account or transaction_type")
    match: str = Field(default="", description="description: any, phrase, exact, starts_with or wildcard; amount/date: =, >, >=, < or <=; account/transaction_type: = or !=")
    value: str = Field(description="The text, amount, date (YYYY-MM-DD), account name or id, or type")

class RuleAction(BaseModel):
    action: str = Field(description="tag_add, description_edit, description_remove, type_edit, status_edit, transfer_set_source or transfer_set_destination")
    value: str = Field(default="", description="Full tag names (comma-separated) for tag_add; the new text, type, status or account for the others")

def match_choice(options, field, value):
    """A dropdown's value for what the caller gave (a value or a label); unchanged when the form has no choices."""
    # the form may list a dropdown's choices on its first row only
    choices = options.get(field) or options.get(re.sub(r"-\d+$", "-0", field)) or []
    if not choices:
        return value
    low = str(value).strip().lower()
    for v, label in choices:
        if low in (str(v).lower(), str(label).strip().lower()):
            return v
    raise ValueError(f"{value!r} isn't one of Buxfer's choices for {field}: {', '.join(l or v for v, l in choices)}")

async def rule_fields(filters, actions, options, accounts):
    """The rule form's filter-N/action-N fields, checked."""
    if not filters or not actions:
        raise ValueError("A rule needs at least one filter and one action")
    if len(filters) > RULE_ROWS or len(actions) > RULE_ROWS:
        raise ValueError(f"A rule has at most {RULE_ROWS} filters and {RULE_ROWS} actions")
    out, account_ids, tag_names = {}, set(), []
    for n, f in enumerate(filters):
        kind = f.field.strip().lower()
        if kind not in RULE_FILTERS:
            raise ValueError(f"Filter field must be one of {', '.join(RULE_FILTERS)}")
        style = RULE_FILTERS[kind]
        if style is None:
            match = MATCH_TYPES.get((f.match or "any").strip().lower())
        elif style == "amount":
            match = AMOUNT_MATCHES.get((f.match or "=").strip().lower())
        else:
            match = EQUALITY.get((f.match or "=").strip().lower())
        if not match:
            raise ValueError(f"Filter {n + 1}: {f.match!r} isn't a match type for {kind}")
        value = f.value.strip()
        if kind == "account":
            value = str(value if value.isdigit() else find_by_name(accounts, value, "account"))
            account_ids.add((value, match))
        elif kind == "date":
            value = web_date(value)
        elif kind == "amount":
            value = check_amount(value)
        out[f"filter-{n}"] = kind
        out[f"matchType-{kind}-filter-{n}"] = match_choice(options, f"matchType-{kind}-filter-{n}", match)
        out[f"value-{kind}-filter-{n}"] = match_choice(options, f"value-{kind}-filter-{n}", value) if kind != "account" else value
    for n, a in enumerate(actions):
        kind = a.action.strip().lower()
        if kind not in RULE_ACTIONS:
            raise ValueError(f"Action must be one of {', '.join(RULE_ACTIONS)}")
        value = a.value.strip()
        if kind == "tag_add":
            value = await check_tags(value)
            if not value:
                raise ValueError("tag_add needs at least one tag")
            tag_names += value.split(",")
        elif kind in ("transfer_set_source", "transfer_set_destination"):
            value = str(value if value.isdigit() else find_by_name(accounts, value, "account"))
            account_ids.add((value, "equal"))
        elif kind != "description_remove" and not value:
            raise ValueError(f"Action {kind} needs a value")
        out[f"action-{n}"] = kind
        if kind != "description_remove":
            out[f"value-{kind}-action-{n}"] = match_choice(options, f"value-{kind}-action-{n}", value) if kind in ("type_edit", "status_edit") else value
    return out, account_ids, tag_names

def rule_scope(rule):
    """(account ids a rule is limited to, tag names it adds) from /apix/rules data."""
    data = rule.get("data") or {}
    accounts = {(str(f.get("value")), f.get("matchType")) for f in data.get("filters") or [] if f.get("filter") == "account"}
    tags = []
    for a in data.get("actions") or []:
        if a.get("action") == "tag_add":
            raw = a.get("value")
            items = raw if isinstance(raw, list) else [raw]
            tags += [str(v.get("name") if isinstance(v, dict) else v) for v in items if v]
    return accounts, tags

async def check_rule_policy(account_ids, tag_names):
    """A rule changes transactions in every account it reaches, so with a restricted
    BUXFER_WRITE_ACCOUNTS it must be limited to allowed accounts by an `account = <id>` filter."""
    write_policy.check_on("rules")
    limited = {i for i, m in account_ids if m == "equal"}
    if not write_policy.all_accounts_allowed() and not limited:
        raise write_policy.PolicyError("With BUXFER_WRITE_ACCOUNTS set, a rule must have an 'account = ...' filter "
                                       f"for an allowed account ({write_policy.HOW_TO}).")
    await check_policy({i for i, _ in account_ids} or set(), kind="rules")
    if tag_names:
        write_policy.check_tags(tag_names, kind="rules")

async def website_save_rule(rule_id, filters, actions, apply_to_past):
    accounts = await apix.fetch_items("accounts")
    before = await apix.fetch_rules()
    old = None
    if rule_id:
        old = next((r for r in before if str(r.get("id")) == str(rule_id)), None)
        if not old:
            raise ValueError(f"No rule with id {rule_id} (see list_rules)")
        await check_rule_policy(*rule_scope(old))
        token, action, fields, html = await apix.get_form_page("/rule/edit", {"id": rule_id})
        if str(fields.get("id")) != str(rule_id):
            raise apix.BuxferError("Buxfer's edit form is for a different rule; nothing was changed")
    else:
        token, action, fields, html = await apix.get_form_page("/rule/add")
    options = apix.parse_form_options(html)
    new, account_ids, tag_names = await rule_fields(filters, actions, options, accounts)
    await check_rule_policy(account_ids, tag_names)
    # start from the form, without its filter and action rows
    fields = {k: v for k, v in fields.items()
              if k and not re.match(r"(filter|action|matchType|value)-", k) and k != "applyRule"}
    fields.update(new)
    if apply_to_past:
        fields["applyRule"] = "on"
    await apix.post_form(action, token, fields)
    await asyncio.sleep(writes.WRITE_DELAY)
    after = await apix.fetch_rules()
    if rule_id:
        got = next((r for r in after if str(r.get("id")) == str(rule_id)), None)
    else:
        known = {str(r.get("id")) for r in before}
        fresh = [r for r in after if str(r.get("id")) not in known]
        got = fresh[0] if len(fresh) == 1 else None
    if not got:
        raise apix.BuxferError("Buxfer accepted the rule, but it doesn't read back as expected; check list_rules")
    data = got.get("data") or {}
    if len(data.get("filters") or []) != len(filters) or len(data.get("actions") or []) != len(actions):
        return "⚠️ Saved, but the rule reads back differently:\n" + format_rule(got)
    verb = "Replaced" if rule_id else "Created"
    past = " It was also applied to past transactions." if apply_to_past else ""
    return f"✅ {verb} rule {got.get('id')}.{past}\n" + format_rule(got)

@mcp.tool(name="save_rule", title="Add or replace a rule", annotations=WRITE)
async def save_rule(filters: list[RuleFilter], actions: list[RuleAction], rule_id: str = "", apply_to_past: bool = False) -> str:
    """Create a Buxfer rule, or replace one as a whole (give rule_id from list_rules). filters (all must match, up to 5): field description, amount, date, account or transaction_type, with match and value. actions (up to 5): tag_add (full tag names, comma-separated; tags must exist), description_edit, description_remove, type_edit, status_edit, transfer_set_source or transfer_set_destination. apply_to_past=true also runs it on existing transactions. When the server's config limits accounts (BUXFER_WRITE_ACCOUNTS), the rule needs an 'account =' filter for an allowed account, and replacing a rule needs the same of the old one; tags it adds must be allowed by BUXFER_WRITE_TAGS. Needs the Buxfer website session (sign_in)."""
    logger.info("Saving a rule")
    try:
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        if rule_id and not str(rule_id).strip().isdigit():
            return "❌ Error: rule_id is a number from list_rules"
        return with_source(await website_save_rule(str(rule_id).strip(), filters, actions, apply_to_past), "website")
    except (apix.SessionError, write_policy.PolicyError) as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error saving a rule: {e}")
        return f"❌ Error: {str(e)}"

async def website_delete_rules(ids, ctx):
    rules = {str(r.get("id")): r for r in await apix.fetch_rules()}
    missing = [i for i in ids if i not in rules]
    if missing:
        raise ValueError(f"No rule with id {', '.join(missing)} (see list_rules); nothing was deleted")
    for i in ids:
        await check_rule_policy(*rule_scope(rules[i]))
    lines = [format_rule(rules[i]) for i in ids]
    note = ""
    if len(ids) > 1:
        go, note = await confirm_items(ctx, f"Delete these {len(ids)} Buxfer rules? This can't be undone.", lines)
        if not go:
            return "🛑 Not confirmed, so nothing was deleted."
    for n, i in enumerate(ids):
        if n:
            await asyncio.sleep(writes.WRITE_DELAY)
        token, action, fields = await apix.get_form("/rule/delete", {"id": i})
        if str(fields.get("id")) != i or "all" in str(action).lower():
            raise apix.BuxferError(f"Buxfer's delete form isn't for rule {i}; stopped")
        await apix.post_form(action, token, fields)
    await asyncio.sleep(writes.WRITE_DELAY)
    left = [r for r in await apix.fetch_rules() if str(r.get("id")) in ids]
    if left:
        raise apix.BuxferError(f"Buxfer still shows rule {', '.join(str(r.get('id')) for r in left)} after the delete")
    return (note + f"🗑️ Deleted {len(ids)} rule{'s' if len(ids) != 1 else ''} (this can't be undone; "
            "tags they already added stay):\n" + "\n".join(lines))

@mcp.tool(name="delete_rules", title="Delete rules", annotations=WRITE)
async def delete_rules(rule_ids: str, ctx: Context = None) -> str:
    """Delete Buxfer rules by id (comma-separated, up to 50; ids from list_rules). Can't be undone; tags they already added stay. Every rule is checked first, and nothing is deleted if any id is missing or outside what the server's config allows (with BUXFER_WRITE_ACCOUNTS set, each rule must have an 'account =' filter for an allowed account). Deleting more than one asks the person to confirm in the app's own dialog where the app supports it. Needs the Buxfer website session (sign_in)."""
    logger.info("Deleting rules")
    try:
        ids = split_refs(rule_ids)
        bad = [i for i in ids if not i.isdigit()]
        if bad or not ids:
            return f"❌ Error: Give rule ids (numbers from list_rules){': ' + repr(bad[0]) if bad else ''}"
        if len(ids) > DELETE_MAX:
            return f"❌ Error: At most {DELETE_MAX} rules per call"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_delete_rules(ids, ctx), "website")
    except (apix.SessionError, write_policy.PolicyError) as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error deleting rules: {e}")
        return f"❌ Error: {str(e)}"

async def run_login_script():
    """Run login.py in its own process; returns (ok, message)."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, LOGIN_SCRIPT,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=LOGIN_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        return False, "The sign-in window didn't finish in time."
    lines = [l for l in out.decode(errors="replace").splitlines() if l.strip()]
    try:
        status = json.loads(lines[-1])
        return bool(status.get("ok")), str(status.get("message", ""))
    except (IndexError, ValueError):
        return False, f"The sign-in helper stopped unexpectedly (exit code {proc.returncode})."

@mcp.tool(name="sign_in", title="Sign in to Buxfer", annotations=SIGN_IN)
async def sign_in(clear: bool = False) -> str:
    """Sign in to Buxfer's website so the rules and transaction-detail tools work. Opens a browser window on the person's computer at Buxfer's login page; the person signs in there themselves (Claude never sees the password), and the session is saved in the OS keyring. Takes up to 5 minutes while waiting for the person. With clear=true, removes the saved session instead. Also checks the API token used by the other tools and reports whether it works."""
    if clear:
        credentials.clear_session()
        return "✅ Buxfer website session removed from the keyring."

    session_text = None
    if credentials.get_session():
        try:
            await apix.session_user()
            session_text = "✅ Already signed in to Buxfer's website."
        except apix.SessionError:
            pass  # expired: sign in again
        except Exception as e:
            logger.warning(f"Session check failed: {e}")

    if session_text is None:
        logger.info("Opening Buxfer sign-in window")
        ok, message = await run_login_script()
        session_text = ("✅ " if ok else "❌ ") + message

    return session_text + "\n" + await token_status()

TOKEN_HELP = "see the README, 'Save your API token'"

async def token_status():
    """One line on the API token (the public-API fallback): present, where from, and valid."""
    source = credentials.token_source()
    if not source:
        return ("ℹ️ No Buxfer API token. That's fine while you're signed in: every tool uses the website session. "
                f"The token is only a fallback for when the session has expired ({TOKEN_HELP}).")
    try:
        await public_api.make_buxfer_request("GET", "tags")
    except Exception:
        return f"⚠️ The Buxfer API token was refused or couldn't be checked ({TOKEN_HELP})."
    if source == "keyring":
        return "✅ API token OK (from the OS keyring)."
    return f"✅ API token OK, but it's in the Claude config as plain text ({TOKEN_HELP})."

# === SERVER STARTUP ===
def main():
    """Run the server on stdio (Claude Desktop starts it this way)."""
    logger.info(f"Starting Buxfer MCP server {__version__}...")
    
    credentials.migrate_token_from_env()
    if not credentials.get_token():
        logger.info("No Buxfer API token - tools need the website session (no public-API fallback)")
    if not credentials.get_session():
        logger.info("No Buxfer website session - reads fall back to the public API; writes need sign_in")
    
    try:
        mcp.run(transport='stdio')
    except Exception as e:
        logger.error(f"Server error: {e}", exc_info=True)
        sys.exit(1)

if __name__ == "__main__":
    main()
