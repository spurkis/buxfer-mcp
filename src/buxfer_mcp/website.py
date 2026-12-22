"""Helpers shared by the tools that use the website API (apix.py): the public-API fallback,
transaction details, name lookups and the transaction-search vocabulary."""
import asyncio

from . import apix, credentials
from .app import FAILED, logger

MAX_DETAILS = 50  # website-API lookups per list_transactions call

async def fetch_details(transactions):
    """Fetch website-API details for up to MAX_DETAILS transactions.

    Returns (details_by_id, note). Never raises: without a website session the
    note explains how to sign in and the listing carries on without details.
    """
    ids = [t.get("id") for t in transactions[:MAX_DETAILS] if t.get("id")]
    if not ids:
        return {}, ""
    semaphore = asyncio.Semaphore(5)

    async def one(tid):
        async with semaphore:
            return tid, await apix.fetch_transaction(tid)

    try:
        results = await asyncio.gather(*(one(t) for t in ids), return_exceptions=True)
    except Exception as e:  # pragma: no cover - gather with return_exceptions doesn't raise
        return {}, f"⚠️ Details unavailable: {e}"
    details, failed = {}, 0
    for r in results:
        if isinstance(r, apix.SessionError):
            return {}, f"⚠️ {r}"
        if isinstance(r, Exception):
            failed += 1
            continue
        tid, data = r
        details[tid] = data
    note = ""
    if failed:
        note += f"⚠️ Details unavailable for {failed} transaction(s) (for example the parent of a split).\n"
    if len(transactions) > MAX_DETAILS:
        note += f"ℹ️ Details shown for the first {MAX_DETAILS} transactions only.\n"
    return details, note

# === READS: website first, public API as the fallback ===

FALLBACK_NOTE = ("ℹ️ The Buxfer website session has expired, so this comes from the public API "
                 "(fewer fields). Ask Claude to sign in again with sign_in.\n\n")

def with_source(text, source):
    """Say which API answered (design principle 5), except on errors and raw JSON."""
    if text.startswith(FAILED) or text.lstrip().startswith("{"):
        return text
    return f"{text.rstrip()}\n\n_Source: Buxfer {source}_"

def with_note(note, text):
    """Put a note before an answer, or after a failure, which must start with its mark."""
    if note and text.startswith(FAILED):
        return f"{text}\n\n{note.strip()}"
    return note + text

async def website_or_public(website, public):
    """Run the website read when signed in; otherwise, or if the session has expired, the public one.

    website and public are zero-argument coroutine functions returning the tool's text."""
    if credentials.get_session():
        try:
            return with_source(await website(), "website")
        except apix.SessionError as e:
            if not credentials.get_token():
                return f"🔒 {e}"
            logger.info("Website session expired; using the public API")
            return with_source(with_note(FALLBACK_NOTE, await public()), "public API")
        except Exception as e:
            logger.error(f"Website read failed: {e}")
            return f"❌ Error: {str(e)}"
    if not credentials.get_token():
        return f"🔒 {apix.SIGN_IN_MESSAGE}"
    return with_source(await public(), "public API")

MATCH_TYPES = {"any": "contains_text", "contains": "contains_text", "contains_text": "contains_text",
               "phrase": "phrase", "exact": "exact_match", "exact_match": "exact_match",
               "starts_with": "starts_with", "wildcard": "regexp", "regexp": "regexp"}
AMOUNT_MATCHES = {"=": "equal", "equal": "equal", ">": "gt", "gt": "gt", ">=": "gte", "gte": "gte",
                  "<": "lt", "lt": "lt", "<=": "lte", "lte": "lte"}

def find_by_name(items, name, kind, keys=("name",)):
    """The id of the item whose name (any of keys) matches, ignoring case; ValueError otherwise."""
    wanted = name.strip().lower()
    matches = [i for i in items if any(str(i.get(k) or "").lower() == wanted for k in keys)]
    ids = {m.get("id") for m in matches}
    if len(ids) == 1:
        return matches[0].get("id")
    if not ids:
        raise ValueError(f"No {kind} named '{name}' (see list_{kind}s)")
    raise ValueError(f"More than one {kind} is named '{name}': give the full name or the id")

def web_txn(t):
    """A website-API transaction in the public API's shape, for format_transaction."""
    try:
        amount = abs(float(t.get("totalAmount", t.get("amount", 0))))
    except (TypeError, ValueError):
        amount = t.get("amount", 0)
    out = {
        "id": t.get("id"), "description": t.get("description"), "date": t.get("date"),
        "type": t.get("transactionType"), "amount": amount, "status": t.get("status"),
        "tags": ", ".join(t.get("tagNames") or []),
        "accountName": (t.get("account") or {}).get("name", "Unknown"),
    }
    for side in ("fromAccount", "toAccount"):
        if t.get(side):
            out[side] = t[side]
    return out
