"""Accounts: list_accounts."""
from .. import apix, public_api
from ..app import READ_ONLY, logger, mcp
from ..formatting import fmt_amount
from ..website import website_or_public

def format_web_account(a):
    bank = (a.get("bank") or {}).get("name") or "N/A"
    text = f"• {a.get('name', 'Unknown')} ({bank})\n"
    text += f"  ID: {a.get('id', 'N/A')} | Type: {a.get('typeName', 'N/A')}\n"
    text += f"  Balance: {fmt_amount(a.get('balance', 0))}"
    if a.get("currency"):
        text += f" {a['currency']}"
    if a.get("canSync"):
        text += f"\n  Last Synced: {a.get('lastSynced') or 'Never'}"
    if a.get("status") and a.get("status") != "active":
        text += f"\n  Status: {a['status']}"
    return text

async def web_accounts():
    accounts = await apix.fetch_items("accounts")
    if not accounts:
        return "ℹ️ No accounts found"
    # No grand total: accounts may be in different currencies
    return (f"📊 **Buxfer Accounts** ({len(accounts)} total; a balance without a currency is in "
            "your default currency)\n\n" + "\n\n".join(format_web_account(a) for a in accounts))

@mcp.tool(name="list_accounts", title="List accounts", annotations=READ_ONLY)
async def list_accounts() -> str:
    """Get all Buxfer accounts with their IDs, types, banks, balances (with currency when not your default) and last sync times."""
    logger.info("Fetching accounts list")
    return await website_or_public(web_accounts, public_api.public_tx_accounts)
