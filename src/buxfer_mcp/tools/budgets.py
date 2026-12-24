"""Budgets: list_budgets."""
from .. import apix, public_api
from ..app import READ_ONLY, logger, tool
from ..formatting import answer, fmt_amount, ident, name_of
from ..website import website_or_public

def amount_of(value):
    """The number inside a budget amount ({amountType, amount}) or a plain value."""
    return value.get("amount") if isinstance(value, dict) else value

def format_web_budget(b):
    amounts = b.get("amounts") or {}
    text = f"• {name_of(b, 'displayName' if b.get('displayName') else 'name')}\n"
    text += f"  Tag ID: {ident(b.get('id'))}\n"
    text += (f"  Budgeted: {fmt_amount(amount_of(amounts.get('budgeted')))}"
             f" | Spent: {fmt_amount(amount_of(amounts.get('activity')))}"
             f" | Available: {fmt_amount(amount_of(amounts.get('available')))}")
    if b.get("isOverlimit"):
        text += "\n  ⚠️ Over budget"
    return text

async def web_budgets():
    budgeted, _ = await apix.fetch_budgets()
    if not budgeted:
        return "ℹ️ No budgets found"
    return answer(f"📊 **Buxfer Budgets** ({len(budgeted)} total, this period)",
                  ["\n\n".join(format_web_budget(b) for b in budgeted)])

@tool(name="list_budgets", title="List budgets", annotations=READ_ONLY)
async def list_budgets() -> str:
    """Get Buxfer budgets for the current period: each budget's tag, amount budgeted, spent and available."""
    logger.info("Fetching budgets list")
    return await website_or_public(web_budgets, public_api.public_tx_budgets)
