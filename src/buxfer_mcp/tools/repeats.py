"""Repeating transactions: list_repeats."""
from .. import apix
from ..app import READ_ONLY, logger, mcp
from ..formatting import fmt_amount

def format_repeat(r):
    unit = r.get("periodUnit") or ""
    size = r.get("periodSize") or 1
    every = f"every {size} {unit}s" if size != 1 else f"every {unit}"
    text = f"• {r.get('description') or r.get('name', 'Unknown')}\n"
    text += f"  ID: {r.get('id', 'N/A')} | Type: {r.get('type', 'N/A')} | Amount: {fmt_amount(r.get('amount', 0))}\n"
    account = (r.get("account") or {}).get("name")
    text += f"  Account: {account or r.get('accountId', 'N/A')}\n"
    text += f"  Repeats {every} from {r.get('startDate', '?')}"
    if r.get("stopDate"):
        text += f" until {r['stopDate']}"
    if r.get("nextExecution"):
        text += f" | Next: {r['nextExecution']}"
    tags = ", ".join(t.get("name", "") for t in r.get("tags") or [] if isinstance(t, dict))
    if tags:
        text += f"\n  Tags: {tags}"
    return text

@mcp.tool(name="list_repeats", title="List repeating transactions", annotations=READ_ONLY)
async def list_repeats(search: str = "") -> str:
    """Get Buxfer's repeating transactions (called reminders in Buxfer's API): description, amount, account, tags, how often, and the next date. search keeps those whose description, account or tags contain the text, case-insensitive. Needs a Buxfer website session from sign_in."""
    logger.info("Fetching repeating transactions")
    try:
        repeats = await apix.fetch_items("reminders")
    except apix.SessionError as e:
        return f"🔒 {e}"
    except Exception as e:
        logger.error(f"Error listing repeats: {e}")
        return f"❌ Error: {str(e)}"
    total = len(repeats)
    if search:
        needle = search.lower()
        repeats = [r for r in repeats if needle in format_repeat(r).lower()]
    if not repeats:
        return f"ℹ️ No repeating transactions found{' matching ' + repr(search) if search else ''} ({total} in total)"
    heading = f"🔁 **Buxfer Repeating Transactions** ({len(repeats)} of {total})\n\n"
    return heading + "\n\n".join(format_repeat(r) for r in repeats)
