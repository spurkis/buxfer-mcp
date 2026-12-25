"""Splits: split_transaction and unsplit_transaction."""
from pydantic import BaseModel, Field

from .. import apix, audit, credentials, write_policy, writes
from ..app import WRITE, logger, tool
from ..formatting import answer, explain, failure, fmt_amount, ident, name_of, quote
from ..public_api import format_transaction
from ..website import web_txn, with_source
from ..writes import check_amount, check_policy, check_tags, parse_ids, txn_accounts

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

def piece_tags(rows):
    """Every tag on the pieces, whichever piece it's on."""
    return [t.strip() for r in rows for t in r[3].split(",") if t.strip()]

def type_name(type_code):
    return SPLIT_TYPE_NAMES.get(type_code) or quote(type_code)

def split_line(type_code, amount, description, tags, piece_id=""):
    sign = "-" if type_code.endswith("-") else "+"
    head = f"• {ident(piece_id)}: " if piece_id else "• "
    return (f"{head}{sign}{fmt_amount(amount)} {quote(description)} | {type_name(type_code)}"
            + (f" | {quote(tags)}" if tags else ""))

async def get_split_form(tid):
    """The split form of tid, or of the split that tid is a piece of; fields["tid"] is the split transaction."""
    token, action, fields = await apix.get_form("/transaction/split", {"tid": tid})
    piece_ids = {str(r[4]) for r in split_rows(fields)}
    if action != "/w/transaction/split" or str(tid) not in {str(fields.get("tid"))} | piece_ids:
        raise apix.BuxferError("Buxfer's split form is for a different transaction; nothing was changed")
    for f in ("transaction-type", "transaction-amount", "description", "tags", "date-0", "transaction-0-amount",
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
                ids |= txn_accounts(await apix.fetch_transaction(str(row[4])))
        if not ids:
            raise apix.BuxferError("Couldn't tell which account this split transaction is in, so nothing was changed")
        return ids

def labelled(label, rows):
    """A label and a line per piece for the block; nothing without pieces."""
    return [label, *(split_line(*r) for r in rows)] if rows else []

def split_lost(error, was):
    """The old split is gone and the new one failed: say so, and what the old pieces were."""
    now = ("the transaction may be whole or split" if isinstance(error, apix.UnsureError)
           else "the transaction is whole again")
    text, rows = explain(error)
    return apix.BuxferError(f"The old split was removed, but splitting it again failed, so {now}: {text}", [*rows, *was])

async def website_set_split(tid, pieces):
    if not 2 <= len(pieces) <= SPLIT_ROWS:
        return f"❌ Error: Give 2 to {SPLIT_ROWS} pieces"
    token, action, fields = await get_split_form(tid)
    top = str(fields["tid"])
    await check_policy(await split_accounts(fields))
    before = split_rows(fields)
    if len(pieces) < len(before):  # the pieces left out would be deleted
        write_policy.check_delete()
    top_type, top_amount = fields["transaction-type"], fields["transaction-amount"]
    if top_type not in SPLIT_TYPE_NAMES or top_type.startswith("6:"):
        return answer("❌ Error: this server can only split expenses, income and refunds", [f"Type: {type_name(top_type)}"])
    rows = []
    for n, p in enumerate(pieces, 1):
        code = SPLIT_TYPES.get(p.transaction_type.lower()) if p.transaction_type else top_type
        if not code:
            return f"❌ Error: piece {n}: transaction_type must be expense, income or refund"
        try:
            amount = check_amount(p.amount)
        except ValueError as e:
            return failure(e, f"❌ Error: piece {n}:")
        tags = await check_tags(p.tags) if p.tags else ""
        rows.append((code, amount, p.description or fields["description"], tags))
    total = sum(signed(c, a) for c, a, _, _ in rows)
    want = signed(top_type, top_amount)
    if abs(total - want) >= 0.005:
        return (f"❌ Error: the pieces add up to {total:,.2f}, but the transaction is {want:,.2f} "
                "(expenses count as negative). Nothing was changed.")
    # The pieces stand in for the transaction, so a tag outside the limit may be on any of them, but not on none
    write_policy.check_transaction_tags([(piece_tags(before) if before else fields["tags"].split(","), piece_tags(rows))])

    audit.write([top], ["pieces"], before={top: before})
    was = labelled("Was:", before)
    note = ""
    if len(rows) < len(before):
        # Buxfer ignores a blank row that holds an existing piece, so it can't drop single pieces:
        # remove the split, then split again
        statuses = {fields.get(f"status-{i}", "0") for i in range(len(before))}
        try:
            await remove_split(top)
        except apix.UnsureError as e:
            raise apix.BuxferError(str(e), [*e.rows, *was]) from None
        try:
            token, action, fields = await get_split_form(top)
        except Exception as e:
            raise split_lost(e, was) from None
        if split_rows(fields):
            raise apix.BuxferError("Buxfer still shows the old pieces after removing the split; nothing more was changed")
        note = ("ℹ️ Buxfer can't drop single pieces, so the old split was removed and made again: "
                "the pieces have new ids" + (", and start as cleared." if statuses - {"0"} else "."))
    # Row N with a parentTid-N changes that existing piece; its status-N is kept
    for i in range(SPLIT_ROWS):
        fields[f"transaction-{i}-amount"] = fields[f"desc-{i}"] = fields[f"tags-{i}"] = ""
        fields[f"transaction-{i}-type"] = top_type
    for i, (code, amount, desc, tags) in enumerate(rows):
        fields[f"transaction-{i}-type"], fields[f"transaction-{i}-amount"] = code, amount
        fields[f"desc-{i}"], fields[f"tags-{i}"] = desc, tags
    try:
        await apix.post_form(action, token, fields)
    except Exception as e:
        if note:
            raise split_lost(e, was) from None
        raise

    try:
        _, _, after = await get_split_form(top)
    except Exception as e:
        return writes.unchecked(e, f"Look at transaction {top} in Buxfer first.", was, note)
    now = split_rows(after)
    got = [(c, f"{float(a):.2f}", d, ",".join(sorted(x.strip().lower() for x in t.split(",") if x.strip())))
           for c, a, d, t, _ in now]
    asked = [(c, a, d, ",".join(sorted(x.lower() for x in t.split(",") if x))) for c, a, d, t in rows]
    head = "✅ Split changed" if before else "✅ Transaction split"
    lines = [f"Transaction {ident(top)}: {name_of(fields, 'description')}, {want:,.2f}", *labelled("Pieces:", now), *was]
    matches = sorted(got) == sorted(asked)
    audit.done(after={top: now}, matches=matches)
    warning = ""
    if not matches:
        lines += labelled("Asked for:", rows)
        warning = "⚠️ Buxfer's split doesn't read back as asked. The data above has both."
        if sorted(split_line(*r[:4]) for r in now) == sorted(split_line(*r) for r in rows):
            warning += f" As shown, {writes.HIDDEN_DIFFERENCE}."
    return answer(f"{head} (website)", lines, note, warning)

@tool(name="split_transaction", title="Split a transaction", annotations=WRITE)
async def split_transaction(transaction_id: str, pieces: list[SplitPiece]) -> str:
    """Split one Buxfer transaction into pieces, or replace its existing pieces (transaction_id may be the split transaction or any of its pieces; existing pieces are changed in place, keeping their status, but giving fewer pieces than before makes the split again, with new piece ids). Each piece has an amount (more than 0) and optionally a description (default: the transaction's), tags (comma-separated full names of existing tags) and transaction_type (expense, income or refund; default: the transaction's). The pieces must add up to the transaction's amount exactly, counting expenses as negative; give 2 to 50. Each piece becomes its own transaction in Buxfer. Expenses, income and refunds only, not transfers. Set the memo and url before splitting: Buxfer can't change them on a split transaction. The answer shows the pieces, with their ids, as Buxfer reads them back. Only works when the server's config allows writes to that account, and any tags added or removed; needs the Buxfer website session (sign_in)."""
    logger.info(f"Splitting transaction {transaction_id}")
    try:
        tid = parse_ids(transaction_id)
        if len(tid) != 1:
            return "❌ Error: Give one transaction id"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_set_split(tid[0], pieces), "website")
    except apix.SessionError as e:
        return failure(e, "🔒")
    except write_policy.PolicyError as e:
        return failure(e, "🔒")
    except (ValueError, apix.BuxferError) as e:
        return failure(e)
    except Exception as e:
        logger.error(f"Error splitting transaction: {e}")
        return failure(e)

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
    write_policy.check_delete()  # the pieces are transactions of their own
    await check_policy(await split_accounts(fields))
    # The transaction comes back with its own tags; what's only on the pieces is lost
    own = {t.strip().lower() for t in fields["tags"].split(",")}
    old_tags = piece_tags(before)
    write_policy.check_transaction_tags([(old_tags, [t for t in old_tags if t.lower() in own])])
    audit.write([tid], ["pieces"], before={tid: before})
    pieces = labelled("Pieces before:", before)
    try:
        await remove_split(tid)
    except apix.UnsureError as e:
        raise apix.BuxferError(str(e), [*e.rows, *pieces]) from None
    try:
        after = await apix.fetch_transaction(tid)
    except Exception as e:  # a transaction that is still split can't be read either
        return writes.unchecked(e, f"It may still be split: look at transaction {tid} in Buxfer first.", pieces)
    audit.done(after={tid: []}, matches=not after.get("isSplit"))
    return answer("✅ Splits removed (website): the transaction is whole again",
                  [format_transaction(web_txn(after), after), *labelled("Removed pieces:", before)],
                  "⚠️ Buxfer still marks it as split." if after.get("isSplit") else "")

@tool(name="unsplit_transaction", title="Remove splits", annotations=WRITE)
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
        return failure(e, "🔒")
    except write_policy.PolicyError as e:
        return failure(e, "🔒")
    except (ValueError, apix.BuxferError) as e:
        return failure(e)
    except Exception as e:
        logger.error(f"Error removing splits: {e}")
        return failure(e)
