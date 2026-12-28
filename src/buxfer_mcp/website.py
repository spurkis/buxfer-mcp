"""Helpers shared by the tools: running a read signed in, name lookups and the transaction-search vocabulary."""

import json

from . import apix, credentials, write_policy
from .app import FAILED, logger
from .formatting import Problem, failure, quote, raw_json

def with_source(text, source):
    """Say where the answer came from (design principle 5), except on errors and raw JSON."""
    if text.startswith(FAILED) or text.lstrip().startswith("{"):
        return text
    return f"{text.rstrip()}\n\n_Source: Buxfer {source}_"

def with_note(note, text):
    """Put a note before an answer, or after a failure, which must start with its mark. Raw JSON has it in its
    notes, so that it stays one JSON object."""
    if note and text.startswith(FAILED):
        return f"{text}\n\n{note.strip()}"
    if note and text.startswith("{"):
        data = json.loads(text)
        return raw_json({**data, "notes": [note.strip(), *data.get("notes", [])]})
    return note + text

async def signed_in(work, doing, nothing=""):
    """Run work, a coroutine function that returns a tool's answer, signed in to the website, and turn what goes wrong
    into an answer. doing: what to call it in the log. nothing: words to put before a request to sign in.
    A tool that writes calls writes.save instead."""
    try:
        if not credentials.get_session():
            raise apix.SessionError(apix.SIGN_IN_MESSAGE)
        return with_source(await work(), "website")
    except apix.SessionError as e:
        return failure(e, f"🔒 {nothing}".strip())
    except write_policy.PolicyError as e:
        return failure(e, "🔒")
    except Exception as e:
        if not hasattr(e, "rows"):  # ours are expected, and the answer says it all
            logger.error(f"Error {doing}")  # failure() logs what and where
        return failure(e)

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
        raise Problem(f"No {kind} named {quote(name)} (see list_{kind}s)")
    raise Problem(f"More than one {kind} is named {quote(name)}: give the full name or the id")

def web_txn(t):
    """A website-API transaction in the flatter shape that format_transaction and transaction_row read."""
    try:
        amount = abs(float(t.get("totalAmount", t.get("amount", 0))))
    except (TypeError, ValueError):
        amount = t.get("amount", 0)
    out = {
        "id": t.get("id"), "description": t.get("description"), "date": t.get("date"),
        "type": t.get("transactionType"), "amount": amount, "status": t.get("status"),
        "tags": ", ".join(t.get("tagNames") or []),
        "accountName": (t.get("account") or {}).get("name"),
    }
    for side in ("fromAccount", "toAccount"):
        if t.get(side):
            out[side] = t[side]
    return out
