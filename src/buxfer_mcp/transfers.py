"""Finding a copy of a transfer before saving another. Buxfer never matches the two sides of a transfer: when one
account has a one-sided transfer and the other its own copy, a transfer between both counts twice."""
import datetime
import re

from . import apix
from .formatting import answer, ident, quote, transaction_row
from .website import web_txn

NEAR = 5  # days apart: transit over a long weekend, but less than a weekly transfer
CODE = re.compile(r"[a-z0-9]{5,}")

UNCHECKED = ("\n\n⚠️ Not checked for duplicates: Buxfer never matches the two sides of a transfer, and looking for a copy "
             "in the other account needs Buxfer's website (sign_in). Look for one with list_transactions.")

def codes(text):
    """The words of a description that look like a reference: 5 or more letters and digits, with a digit."""
    return {w for w in CODE.findall(str(text or "").lower()) if re.search(r"\d", w)}

def _id(t, key):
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
        return _id(t, this) == account_id and _id(t, that) in ("", other_id)
    # A bank import often has one side of a transfer as plain money in or out
    return kind in (("income", "refund") if side == "to" else ("expense",))

async def find_copies(tid, from_id, to_id, had, amount, date, description):
    """[(transaction, codes it shares)] for the likely copies in the accounts that the transfer newly gets, best
    first. had: the ids of the accounts it was in before."""
    day = datetime.date.fromisoformat(date[:10])
    near = datetime.timedelta(days=NEAR)
    value = float(amount)
    found = {}
    for side, account, other in (("from", from_id, to_id), ("to", to_id, from_id)):
        if account in had:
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
                pass  # some descriptions can't be searched for, and that mustn't block the save for good
        for t in items:
            if str(t.get("id")) != str(tid) and is_copy(t, side, account, other, value):
                found[str(t.get("id"))] = (t, codes(description) & codes(t.get("description")))
    return sorted(found.values(), key=lambda c: not c[1])

async def check_copies(tid, from_id, to_id, had, amount, date, description, not_duplicates):
    """The answer that stops a save which would probably count a transfer twice, or "" when it can go on."""
    from_id, to_id = str(from_id or ""), str(to_id or "")
    if not (from_id and to_id) or {from_id, to_id} <= had:
        return ""
    copies = [c for c in await find_copies(tid, from_id, to_id, had, amount, date, description)
              if str(c[0].get("id")) not in not_duplicates]
    if not copies:
        return ""
    rows = []
    for t, shared in copies:
        same = f" | same code in both descriptions: {', '.join(quote(c) for c in sorted(shared))}" if shared else ""
        rows.append(f"• {transaction_row(web_txn(t), t)}{same}")
    ids = ", ".join(ident(t.get("id")) for t, _ in copies)
    this = f"transaction {tid}" if tid else "this new transfer"
    return answer(
        f"❌ Not saved: {this} may already be in Buxfer a second time. Buxfer never matches the two sides of a transfer, "
        "so saving it between both accounts would count it twice. Likely copies (same amount and direction, dates at "
        f"most {NEAR} days apart):",
        rows,
        "If one of them is the same transfer, keep only one: " + (
            "delete the copy (delete_transactions), then save this again; if the copy is already between both accounts, "
            f"delete transaction {tid} instead." if tid else
            "don't add another. If the one that's there has only one account, make it a transfer between both "
            "(save_transaction with its id)."),
        "If they're different transfers, call again with the same arguments and their ids in not_duplicates "
        f"({ids}). If you can't tell, ask the person.")
