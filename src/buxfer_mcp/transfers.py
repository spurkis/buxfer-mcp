"""Finding a copy of a transfer before saving another. Buxfer doesn't join the two sides of a transfer into one: when
one account has a one-sided transfer and the other its own copy, a transfer between both counts twice."""
import datetime
import re

from . import apix
from .formatting import answer, ident, quote, transaction_row
from .website import web_txn

NEAR = 5  # days apart: transit over a long weekend, but less than a weekly transfer
CODE = re.compile(r"[a-z0-9]{5,}")

UNCHECKED = ("\n\n⚠️ Not checked for duplicates: Buxfer doesn't join the two sides of a transfer into one, and looking for a copy "
             "in the other account needs Buxfer's website (sign_in). Look for one with list_transactions, and "
             "check that both accounts were saved: Buxfer can leave one out without an error.")

LEFT_OUT = ("Buxfer answered OK but didn't save these accounts as they should be. It has been seen to do that when a transfer is changed "
            "and the other account has a transaction of the same amount a few days apart, which may be a copy of it. Don't send "
            "this again: look for one there with list_transactions first, and tell the person.")

NO_SEARCH = ("\n\n⚠️ Buxfer couldn't search for this description, so a copy with a future date in the other account may have been "
             "missed. Look for one with list_transactions, by other keywords.")

def codes(text):
    """The words of a description that look like a reference: 5 or more letters and digits, with a digit."""
    return {w for w in CODE.findall(str(text or "").lower()) if re.search(r"\d", w)}

def side_id(t, key):
    """The id of the account a transaction has under key; "" when that side is empty."""
    account = t.get(key)
    found = account.get("id") if isinstance(account, dict) else None
    return "" if found in (None, "", 0, "0") else str(found)

def is_copy(t, side, account_id, other_id, amount):
    """Whether t could be this account's own copy of a transfer that comes in (side "to") or goes out ("from")."""
    try:
        if abs(abs(float(t.get("totalAmount", t.get("amount")))) - amount) >= 0.005:
            return False
    except (TypeError, ValueError):
        return False
    if t.get("isForecastTransaction"):
        return False
    kind = t.get("transactionType")
    if kind == "transfer":
        this, that = ("toAccount", "fromAccount") if side == "to" else ("fromAccount", "toAccount")
        return side_id(t, this) == account_id and side_id(t, that) in ("", other_id)
    # A bank import often has one side of a transfer as plain money in or out
    return kind in (("income", "refund") if side == "to" else ("expense",))

async def find_copies(tid, sides, old_sides, amount, date, description):
    """([(transaction, codes it shares)], note): the likely copies on the sides whose account is new, best first, and
    what to add to the answer if some couldn't be looked for. sides: the (from, to) account ids."""
    day = datetime.date.fromisoformat(date[:10])
    near = datetime.timedelta(days=NEAR)
    value = float(amount)
    found, note = {}, ""
    for side, account, other, old in (("from", *sides, old_sides[0]), ("to", *sides[::-1], old_sides[1])):
        if account == old:
            continue
        query = {"accountId": account, "startDate": (day - near).isoformat(), "endDate": (day + near).isoformat(),
                 "amount": f"{value:.2f}", "amount-matchType": "equal"}
        items, _ = await apix.fetch_transactions(query, 200)
        if day > datetime.date.today() and description.strip():
            # Lists leave future dates out, except a keyword search: any word in common will do
            try:
                items = items + (await apix.fetch_transactions(
                    {**query, "keywords": description[:200], "keywords-matchType": "contains_text"}, 200))[0]
            except ValueError:
                note = NO_SEARCH  # some descriptions can't be searched for, and that mustn't block the save for good
        for t in items:
            if str(t.get("id")) != str(tid) and is_copy(t, side, account, other, value):
                found[str(t.get("id"))] = (t, codes(description) & codes(t.get("description")))
    return sorted(found.values(), key=lambda c: not c[1]), note

async def check_copies(tid, sides, old_sides, amount, date, description, not_duplicates):
    """(refusal, note): the answer that stops a save which would probably count a transfer twice, or "" when it can
    go on, and a note for the answer to the save."""
    if not all(sides):
        return "", ""
    copies, note = await find_copies(tid, sides, old_sides, amount, date, description)
    copies = [c for c in copies if str(c[0].get("id")) not in not_duplicates]
    if not copies:
        return "", note
    rows = []
    for t, shared in copies:
        same = f" | same code in both descriptions: {', '.join(quote(c) for c in sorted(shared))}" if shared else ""
        rows.append(f"• {transaction_row(web_txn(t), t)}{same}")
    ids = ", ".join(ident(t.get("id")) for t, _ in copies)
    this = f"transaction {tid}" if tid else "this new transfer"
    return answer(
        f"❌ Not saved: {this} may already be in Buxfer a second time. Buxfer doesn't join the two sides of a transfer into "
        "one, so a transfer between both accounts could count twice. Likely copies (same amount and direction, dates at "
        f"most {NEAR} days apart):",
        rows,
        "If one of them is the same transfer, keep only one: " + (
            "ask the person, delete the copy (delete_transactions), then save this again; if the copy is already between both accounts, "
            f"delete transaction {tid} instead." if tid else
            "don't add another. If it has only one account, make it a transfer between both (save_transaction with its "
            "id), which looks for its copy in the other account. Leave the rest alone: they may only have the same amount."),
        "If they're different transfers, " + (
            "adding the account here will probably not work: with a copy a few days apart, Buxfer has been seen to leave "
            "the account out of a change, without an error. What works is two steps. Ask the person about both before "
            "the first, and don't start if deleting isn't allowed, or the transfer would count twice: save a new transfer "
            f"between both accounts, with {', '.join([str(tid), ids])} in not_duplicates and the fields of transaction {tid}; "
            f"once it reads back right, delete transaction {tid}. The new one doesn't get its attachment, or its URL, which "
            "no tool shows, or its Reconciled status where that isn't allowed." if tid else
            f"call again with the same arguments and their ids in not_duplicates ({ids}).")
        + " If you can't tell, ask the person."), ""
