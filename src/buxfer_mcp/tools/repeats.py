"""Repeating transactions: list_repeats."""
from .. import apix, listing
from ..app import READ_ONLY, logger, tool
from ..formatting import day, failure, fmt_amount, ident, name_of, quote, word

def tag_names(r):
    return ", ".join(str(t.get("name") or "") for t in r.get("tags") or [] if isinstance(t, dict))

def matches(r, needle):
    """Whether the text (lower case) is in a repeat's description, account or tags."""
    texts = (r.get("description") or r.get("name"), (r.get("account") or {}).get("name"), tag_names(r))
    return any(needle in str(t or "").lower() for t in texts)

def format_repeat(r):
    unit = word(r.get("periodUnit"))
    size = r.get("periodSize") or 1
    every = f"every {ident(size)} {unit}s" if size != 1 else f"every {unit}"
    text = f"• {name_of(r, 'description' if r.get('description') else 'name')}\n"
    text += f"  ID: {ident(r.get('id'))} | Type: {word(r.get('type'))} | Amount: {fmt_amount(r.get('amount', 0))}\n"
    account = r.get("account") or {}
    text += f"  Account: {name_of(account) if account.get('name') else ident(r.get('accountId'))}\n"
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
    """Get Buxfer's repeating transactions (called reminders in Buxfer's API): description, amount, account, tags, how often, and the next date. search keeps those whose description, account or tags contain the text, case-insensitive. A long list is cut: the answer then gives the start to ask for next. Needs a Buxfer website session from sign_in."""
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
