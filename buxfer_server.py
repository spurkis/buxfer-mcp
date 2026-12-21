#!/usr/bin/env python3
"""
Simple Buxfer MCP Server - Manage your Buxfer transactions and accounts
"""
import asyncio
import calendar
import datetime
import json
import logging
import os
import re
import sys

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ClientCapabilities, ElicitationCapability, Icon, ToolAnnotations
from pydantic import BaseModel, Field

import buxfer_apix
import credentials
import write_policy
from version import USER_AGENT, __version__

# Configure logging to stderr
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    stream=sys.stderr
)
logger = logging.getLogger("buxfer-server")

# Initialize MCP server - NO PROMPT PARAMETER!
def server_icons():
    """The server's icon (assets/), as data URIs: an SVG, and a PNG for apps that don't draw SVG."""
    import base64
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
    icons = []
    for name, mime, sizes in (("icon.svg", "image/svg+xml", ["any"]), ("icon.png", "image/png", ["128x128"])):
        try:
            with open(os.path.join(here, name), "rb") as f:
                data = base64.b64encode(f.read()).decode()
        except OSError:
            continue
        icons.append(Icon(src=f"data:{mime};base64,{data}", mime_type=mime, sizes=sizes))
    return icons or None

mcp = MCPServer(
    "buxfer",
    icons=server_icons(),
    title="Buxfer",
    description="Read and update your Buxfer accounts, transactions, tags, budgets, rules and repeats.",
    website_url="https://github.com/spurkis/buxfer-mcp",
    version=__version__,
)

# Reads never change Buxfer, so apps can run them without asking.
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)

# Configuration
BUXFER_API_BASE = "https://www.buxfer.com/api"
LOGIN_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "buxfer_login.py")
LOGIN_TIMEOUT = 330  # seconds; the script itself gives up after 300

# === UTILITY FUNCTIONS ===

def fmt_amount(value):
    """Format a monetary value, tolerating string amounts from the API.

    No currency symbol: the API does not say which currency an account is in.
    """
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)

def signed_amount(txn):
    """Amount as Buxfer's UI shows it: the API sends expenses unsigned, the UI shows them negative."""
    amount = txn.get("amount", 0)
    if txn.get("type") == "expense":
        try:
            return -float(amount)
        except (TypeError, ValueError):
            pass
    return amount

def format_txn_account(txn):
    """Account name, or 'From --> To' for transfers (which have no accountName)."""
    source, target = txn.get("fromAccount"), txn.get("toAccount")
    if source or target:
        return f"{(source or {}).get('name', 'Unknown')} --> {(target or {}).get('name', 'Unknown')}"
    return txn.get("accountName", "Unknown")

def format_account(account):
    """Format a single account for display."""
    balance = account.get("balance", 0)
    last_synced = account.get("lastSynced", "Never")
    return f"• {account.get('name', 'Unknown')} ({account.get('bank', 'N/A')})\n  ID: {account.get('id', 'N/A')}\n  Balance: {fmt_amount(balance)}\n  Last Synced: {last_synced}"

def format_transaction(txn, detail=None):
    """Format a single transaction for display; detail is its website-API record, if fetched."""
    txn_type = txn.get("type", "unknown")
    status = txn.get("status", "")
    tags = txn.get("tags", "")
    account_name = format_txn_account(txn)
    
    result = f"• {txn.get('description', 'No description')} ({txn.get('date', 'No date')})\n"
    result += f"  ID: {txn.get('id', 'N/A')}\n"
    result += f"  Type: {txn_type} | Amount: {fmt_amount(signed_amount(txn))}\n"
    result += f"  Account: {account_name}"
    
    if status:
        result += f" | Status: {status}"
    if tags:
        result += f" | Tags: {tags}"
    
    extra_info = txn.get("extraInfo", "")
    if extra_info:
        result += f"\n  Info: {extra_info}"

    if detail:
        result += format_detail(detail)

    return result

def format_detail(detail):
    """Extra lines from the website API: memo, currency, split and attachment flags."""
    lines = ""
    if detail.get("memo"):
        lines += f"\n  Memo: {detail['memo']}"
    if detail.get("currency"):
        lines += f"\n  Currency: {detail['currency']}"
    flags = []
    if detail.get("isSplit"):
        flags.append("split")
    if detail.get("hasAttachment"):
        flags.append("has attachment")
    if flags:
        lines += f"\n  Flags: {', '.join(flags)}"
    return lines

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
            return tid, await buxfer_apix.fetch_transaction(tid)

    try:
        results = await asyncio.gather(*(one(t) for t in ids), return_exceptions=True)
    except Exception as e:  # pragma: no cover - gather with return_exceptions doesn't raise
        return {}, f"⚠️ Details unavailable: {e}"
    details, failed = {}, 0
    for r in results:
        if isinstance(r, buxfer_apix.SessionError):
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

async def make_buxfer_request(method, endpoint, params=None, data=None):
    """Make a request to the Buxfer API."""
    token = credentials.get_token()  # read on every call: keyring changes apply at once
    if not token:
        raise ValueError("No Buxfer API token: ask Claude to sign in to Buxfer's website with sign_in, or save a token in the OS keyring (service 'buxfer-mcp', entry 'api-token')")
    
    url = f"{BUXFER_API_BASE}/{endpoint}"
    
    # Add token to query params
    if params is None:
        params = {}
    params["token"] = token
    
    # httpx error messages include the request URL (which carries the token),
    # so never let them propagate verbatim.
    try:
        async with httpx.AsyncClient(timeout=30.0, headers={"user-agent": USER_AGENT}) as client:
            if method.upper() == "GET":
                response = await client.get(url, params=params)
            elif method.upper() == "POST":
                response = await client.post(url, params=params, data=data)
            else:
                raise ValueError(f"Unsupported HTTP method: {method}")

            response.raise_for_status()
            result = response.json()
    except httpx.HTTPStatusError as e:
        raise ValueError(f"Buxfer API returned HTTP {e.response.status_code} for endpoint '{endpoint}'") from None
    except httpx.HTTPError as e:
        raise ValueError(f"HTTP error ({type(e).__name__}) calling Buxfer endpoint '{endpoint}'") from None

    # Check for API-level errors
    if "response" in result:
        status = result["response"].get("status", "")
        if status.startswith("ERROR"):
            raise ValueError(f"Buxfer API error: {status}")

    return result

# === MCP TOOLS ===

def format_saved_transaction(txn, heading, fallback_id="N/A"):
    """Format the transaction Buxfer echoes back after a create or change."""
    response_text = f"✅ {heading}\n\n"
    response_text += f"ID: {txn.get('id', fallback_id)}\n"
    response_text += f"Description: {txn.get('description', 'N/A')}\n"
    response_text += f"Amount: {fmt_amount(signed_amount(txn))}\n"
    response_text += f"Type: {txn.get('type', 'N/A')}\n"
    response_text += f"Date: {txn.get('date', 'N/A')}\n"
    response_text += f"Account: {format_txn_account(txn)}\n"
    response_text += f"Status: {txn.get('status', 'N/A')}"

    if txn.get('tags'):
        response_text += f"\nTags: {txn.get('tags')}"

    return response_text

async def public_set_transaction(transaction_id: str = "", description: str = "", amount: str = "", account_id: str = "", account_name: str = "", date: str = "", tags: str = "", transaction_type: str = "", status: str = "", from_account_id: str = "", to_account_id: str = "") -> str:
    """Create or change a transaction with the public API (no memo, url or reconciled status)."""

    try:
        if (from_account_id or to_account_id) and (account_id or account_name):
            return "❌ Error: Use from_account_id/to_account_id for transfers, or account_id/account_name otherwise, not both"

        if transaction_id:
            if account_name:
                return "❌ Error: account_name only applies when creating; pass account_id to move a transaction"

            data = {"id": transaction_id}

            if description:
                data["description"] = description
            if amount:
                data["amount"] = amount
            if account_id:
                data["accountId"] = account_id
            if from_account_id:
                data["fromAccountId"] = from_account_id
            if to_account_id:
                data["toAccountId"] = to_account_id
            if date:
                data["date"] = date
            if tags:
                data["tags"] = tags
            if transaction_type:
                data["type"] = transaction_type
            if status:
                data["status"] = status

            if len(data) == 1:
                return "❌ Error: Provide at least one field to change"

            result = await make_buxfer_request("POST", "transaction_edit", data=data)
            if "response" in result:
                return format_saved_transaction(result["response"], "Transaction updated successfully!", transaction_id)
            return "❌ Error: Unexpected response format from Buxfer API"

        if not description:
            return "❌ Error: Description is required"
        if not amount:
            return "❌ Error: Amount is required"
        if from_account_id or to_account_id:
            if transaction_type != "transfer":
                return "❌ Error: from_account_id/to_account_id only apply to transfers; set transaction_type to transfer"
            if not from_account_id or not to_account_id:
                return "❌ Error: Provide both from_account_id and to_account_id, or just account_id for a one-sided transfer"
        elif not account_id and not account_name:
            return "❌ Error: Either account_id or account_name is required"

        data = {
            "description": description,
            "amount": amount,
            "type": transaction_type or "expense",
            "status": status or "cleared"
        }

        if account_id:
            data["accountId"] = account_id
        if account_name:
            data["accountName"] = account_name
        if from_account_id:
            data["fromAccountId"] = from_account_id
        if to_account_id:
            data["toAccountId"] = to_account_id
        if date:
            data["date"] = date
        if tags:
            data["tags"] = tags

        result = await make_buxfer_request("POST", "transaction_add", data=data)
        if "response" in result:
            return format_saved_transaction(result["response"], "Transaction added successfully!")
        return "❌ Error: Unexpected response format from Buxfer API"

    except Exception as e:
        logger.error(f"Error setting transaction: {e}")
        return f"❌ Error: {str(e)}"

async def public_tx_accounts() -> str:
    """Get all Buxfer accounts with their current balances, IDs, banks, and last sync times."""
    logger.info("Fetching accounts list")
    
    try:
        result = await make_buxfer_request("GET", "accounts")
        
        if "response" in result and "accounts" in result["response"]:
            accounts = result["response"]["accounts"]
            
            if not accounts:
                return "ℹ️ No accounts found"
            
            response_text = f"📊 **Buxfer Accounts** ({len(accounts)} total)\n\n"
            
            for account in accounts:
                response_text += format_account(account) + "\n\n"
            
            # No grand total: accounts may be in different currencies
            return response_text.rstrip()
        
        return "❌ Error: Unexpected response format from Buxfer API"
        
    except Exception as e:
        logger.error(f"Error listing accounts: {e}")
        return f"❌ Error: {str(e)}"

MAX_AUTO_PAGES = 60  # safety cap when auto-paginating client-side filters (~6000 txns)
MAX_DISPLAY = 200    # cap on how many transactions to render in one response

RAW_DETAIL_SKIP = {"account", "fromAccount", "toAccount", "accessControl", "requireCaptcha", "__ts"}

def format_raw_transactions(transactions, num_total, truncated=False, details=None, details_note=""):
    """Render transactions exactly as Buxfer returned them, with every field.

    details maps transaction id to its website-API record; when given, it is added
    under a "details" key (minus account objects and page metadata)."""
    shown = transactions[:MAX_DISPLAY]
    if details:
        shown = [
            {**t, "details": {k: v for k, v in details[t.get("id")].items() if k not in RAW_DETAIL_SKIP}}
            if t.get("id") in details else t
            for t in shown
        ]
    out = {
        "numTransactions": num_total,
        "returned": len(shown),
        "matching": len(transactions),
        "scanTruncated": truncated,
    }
    if details_note:
        out["detailsNote"] = details_note.strip()
    out["transactions"] = shown
    return json.dumps(out, indent=2, ensure_ascii=False)

async def fetch_all_transactions(params):
    """Fetch all pages for the given server-side filters. Returns (transactions, num_total, truncated)."""
    first = await make_buxfer_request("GET", "transactions", params={**params, "page": 1})
    resp = first.get("response", {})
    transactions = list(resp.get("transactions", []))
    num_total = int(resp.get("numTransactions", 0))
    total_pages = (num_total + 99) // 100
    pages_to_fetch = min(total_pages, MAX_AUTO_PAGES)

    # Fetch remaining pages concurrently (bounded), preserving page order
    semaphore = asyncio.Semaphore(5)

    async def fetch_page(p):
        async with semaphore:
            r = await make_buxfer_request("GET", "transactions", params={**params, "page": p})
            return r.get("response", {}).get("transactions", [])

    pages = await asyncio.gather(*(fetch_page(p) for p in range(2, pages_to_fetch + 1)))
    for page_txns in pages:
        transactions.extend(page_txns)

    return transactions, num_total, total_pages > MAX_AUTO_PAGES

async def public_tx_transactions(account_id: str = "", account_name: str = "", tag_name: str = "", start_date: str = "", end_date: str = "", month: str = "", status: str = "", transaction_type: str = "", untagged: bool = False, page: str = "1", raw: bool = False, details: bool = False) -> str:
    """Transactions from the public API (100 a page); details adds website fields for the first 50."""
    logger.info("Fetching transactions")

    try:
        params = {}

        if account_id:
            params["accountId"] = account_id
        if account_name:
            params["accountName"] = account_name
        if tag_name:
            params["tagName"] = tag_name
        if start_date:
            params["startDate"] = start_date
        if end_date:
            params["endDate"] = end_date
        if month:
            params["month"] = month
        if status:
            params["status"] = status

        want_untagged = untagged
        client_filtering = bool(transaction_type) or want_untagged

        # Build the shared filter-description line
        filters_applied = []
        if account_name:
            filters_applied.append(f"Account: {account_name}")
        elif account_id:
            filters_applied.append(f"Account ID: {account_id}")
        if tag_name:
            filters_applied.append(f"Tag: {tag_name}")
        if start_date and end_date:
            filters_applied.append(f"Date: {start_date} to {end_date}")
        elif month:
            filters_applied.append(f"Month: {month}")
        if status:
            filters_applied.append(f"Status: {status}")
        if transaction_type:
            filters_applied.append(f"Type: {transaction_type}")
        if want_untagged:
            filters_applied.append("Untagged only")

        if client_filtering:
            transactions, num_total, truncated = await fetch_all_transactions(params)

            if transaction_type:
                transactions = [t for t in transactions if t.get("type", "").lower() == transaction_type.lower()]
            if want_untagged:
                transactions = [t for t in transactions if not t.get("tags")]

            if not transactions:
                return "ℹ️ No transactions found matching your criteria"

            if raw:
                detail_map, detail_note = await fetch_details(transactions[:MAX_DISPLAY]) if details else ({}, "")
                return format_raw_transactions(transactions, num_total, truncated, detail_map, detail_note)

            response_text = f"📋 **Buxfer Transactions** ({len(transactions)} matching, scanned {num_total} total)\n\n"
            if filters_applied:
                response_text += f"**Filters:** {', '.join(filters_applied)}\n\n"
            if truncated:
                response_text += f"⚠️ Only the most recent {MAX_AUTO_PAGES * 100} transactions were scanned — narrow the date range for a complete view.\n\n"

            shown = transactions[:MAX_DISPLAY]
            detail_map, detail_note = await fetch_details(shown) if details else ({}, "")
            if detail_note:
                response_text += detail_note + "\n"
            for txn in shown:
                response_text += format_transaction(txn, detail_map.get(txn.get("id"))) + "\n\n"
            if len(transactions) > MAX_DISPLAY:
                response_text += f"…and {len(transactions) - MAX_DISPLAY} more (showing first {MAX_DISPLAY}).\n\n"

            # No total: accounts may be in different currencies
            return response_text.rstrip()

        # Default: single-page behavior
        if page:
            params["page"] = page

        result = await make_buxfer_request("GET", "transactions", params=params)

        if "response" in result and "transactions" in result["response"]:
            transactions = result["response"]["transactions"]
            num_total = int(result["response"].get("numTransactions", 0))

            if not transactions:
                return "ℹ️ No transactions found matching your criteria"

            if raw:
                detail_map, detail_note = await fetch_details(transactions) if details else ({}, "")
                return format_raw_transactions(transactions, num_total, details=detail_map, details_note=detail_note)

            current_page = int(page) if page else 1
            response_text = f"📋 **Buxfer Transactions** (Page {current_page}, {len(transactions)} of {num_total} total)\n\n"

            if filters_applied:
                response_text += f"**Filters:** {', '.join(filters_applied)}\n\n"

            detail_map, detail_note = await fetch_details(transactions) if details else ({}, "")
            if detail_note:
                response_text += detail_note + "\n"
            for txn in transactions:
                response_text += format_transaction(txn, detail_map.get(txn.get("id"))) + "\n\n"

            # Add pagination info
            if num_total > len(transactions):
                total_pages = (num_total + 99) // 100  # Round up
                response_text += f"**Page {current_page} of {total_pages}** (Use page parameter to view more)"

            return response_text

        return "❌ Error: Unexpected response format from Buxfer API"

    except Exception as e:
        logger.error(f"Error listing transactions: {e}")
        return f"❌ Error: {str(e)}"

async def public_tx_budgets() -> str:
    """Get all Buxfer budgets with their limits, remaining amounts, periods, and associated tags."""
    logger.info("Fetching budgets list")

    try:
        result = await make_buxfer_request("GET", "budgets")

        if "response" in result and "budgets" in result["response"]:
            budgets = result["response"]["budgets"]

            if not budgets:
                return "ℹ️ No budgets found"

            response_text = f"📊 **Buxfer Budgets** ({len(budgets)} total)\n\n"

            for budget in budgets:
                limit = budget.get("limit", "N/A")
                remaining = budget.get("remaining", 0)
                response_text += f"• {budget.get('name', 'Unknown')}\n"
                response_text += f"  ID: {budget.get('id', 'N/A')}\n"
                response_text += f"  Limit: {limit} | Remaining: {fmt_amount(remaining)}\n"
                response_text += f"  Period: {budget.get('period', 'N/A')}"
                if budget.get("currentPeriod"):
                    response_text += f" ({budget.get('currentPeriod')})"
                if budget.get("tags"):
                    response_text += f"\n  Tags: {budget.get('tags')}"
                response_text += "\n\n"

            return response_text

        return "❌ Error: Unexpected response format from Buxfer API"

    except Exception as e:
        logger.error(f"Error listing budgets: {e}")
        return f"❌ Error: {str(e)}"

async def public_tx_tags() -> str:
    """Get all Buxfer transaction tags with their IDs and parent tag relationships."""
    logger.info("Fetching tags list")

    try:
        result = await make_buxfer_request("GET", "tags")

        if "response" in result and "tags" in result["response"]:
            tags = result["response"]["tags"]

            if not tags:
                return "ℹ️ No tags found"

            response_text = f"🏷️ **Buxfer Tags** ({len(tags)} total)\n\n"

            for tag in tags:
                response_text += f"• {tag.get('name', 'Unknown')}\n"
                response_text += f"  ID: {tag.get('id', 'N/A')}"
                parent_id = tag.get("parentId", -1)
                if parent_id and parent_id != -1:
                    response_text += f" | Parent ID: {parent_id}"
                response_text += "\n\n"

            return response_text

        return "❌ Error: Unexpected response format from Buxfer API"

    except Exception as e:
        logger.error(f"Error listing tags: {e}")
        return f"❌ Error: {str(e)}"

# === READS: website first, public API as the fallback ===

FALLBACK_NOTE = ("ℹ️ The Buxfer website session has expired, so this comes from the public API "
                 "(fewer fields). Ask Claude to sign in again with sign_in.\n\n")

def with_source(text, source):
    """Say which API answered (design principle 5), except on errors and raw JSON."""
    if text.startswith(("❌", "🔒")) or text.lstrip().startswith("{"):
        return text
    return f"{text.rstrip()}\n\n_Source: Buxfer {source}_"

async def website_or_public(website, public):
    """Run the website read when signed in; otherwise, or if the session has expired, the public one.

    website and public are zero-argument coroutine functions returning the tool's text."""
    if credentials.get_session():
        try:
            return with_source(await website(), "website")
        except buxfer_apix.SessionError as e:
            if not credentials.get_token():
                return f"🔒 {e}"
            logger.info("Website session expired; using the public API")
            return with_source(FALLBACK_NOTE + await public(), "public API")
        except Exception as e:
            logger.error(f"Website read failed: {e}")
            return f"❌ Error: {str(e)}"
    if not credentials.get_token():
        return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
    return with_source(await public(), "public API")

def amount_of(value):
    """The number inside a budget amount ({amountType, amount}) or a plain value."""
    return value.get("amount") if isinstance(value, dict) else value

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
    accounts = await buxfer_apix.fetch_items("accounts")
    if not accounts:
        return "ℹ️ No accounts found"
    # No grand total: accounts may be in different currencies
    return (f"📊 **Buxfer Accounts** ({len(accounts)} total; a balance without a currency is in "
            "your default currency)\n\n" + "\n\n".join(format_web_account(a) for a in accounts))

@mcp.tool(name="list_accounts", title="List accounts", annotations=READ_ONLY)
async def list_accounts() -> str:
    """Get all Buxfer accounts with their IDs, types, banks, balances (with currency when not your default) and last sync times."""
    logger.info("Fetching accounts list")
    return await website_or_public(web_accounts, public_tx_accounts)

def format_tag(tag):
    text = f"• {tag.get('name', 'Unknown')}\n  ID: {tag.get('id', 'N/A')}"
    parent_id = tag.get("parentId")
    if parent_id and parent_id != -1:
        text += f" | Parent ID: {parent_id}"
    return text

async def web_tags():
    tags = await buxfer_apix.fetch_items("tags")
    if not tags:
        return "ℹ️ No tags found"
    return f"🏷️ **Buxfer Tags** ({len(tags)} total)\n\n" + "\n\n".join(format_tag(t) for t in tags)

@mcp.tool(name="list_tags", title="List tags", annotations=READ_ONLY)
async def list_tags() -> str:
    """Get all Buxfer transaction tags with their IDs and parent tag relationships."""
    logger.info("Fetching tags list")
    return await website_or_public(web_tags, public_tx_tags)

def format_web_budget(b):
    amounts = b.get("amounts") or {}
    text = f"• {b.get('displayName') or b.get('name', 'Unknown')}\n"
    text += f"  Tag ID: {b.get('id', 'N/A')}\n"
    text += (f"  Budgeted: {fmt_amount(amount_of(amounts.get('budgeted')))}"
             f" | Spent: {fmt_amount(amount_of(amounts.get('activity')))}"
             f" | Available: {fmt_amount(amount_of(amounts.get('available')))}")
    if b.get("isOverlimit"):
        text += "\n  ⚠️ Over budget"
    return text

async def web_budgets():
    budgeted, _ = await buxfer_apix.fetch_budgets()
    if not budgeted:
        return "ℹ️ No budgets found"
    return (f"📊 **Buxfer Budgets** ({len(budgeted)} total, this period)\n\n"
            + "\n\n".join(format_web_budget(b) for b in budgeted))

@mcp.tool(name="list_budgets", title="List budgets", annotations=READ_ONLY)
async def list_budgets() -> str:
    """Get Buxfer budgets for the current period: each budget's tag, amount budgeted, spent and available."""
    logger.info("Fetching budgets list")
    return await website_or_public(web_budgets, public_tx_budgets)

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
        repeats = await buxfer_apix.fetch_items("reminders")
    except buxfer_apix.SessionError as e:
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

# --- transactions ---

MATCH_TYPES = {"any": "contains_text", "contains": "contains_text", "contains_text": "contains_text",
               "phrase": "phrase", "exact": "exact_match", "exact_match": "exact_match",
               "starts_with": "starts_with", "wildcard": "regexp", "regexp": "regexp"}
AMOUNT_MATCHES = {"=": "equal", "equal": "equal", ">": "gt", "gt": "gt", ">=": "gte", "gte": "gte",
                  "<": "lt", "lt": "lt", "<=": "lte", "lte": "lte"}
DEFAULT_LIMIT, MAX_LIMIT = 50, 500

def month_range(text, today=None):
    """'jan 2024', 'January', '2024-01' -> (first day, last day) as YYYY-MM-DD; ValueError if unreadable."""
    today = today or datetime.date.today()
    text = text.strip()
    for fmt in ("%b %Y", "%B %Y", "%Y-%m", "%b", "%B"):
        try:
            d = datetime.datetime.strptime(text.title(), fmt)
        except ValueError:
            continue
        year = d.year if "%Y" in fmt else today.year
        last = calendar.monthrange(year, d.month)[1]
        return f"{year}-{d.month:02d}-01", f"{year}-{d.month:02d}-{last:02d}"
    raise ValueError(f"Couldn't read month '{text}': use e.g. 'jan 2024' or '2024-01'")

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

async def web_params(f):
    """Website filter parameters for list_transactions' arguments f: (params, type_filter). ValueError if invalid."""
    params = {}
    if f["account_id"]:
        params["accountId"] = f["account_id"]
    elif f["account_name"]:
        params["accountId"] = find_by_name(await buxfer_apix.fetch_items("accounts"), f["account_name"], "account")
    if f["untagged"]:
        if f["tag_name"]:
            raise ValueError("Use tag_name or untagged, not both")
        params["tagId"] = 0
    elif f["tag_name"]:
        params["tagId"] = find_by_name(await buxfer_apix.fetch_items("tags"), f["tag_name"], "tag", ("name", "relativeName"))
    start, end = f["start_date"], f["end_date"]
    if f["month"] and not (start or end):
        start, end = month_range(f["month"])
    if start:
        params["startDate"] = start
    if end:
        params["endDate"] = end
    if f["status"]:
        params["status"] = f["status"].lower()
    type_filter = ""
    if f["transaction_type"]:
        code = buxfer_apix.TYPE_CODES.get(f["transaction_type"].lower())
        if code:
            params["transactionType"] = code
        else:
            type_filter = f["transaction_type"].lower()  # filtered here, after fetching
    if f["keywords"]:
        match = MATCH_TYPES.get((f["match_type"] or "any").lower())
        if not match:
            raise ValueError(f"match_type must be one of {', '.join(sorted(set(MATCH_TYPES)))}")
        params["keywords"] = f["keywords"]
        params["keywords-matchType"] = match
    if f["amount"]:
        match = AMOUNT_MATCHES.get((f["amount_match"] or "=").lower())
        if not match:
            raise ValueError("amount_match must be one of =, >, >=, <, <=")
        params["amount"] = f["amount"]
        params["amount-matchType"] = match
    return params, type_filter

async def web_transactions(f):
    """Website listing for the filters f (a dict of list_transactions' arguments)."""
    try:
        params, type_filter = await web_params(f)
    except ValueError as e:
        return f"❌ Error: {e}"
    if "," in str(params.get("accountId", "")) and not f.get("summary"):
        return "❌ Error: account_id takes one account when listing (several only with summary=true)"
    if f.get("summary"):
        if type_filter:
            return f"❌ Error: summary can't filter by type '{type_filter}' (only expense, income, transfer, refund)"
        return await web_summary(params, f.get("by_account"))

    try:
        limit = int(f["limit"] or DEFAULT_LIMIT)
        page = max(1, int(f["page"] or 1))
    except ValueError:
        return "❌ Error: limit and page must be whole numbers"
    limit = min(MAX_LIMIT, max(1, limit))
    page_span = -(-limit // buxfer_apix.PAGE_SIZE) * buxfer_apix.PAGE_SIZE  # whole website pages
    items, more = await buxfer_apix.fetch_transactions(params, limit, start=(page - 1) * page_span + 1)

    if not f["include_forecast"]:
        items = [t for t in items if not t.get("isForecastTransaction")]
    if type_filter:
        items = [t for t in items if str(t.get("transactionType", "")).lower() == type_filter]
    if not items:
        return "ℹ️ No transactions found matching your criteria" + (
            f" on page {page}" if page > 1 else "")

    if f["raw"]:
        return json.dumps({"page": page, "returned": len(items), "more": more, "transactions": items},
                          indent=2, ensure_ascii=False)

    text = f"📋 **Buxfer Transactions** (page {page}, {len(items)} shown)\n\n"
    filters = [f"{k}={v}" for k, v in params.items()]
    if filters:
        text += f"**Filters:** {', '.join(filters)}\n\n"
    if type_filter:
        text += f"ℹ️ Type '{type_filter}' was filtered after fetching, so a page can hold fewer than {limit}.\n\n"
    text += "\n\n".join(format_transaction(web_txn(t), t) for t in items)
    if more:
        text += f"\n\n**More transactions match:** ask for page={page + 1}"
    return text

STATUSES = ("pending", "cleared", "reconciled")

async def web_summary(params, by_account=False):
    """Counts by status (and by account when asked), from the totals on Buxfer's list pages."""
    statuses = [params["status"]] if params.get("status") else list(STATUSES)
    base = {k: v for k, v in params.items() if k != "status"}
    totals = {}
    for n, st in enumerate(statuses):
        if n:
            await asyncio.sleep(buxfer_apix.PAGE_DELAY)
        totals[st] = await buxfer_apix.fetch_total({**base, "status": st})
    rows = {}
    if by_account:
        accounts = await buxfer_apix.fetch_items("accounts")
        names = {str(a.get("id")): a.get("name") for a in accounts}
        given = [i.strip() for i in str(base.get("accountId") or "").split(",") if i.strip()]
        ids = given or list(names)
        for st in statuses:
            if not totals[st]:
                continue
            for aid in ids:
                await asyncio.sleep(buxfer_apix.PAGE_DELAY)
                count = await buxfer_apix.fetch_total({**base, "accountId": aid, "status": st})
                if count:
                    rows.setdefault(names.get(aid, aid), {})[st] = count
    text = "📊 **Buxfer Transactions summary**\n\n"
    filters = [f"{k}={v}" for k, v in params.items()]
    if filters:
        text += f"**Filters:** {', '.join(filters)}\n\n"
    text += "| Account | " + " | ".join(st.title() for st in statuses) + " | Total |\n"
    text += "|---" * (len(statuses) + 2) + "|\n"
    for name in sorted(rows, key=str.lower):
        row = rows[name]
        text += f"| {name} | " + " | ".join(f"{row.get(st, 0):,}" for st in statuses) + f" | {sum(row.values()):,} |\n"
    text += "| **All** | " + " | ".join(f"{totals[st]:,}" for st in statuses) + f" | {sum(totals.values()):,} |\n"
    if rows:
        text += "\nA transfer between two accounts counts under each account, but once in All."
    elif not by_account:
        text += "\nAdd by_account=true for a row per account."
    return text

WEB_ONLY_FILTERS = ("keywords", "amount", "include_forecast", "summary")

@mcp.tool(name="list_transactions", title="Find transactions", annotations=READ_ONLY)
async def list_transactions(account_id: str = "", account_name: str = "", tag_name: str = "", start_date: str = "", end_date: str = "", month: str = "", status: str = "", transaction_type: str = "", untagged: bool = False, keywords: str = "", match_type: str = "", amount: str = "", amount_match: str = "", include_forecast: bool = False, limit: str = "", page: str = "1", raw: bool = False, details: bool = False, summary: bool = False, by_account: bool = False) -> str:
    """Find Buxfer transactions. Filters: account_id or account_name; tag_name (full name, e.g. 'Home / Repairs') or untagged=true; start_date and end_date (YYYY-MM-DD) or month (e.g. 'jan 2024'); status (cleared/pending/reconciled); transaction_type (expense/income/transfer/refund/...); keywords, searched in description and memo, with match_type any (default; any word), phrase, exact, starts_with or wildcard (* per word); amount with amount_match =, >, >=, < or <= (on the absolute amount). Each result includes memo, currency, split and attachment flags. Returns up to limit transactions (default 50, max 500) per page; ask for page=2 and on when more match. Buxfer's forecast (future repeats within 30 days) is left out unless include_forecast=true. raw=true returns Buxfer's JSON. summary=true returns counts by status (pending, cleared, reconciled) instead of the list, e.g. how many need reconciling; add by_account=true for a row per account (slower: one request per account). Uses the Buxfer website session (sign_in); without one, falls back to the public API, which has no keyword, amount, forecast or summary options and no memo unless details=true."""
    logger.info("Fetching transactions")
    f = dict(account_id=account_id, account_name=account_name, tag_name=tag_name, start_date=start_date,
             end_date=end_date, month=month, status=status, transaction_type=transaction_type,
             untagged=untagged, keywords=keywords, match_type=match_type, amount=amount,
             amount_match=amount_match, include_forecast=include_forecast, limit=limit, page=page, raw=raw,
             summary=summary, by_account=by_account)

    async def website():
        return await web_transactions(f)

    async def public():
        used = [k for k in WEB_ONLY_FILTERS if f[k]]
        if used:
            return f"🔒 {', '.join(used)} need Buxfer's website. {buxfer_apix.SIGN_IN_MESSAGE}"
        return await public_tx_transactions(account_id, account_name, tag_name, start_date, end_date, month,
                                            status, transaction_type, untagged, page, raw, details)

    return await website_or_public(website, public)

# === WRITES: transactions on the website, public API as the fallback ===

WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)

STATUS_CODES = {"cleared": "0", "pending": "1", "reconciled": "2"}
STATUS_NAMES = {v: k for k, v in STATUS_CODES.items()}
MEMO_MAX = 1000
# Fields the add/edit form must carry, or the write stops (fail closed: the website may have changed).
FORM_FIELDS = ("transType", "description", "amount", "accountId", "fromAccountId", "toAccountId",
               "tagNames", "date", "memo", "url", "status")

def web_date(iso):
    """YYYY-MM-DD -> the form's '15 Jun 2025'; ValueError outside 1980-2999 (Buxfer drops or refuses those)."""
    d = datetime.datetime.strptime(iso.strip(), "%Y-%m-%d").date()
    if not 1980 <= d.year <= 2999:
        raise ValueError(f"Date {iso} is outside what Buxfer keeps (1980 to 2999)")
    return d.strftime("%d %b %Y")

def check_amount(amount):
    try:
        value = float(str(amount).replace(",", ""))
    except ValueError:
        raise ValueError(f"Amount '{amount}' isn't a number") from None
    if value <= 0:
        raise ValueError("Amount must be more than 0 (the type sets the direction)")
    return f"{value:.2f}"

async def check_tags(tags):
    """Comma-separated full tag names -> the same, after checking every tag exists (no accidental new tags)."""
    names = [t.strip() for t in tags.split(",") if t.strip()]
    if not names:
        return ""
    known = {t.get("name", "").lower(): t.get("name") for t in await buxfer_apix.fetch_items("tags")}
    missing = [n for n in names if n.lower() not in known]
    if missing:
        raise ValueError(f"No tag named {', '.join(repr(m) for m in missing)} (see list_tags; give full names such as 'Parent / Child')")
    return ",".join(known[n.lower()] for n in names)

def place_accounts(fields, ttype, account_id, from_id, to_id):
    """Put the account ids where the form expects them for this type."""
    if ttype == "transfer":
        fields["fromAccountId"], fields["toAccountId"] = from_id or account_id or "", to_id or ""
        fields["accountId"] = fields["fromAccountId"] or fields["toAccountId"]
    elif ttype in ("income", "refund"):
        fields["accountId"] = fields["toAccountId"] = account_id
        fields["fromAccountId"] = ""
    else:
        fields["accountId"] = fields["fromAccountId"] = account_id
        fields["toAccountId"] = ""

async def check_policy(ids, public=False, kind="transactions"):
    """write_policy.check with account names looked up, when the policy names accounts."""
    names = {}
    if write_policy.needs_names():
        if public:
            result = await make_buxfer_request("GET", "accounts")
            items = (result.get("response") or {}).get("accounts") or []
        else:
            items = await buxfer_apix.fetch_items("accounts")
        names = {str(i.get("id")): i.get("name") for i in items}
    write_policy.check({str(i): names.get(str(i)) for i in ids}, kind)

def txn_accounts(t):
    """Account ids a website transaction touches."""
    ids = {(t.get(k) or {}).get("id") for k in ("account", "fromAccount", "toAccount")}
    return {i for i in ids if i}

def compare(wanted, got):
    """Lines for each requested field that didn't read back as asked."""
    diffs = []
    for field, want in wanted.items():
        have = got.get(field)
        if field == "amount":
            try:
                same = abs(float(have) - float(want)) < 0.005
            except (TypeError, ValueError):
                same = False
        elif field == "tags":
            same = sorted(x.lower() for x in have or []) == sorted(x.strip().lower() for x in want.split(",") if x.strip())
        else:
            same = str(have or "") == str(want or "")
        if not same:
            diffs.append(f"⚠️ {field}: asked for {want!r}, Buxfer has {have!r}")
    return diffs

def readback(t, url):
    """The fields we compare, from a website transaction (and its edit form's url)."""
    return {"description": t.get("description"), "amount": abs(float(t.get("totalAmount", t.get("amount", 0)) or 0)),
            "date": t.get("date"), "type": t.get("transactionType"), "status": t.get("status"),
            "memo": t.get("memo") or "", "url": url, "tags": t.get("tagNames") or []}

async def read_url(transaction_id):
    _, _, fields = await buxfer_apix.get_form("/transaction/edit", {"id": transaction_id})
    return fields.get("url", "")

async def website_set_transaction(a):
    """Create or change a transaction on the website. a: the tool's arguments."""
    tid = a["transaction_id"]
    wanted = {}
    if a["description"]:
        wanted["description"] = a["description"]
    if a["amount"]:
        wanted["amount"] = check_amount(a["amount"])
    if a["date"]:
        web_date(a["date"])
        wanted["date"] = a["date"]
    if a["transaction_type"]:
        if a["transaction_type"].lower() not in buxfer_apix.TYPE_CODES:
            return f"❌ Error: transaction_type must be one of {', '.join(buxfer_apix.TYPE_CODES)}"
        wanted["type"] = a["transaction_type"].lower()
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
    if a["tags"]:
        wanted["tags"] = await check_tags(a["tags"])

    account_id = a["account_id"]
    if a["account_name"]:
        if tid:
            return "❌ Error: account_name only applies when creating; pass account_id to move a transaction"
        account_id = str(find_by_name(await buxfer_apix.fetch_items("accounts"), a["account_name"], "account"))

    if tid:
        before = await buxfer_apix.fetch_transaction(tid)
        ttype = wanted.get("type") or before.get("transactionType")
        if ttype not in buxfer_apix.TYPE_CODES:
            return f"❌ Error: this server can't edit '{ttype}' transactions yet"
        if before.get("isSplit") or before.get("canEdit") is False:
            return "❌ Error: this transaction is split (or part of a split), which this server can't edit yet"
        new_accounts = {x for x in (account_id, a["from_account_id"], a["to_account_id"]) if x}
        await check_policy(txn_accounts(before) | new_accounts)
        if not wanted and not new_accounts:
            return "❌ Error: Provide at least one field to change"
        token, action, fields = await buxfer_apix.get_form("/transaction/edit", {"id": tid})
        if str(fields.get("parentTid")) != str(tid):
            raise buxfer_apix.BuxferError("Buxfer's edit form is for a different transaction; nothing was changed")
    else:
        ttype = wanted.get("type", "expense")
        if not wanted.get("description"):
            return "❌ Error: Description is required"
        if not wanted.get("amount"):
            return "❌ Error: Amount is required"
        if ttype == "transfer":
            if not (a["from_account_id"] or a["to_account_id"] or account_id):
                return "❌ Error: A transfer needs from_account_id and/or to_account_id"
        elif not account_id or a["from_account_id"] or a["to_account_id"]:
            return "❌ Error: Give account_id or account_name (from_account_id/to_account_id are only for transfers)"
        accounts = {x for x in (account_id, a["from_account_id"], a["to_account_id"]) if x}
        await check_policy(accounts)
        query = {"accountId": a["from_account_id"] or a["to_account_id"] or account_id,
                 "startDate": wanted.get("date") or datetime.date.today().isoformat()}
        query["endDate"] = query["startDate"]
        existing = {t.get("id") for t in (await buxfer_apix.fetch_transactions(query, 200))[0]}
        token, action, fields = await buxfer_apix.get_form(
            "/transaction/add", {"amountType": "paid", "accountId": query["accountId"]})

    missing = [f for f in FORM_FIELDS if f not in fields]
    if missing:
        raise buxfer_apix.BuxferError(f"Buxfer's form is missing {', '.join(missing)}; nothing was changed")
    if "periodUnit" in fields:
        fields["periodUnit"] = "never"  # any other value makes a repeating transaction

    fields["transType"] = str(buxfer_apix.TYPE_CODES[ttype])
    if wanted.get("type") or account_id or a["from_account_id"] or a["to_account_id"]:
        if tid and not (account_id or a["from_account_id"] or a["to_account_id"]):
            account_id = fields.get("accountId") or fields.get("fromAccountId") or fields.get("toAccountId")
        place_accounts(fields, ttype, account_id, a["from_account_id"], a["to_account_id"])
    for field, form_field in (("description", "description"), ("amount", "amount"), ("memo", "memo"),
                              ("url", "url"), ("tags", "tagNames")):
        if field in wanted:
            fields[form_field] = wanted[field]
    if "status" in wanted:
        fields["status"] = STATUS_CODES[wanted["status"]]
    # Always send the full date: the form shows this year's dates without a year
    fields["date"] = web_date(wanted.get("date") or (before.get("date") if tid else datetime.date.today().isoformat()))

    await buxfer_apix.post_form(action, token, fields)

    if tid:
        after = await buxfer_apix.fetch_transaction(tid)
        heading = "✅ Transaction updated (website)"
        status_line = f"Status: {before.get('status')} → {after.get('status')}"
    else:
        found, _ = await buxfer_apix.fetch_transactions(query, 200)
        new = [t for t in found if t.get("id") not in existing
               and t.get("description") == wanted["description"]]
        if len(new) != 1:
            return ("⚠️ Buxfer accepted the new transaction, but it couldn't be found to check it "
                    f"({len(new)} matches). Look in {query['startDate']} for '{wanted['description']}'.")
        after = await buxfer_apix.fetch_transaction(new[0]["id"])
        heading = "✅ Transaction added (website)"
        status_line = ""
    url = await read_url(after.get("id")) if ("url" in wanted or not tid) else None
    got = readback(after, url)
    diffs = compare(wanted, got)
    text = f"{heading}\n\n{format_transaction(web_txn(after), after)}"
    if status_line:
        text += f"\n  {status_line}"
    if url:
        text += f"\n  URL: {url}"
    if diffs:
        text += "\n\n" + "\n".join(diffs)
    return text

@mcp.tool(name="save_transaction", title="Add or edit a transaction", annotations=WRITE)
async def save_transaction(transaction_id: str = "", description: str = "", amount: str = "", account_id: str = "", account_name: str = "", date: str = "", tags: str = "", transaction_type: str = "", status: str = "", memo: str = "", url: str = "", from_account_id: str = "", to_account_id: str = "") -> str:
    """Create or change a Buxfer transaction; transaction_id decides. With transaction_id, only the fields you pass change (account_name isn't accepted there; use account_id). Without it, a new transaction is made: description, amount (more than 0) and account_id or account_name are required; transaction_type is expense (default), income, refund or transfer; status is cleared (default), pending or reconciled. tags: comma-separated full names of existing tags (e.g. 'Home / Repairs'). memo (up to 1,000 characters) and url hold notes and links. Date is YYYY-MM-DD. For a transfer pass from_account_id and/or to_account_id. The answer shows the saved transaction as Buxfer reads it back, the status before and after, and any field that didn't save as asked. Only works when the server's config allows writes to that account."""
    logger.info(f"Setting transaction: {transaction_id or description}")
    a = dict(transaction_id=transaction_id, description=description, amount=amount, account_id=account_id,
             account_name=account_name, date=date, tags=tags, transaction_type=transaction_type,
             status=status, memo=memo, url=url, from_account_id=from_account_id, to_account_id=to_account_id)
    try:
        if credentials.get_session():
            try:
                return with_source(await website_set_transaction(a), "website")
            except buxfer_apix.SessionError as e:
                if not credentials.get_token():
                    return f"🔒 {e}"
                note = FALLBACK_NOTE
        elif credentials.get_token():
            note = ""
        else:
            return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
        # Public API fallback: fewer fields
        if memo or url or status.lower() == "reconciled":
            return f"🔒 memo, url and reconciled status need Buxfer's website. {buxfer_apix.SIGN_IN_MESSAGE}"
        accounts = {x for x in (account_id, from_account_id, to_account_id) if x}
        if transaction_id:
            accounts |= {"unknown"}  # the public API can't say which account it's in
        await check_policy(accounts, public=True)
        if account_name and not write_policy.is_allowed("", account_name):
            raise write_policy.PolicyError(
                f"Writes to account '{account_name}' aren't allowed: not in BUXFER_WRITE_ACCOUNTS ({write_policy.HOW_TO}).")
        return with_source(note + await public_set_transaction(
            transaction_id, description, amount, account_id, account_name, date, tags, transaction_type,
            status, from_account_id, to_account_id), "public API")
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, buxfer_apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error setting transaction: {e}")
        return f"❌ Error: {str(e)}"

# === DELETE: transactions on the website ===

DELETE_MAX = BULK_MAX = 50     # per call
WRITE_DELAY = 1.0 / 2   # 0.5 s between write requests (2 a second, one at a time): a respectful Buxfer client

class ConfirmDelete(BaseModel):
    confirm: bool = Field(description="Delete these transactions? Buxfer can restore them for 45 days.")

class ConfirmChange(BaseModel):
    confirm: bool = Field(description="Change these transactions?")

def parse_ids(text):
    ids = [i.strip() for i in str(text).split(",") if i.strip()]
    bad = [i for i in ids if not i.isdigit()]
    if bad:
        raise ValueError(f"'{bad[0]}' isn't a transaction id (a number from list_transactions)")
    return list(dict.fromkeys(ids))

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
            await asyncio.sleep(buxfer_apix.PAGE_DELAY)
        try:
            t = await buxfer_apix.fetch_transaction(tid)
        except buxfer_apix.SessionError:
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
            await asyncio.sleep(WRITE_DELAY)
        try:
            token, action, fields = await buxfer_apix.get_form("/transaction/delete", {"id": tid})
            if str(fields.get("id")) != tid or str(fields.get("tid", tid)) != tid:
                raise buxfer_apix.BuxferError("Buxfer's delete form is for a different transaction; it wasn't deleted")
            await buxfer_apix.post_form(action, token, fields)
            await asyncio.sleep(WRITE_DELAY)
            try:
                await buxfer_apix.get_form("/transaction/edit", {"id": tid})
                raise buxfer_apix.BuxferError("Buxfer still shows it after the delete")
            except buxfer_apix.BuxferError as e:
                if "deleted" not in str(e).lower():
                    raise
            deleted.append(lines[n])
        except buxfer_apix.BuxferError as e:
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
            return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
        return with_source(await website_delete_transactions(ids, ctx), "website")
    except buxfer_apix.SessionError as e:
        return f"🔒 {e}"
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, buxfer_apix.BuxferError) as e:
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
            await asyncio.sleep(buxfer_apix.PAGE_DELAY)
        try:
            t = await buxfer_apix.fetch_transaction(tid)
        except buxfer_apix.SessionError:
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

    token, _, _ = await buxfer_apix.get_form("/transaction/edit", {"id": ids[0]})
    tids = ",".join(ids)
    token, action, fields = await buxfer_apix.post_for_form("/w/transaction/bulk/action", token, {
        "select-all": "off", "isReconcileMode": "false", "hasSelectedAllInView": "false",
        "bulkSelectedTids": tids, "numTotalTransactions": str(len(ids)), "target": "bulk-edit",  # Buxfer errors when blank
        "filterParams": json.dumps({"amountType": "paid"}), "actionName": "edit"})
    missing = [f for f in BULK_FIELDS if f not in fields]
    if missing:
        raise buxfer_apix.BuxferError(f"Buxfer's bulk-edit form is missing {', '.join(missing)}; nothing was changed")
    if fields["bulkSelectedTids"] != tids or fields["actionName"] != "edit":
        raise buxfer_apix.BuxferError("Buxfer's bulk-edit form is for other transactions; nothing was changed")
    fields = {k: v for k, v in fields.items() if k}
    for field in ("description", "amount", "memo", "url"):
        if field in wanted:
            fields[field] = wanted[field]
    if "date" in wanted:
        fields["date"] = web_date(wanted["date"])
    if "status" in wanted:
        fields["status"] = STATUS_CODES[wanted["status"]]
    fields["tagsToAdd"], fields["tagsToRemove"] = add, remove
    await buxfer_apix.post_form(action, token, fields)

    out, bad = [], 0
    for n, t in enumerate(found):
        await asyncio.sleep(buxfer_apix.PAGE_DELAY)
        after = await buxfer_apix.fetch_transaction(str(t.get("id")))
        url = await read_url(after.get("id")) if "url" in wanted else None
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
            return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
        return with_source(await website_bulk_edit(ids, a, ctx), "website")
    except buxfer_apix.SessionError as e:
        return f"🔒 {e}"
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, buxfer_apix.BuxferError) as e:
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
    token, action, fields = await buxfer_apix.get_form("/transaction/split", {"tid": tid})
    piece_ids = {str(r[4]) for r in split_rows(fields)}
    if action != "/w/transaction/split" or str(tid) not in {str(fields.get("tid"))} | piece_ids:
        raise buxfer_apix.BuxferError("Buxfer's split form is for a different transaction; nothing was changed")
    for f in ("transaction-type", "transaction-amount", "description", "date-0", "transaction-0-amount",
              "transaction-0-type", "desc-0", "tags-0"):
        if f not in fields:
            raise buxfer_apix.BuxferError(f"Buxfer's split form is missing {f}; nothing was changed")
    return token, action, fields

async def split_accounts(fields):
    """Accounts of the transaction in a split form. A split transaction can't be read on /apix/transaction,
    but its pieces can, and they share its account."""
    try:
        return txn_accounts(await buxfer_apix.fetch_transaction(str(fields["tid"])))
    except buxfer_apix.SessionError:
        raise
    except ValueError:
        ids = set()
        for row in split_rows(fields):
            if row[4]:
                await asyncio.sleep(buxfer_apix.PAGE_DELAY)
                ids |= txn_accounts(await buxfer_apix.fetch_transaction(str(row[4])))
        if not ids:
            raise buxfer_apix.BuxferError("Couldn't tell which account this split transaction is in, so nothing was changed")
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
        await asyncio.sleep(WRITE_DELAY)
        try:
            token, action, fields = await get_split_form(top)
        except buxfer_apix.BuxferError as e:
            raise buxfer_apix.BuxferError(f"The old split was removed, so the transaction is whole again, but splitting it again failed: {e}")
        if split_rows(fields):
            raise buxfer_apix.BuxferError("Buxfer still shows the old pieces after removing the split; nothing more was changed")
        note = ("\n\nℹ️ Buxfer can't drop single pieces, so the old split was removed and made again: "
                "the pieces have new ids" + (", and start as cleared." if statuses - {"0"} else "."))
    # Row N with a parentTid-N changes that existing piece; its status-N is kept
    for i in range(SPLIT_ROWS):
        fields[f"transaction-{i}-amount"] = fields[f"desc-{i}"] = fields[f"tags-{i}"] = ""
        fields[f"transaction-{i}-type"] = top_type
    for i, (code, amount, desc, tags) in enumerate(rows):
        fields[f"transaction-{i}-type"], fields[f"transaction-{i}-amount"] = code, amount
        fields[f"desc-{i}"], fields[f"tags-{i}"] = desc, tags
    await buxfer_apix.post_form(action, token, fields)

    await asyncio.sleep(WRITE_DELAY)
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
            return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
        return with_source(await website_set_split(tid[0], pieces), "website")
    except buxfer_apix.SessionError as e:
        return f"🔒 {e}"
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, buxfer_apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error splitting transaction: {e}")
        return f"❌ Error: {str(e)}"

async def remove_split(tid):
    token, action, form = await buxfer_apix.get_form("/split/remove", {"tid": tid})
    if action != "/w/split/remove" or str(form.get("tid")) != str(tid):
        raise buxfer_apix.BuxferError("Buxfer's remove-splits form is for a different transaction; nothing was changed")
    await buxfer_apix.post_form(action, token, form)

async def website_delete_split(tid):
    _, _, fields = await get_split_form(tid)
    tid = str(fields["tid"])
    before = split_rows(fields)
    if not before:
        return "ℹ️ This transaction isn't split, so nothing was changed."
    await check_policy(await split_accounts(fields))
    await remove_split(tid)
    await asyncio.sleep(WRITE_DELAY)
    try:
        after = await buxfer_apix.fetch_transaction(tid)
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
            return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
        return with_source(await website_delete_split(tid[0]), "website")
    except buxfer_apix.SessionError as e:
        return f"🔒 {e}"
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, buxfer_apix.BuxferError) as e:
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
    return f" (date-format control, raw: {buxfer_apix._redact(snippet, 1200)!r})"


def csv_map_lines(fields):
    cols = sorted((int(k[6:]), v) for k, v in fields.items() if k.startswith("field-") and k[6:].isdigit())
    return [f"column {n + 1}: {CSV_NAMES.get(str(v), v) or '(not set)'}" for n, v in cols]

async def website_upload(account_id, account_name, upload_type, file_path, content, file_name, csv_columns, date_format):
    if account_name:
        if account_id:
            raise ValueError("Give account_id or account_name, not both")
        account_id = str(find_by_name(await buxfer_apix.fetch_items("accounts"), account_name, "account"))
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

    before = await buxfer_apix.fetch_total({"accountId": account_id})
    upload_id = await buxfer_apix.upload_file(name, data)
    await asyncio.sleep(WRITE_DELAY)
    token, action, fields = await buxfer_apix.get_form("/upload", {"accountId": account_id})
    if action != "/w/upload" or "uploadId" in fields and fields["uploadId"]:
        raise buxfer_apix.BuxferError("Buxfer's upload dialog wasn't as expected; nothing was imported")
    if str(fields.get("accountId")) != str(account_id):
        raise buxfer_apix.BuxferError("Buxfer's upload dialog is for another account; nothing was imported")
    fields = {k: v for k, v in fields.items() if k}
    fields.pop("shouldCreateReminder", None)  # never make repeating transactions from a statement
    if is_csv:
        # A saved map makes Buxfer skip the column map and can import nothing; always see it
        fields.pop("shouldUsePreviousFieldMap", None)
    fields.update({"accountId": str(account_id), "uploadType": kind, "uploadId": upload_id})
    try:
        body = await buxfer_apix.post_form_body(action, token, fields)
    except buxfer_apix.BuxferError as e:
        raise buxfer_apix.BuxferError(f"the file was staged, but Buxfer refused the Upload dialog: {e}") from None
    map_action, mapping = buxfer_apix.parse_form(body.get("html"))
    if is_csv and not any(k.startswith("field-") for k in mapping):
        # Buxfer didn't ask for a column map; say what it answered so the flow can be fixed
        script = buxfer_apix._redact(str(body.get("script") or ""))[:300]
        logger.info("CSV upload: no column map in Buxfer's reply")
        form_path = (map_action or "none").split("?")[0]  # the query holds an auth token: never show it
        csv_note = (f"\nℹ️ Buxfer didn't ask for a CSV column map. Its reply: form {form_path} "
                    f"with fields {', '.join(sorted(k for k in mapping if k and k != '__authToken')) or 'none'}"
                    + (f"; script {script!r}" if script else "") + ".")
    else:
        csv_note = ""
    if any(k.startswith("field-") for k in mapping):
        # CSV: Buxfer asks how to read the columns
        formats = buxfer_apix.parse_form_options(body.get("html")).get("dateFormat", [])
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
        await asyncio.sleep(WRITE_DELAY)
        body = await buxfer_apix.post_form_body(action, body.get("authToken") or token, mapping)
    await asyncio.sleep(WRITE_DELAY)
    after = await buxfer_apix.fetch_total({"accountId": account_id})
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
            return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
        return with_source(await website_upload(account_id, account_name, upload_type, file_path, content,
                                                file_name, csv_columns, date_format), "website")
    except buxfer_apix.SessionError as e:
        return f"🔒 {e}"
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, buxfer_apix.BuxferError) as e:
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
        rules = await buxfer_apix.fetch_rules()
    except buxfer_apix.SessionError as e:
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

# === TAGS: create, rename/move, delete (website) ===

TAG_PART_MAX = 100

def tag_path(name):
    """A full tag name, tidied ('A/ B' -> 'A / B'), after checking what Buxfer accepts."""
    parts = [p.strip() for p in str(name).split("/")]
    if not name or not all(parts):
        raise ValueError(f"{name!r} isn't a tag name (give the full name, e.g. 'Parent / Child')")
    for p in parts:
        if "," in p or '"' in p:
            raise ValueError(f"Tag names can't hold a comma or a double quote: {p!r}")
        if len(p) > TAG_PART_MAX:
            raise ValueError(f"Each part of a tag name is at most {TAG_PART_MAX} characters: {p[:20]!r}...")
    return " / ".join(parts)

def split_tag(path):
    """'A / B / C' -> ('A / B', 'C')."""
    head, _, last = path.rpartition(" / ")
    return head, last

async def tags_by_name():
    tags = await buxfer_apix.fetch_items("tags")
    return {str(t.get("name", "")).lower(): t for t in tags}, tags

def find_tag(by_name, tags, ref):
    """A tag by id or full name."""
    ref = str(ref).strip()
    if ref.isdigit():
        for t in tags:
            if str(t.get("id")) == ref:
                return t
        raise ValueError(f"No tag with id {ref} (see list_tags)")
    t = by_name.get(tag_path(ref).lower())
    if not t:
        raise ValueError(f"No tag named {ref!r} (see list_tags; give the full name)")
    return t

async def website_save_tag(name, tag_id, new_name):
    by_name, tags = await tags_by_name()
    if tag_id or new_name:
        tag = find_tag(by_name, tags, tag_id or name)
        old = tag.get("name")
        new = tag_path(new_name or name if tag_id else new_name)
        write_policy.check_tags([old, new])
        if new.lower() == str(old).lower():
            return f"ℹ️ Tag '{old}' already has that name; nothing changed."
        if new.lower() in by_name:
            raise ValueError(f"There's already a tag named '{by_name[new.lower()].get('name')}'")
        parent, last = split_tag(new)
        if parent and parent.lower() not in by_name:
            raise ValueError(f"No parent tag named '{parent}': create it first")
        token, action, fields = await buxfer_apix.get_form("/tag/edit", {"id": tag.get("id")})
        if str(fields.get("id")) != str(tag.get("id")):
            raise buxfer_apix.BuxferError("Buxfer's edit form is for a different tag; nothing was changed")
        fields.update({"newName": last, "parentTagName": by_name[parent.lower()].get("name") if parent else ""})
        await buxfer_apix.post_form(action, token, fields)
        await asyncio.sleep(WRITE_DELAY)
        by_name, _ = await tags_by_name()
        got = by_name.get(new.lower())
        if not got or str(got.get("id")) != str(tag.get("id")):
            raise buxfer_apix.BuxferError(f"Buxfer accepted the change, but no tag '{new}' with id {tag.get('id')} reads back")
        return f"✅ Renamed tag '{old}' to '{got.get('name')}' (ID {got.get('id')}). Its transactions, rules and budgets follow it."
    path = tag_path(name)
    write_policy.check_tags([path])
    if path.lower() in by_name:
        t = by_name[path.lower()]
        return f"ℹ️ Tag '{t.get('name')}' already exists (ID {t.get('id')}); nothing changed."
    parent, last = split_tag(path)
    if parent and parent.lower() not in by_name:
        raise ValueError(f"No parent tag named '{parent}': create it first")
    token, action, fields = await buxfer_apix.get_form("/tag/add")
    fields.update({"name": last, "parentTagName": by_name[parent.lower()].get("name") if parent else ""})
    await buxfer_apix.post_form(action, token, fields)
    await asyncio.sleep(WRITE_DELAY)
    by_name, _ = await tags_by_name()
    got = by_name.get(path.lower())
    if not got:
        raise buxfer_apix.BuxferError(f"Buxfer accepted the new tag, but '{path}' doesn't read back")
    return f"✅ Created tag '{got.get('name')}' (ID {got.get('id')})."

@mcp.tool(name="save_tag", title="Add or rename a tag", annotations=WRITE)
async def save_tag(name: str = "", tag_id: str = "", new_name: str = "") -> str:
    """Create a Buxfer tag, or rename or move one. To create: name is the full new name, e.g. 'Home / Garden' (the parent must exist). To rename or move: give the tag (tag_id, or its full name as name) and new_name, its full new name; its transactions, rules and budgets keep it. A comma, a double quote or an empty part is refused, and ' / ' always means nesting. Only works when the server's config allows writes to the tag (BUXFER_WRITE_TAGS); needs the Buxfer website session (sign_in)."""
    logger.info("Saving a tag")
    try:
        if not (name or tag_id):
            return "❌ Error: Give name (to create, or the tag to rename) or tag_id"
        if not credentials.get_session():
            return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
        return with_source(await website_save_tag(name, tag_id, new_name), "website")
    except (buxfer_apix.SessionError, write_policy.PolicyError) as e:
        return f"🔒 {e}"
    except (ValueError, buxfer_apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error saving a tag: {e}")
        return f"❌ Error: {str(e)}"

class ConfirmGo(BaseModel):
    confirm: bool = Field(description="Go ahead? This can't be undone.")

async def confirm_items(ctx, heading, lines):
    """confirm_bulk for things other than transactions. Returns (go_ahead, note)."""
    session = ctx.request_context.session if ctx else None
    if not session or not session.check_client_capability(ClientCapabilities(elicitation=ElicitationCapability())):
        return True, ("ℹ️ This app can't show a confirmation dialog (MCP elicitation), so this relied on "
                      "its tool approval alone.\n\n")
    result = await ctx.elicit(heading + "\n" + "\n".join(lines), ConfirmGo)
    return result.action == "accept" and result.data.confirm, ""

def split_refs(text):
    return list(dict.fromkeys(r.strip() for r in str(text).split(",") if r.strip()))

async def website_delete_tags(refs, ctx):
    by_name, tags = await tags_by_name()
    found = [find_tag(by_name, tags, r) for r in refs]
    write_policy.check_tags([t.get("name") for t in found])
    ids = {str(t.get("id")) for t in found}
    parents = [t for t in found if any(str(c.get("parentId")) == str(t.get("id")) and str(c.get("id")) not in ids for c in tags)]
    if parents:
        raise ValueError(f"Tag '{parents[0].get('name')}' has tags under it: delete or move them first")
    lines = [f"• {t.get('name')} (ID {t.get('id')})" for t in found]
    note = ""
    if len(found) > 1:
        go, note = await confirm_items(ctx, f"Delete these {len(found)} Buxfer tags? Their transactions lose them and their budgets are deleted.", lines)
        if not go:
            return "🛑 Not confirmed, so nothing was deleted."
    # children before parents
    found.sort(key=lambda t: -str(t.get("name", "")).count(" / "))
    deleted = []
    for n, t in enumerate(found):
        if n:
            await asyncio.sleep(WRITE_DELAY)
        token, action, fields = await buxfer_apix.get_form("/tag/delete", {"id": t.get("id")})
        if str(fields.get("id")) != str(t.get("id")):
            raise buxfer_apix.BuxferError(f"Buxfer's delete form is for a different tag; stopped before '{t.get('name')}'"
                                          + (f" (deleted: {', '.join(deleted)})" if deleted else ""))
        await buxfer_apix.post_form(action, token, fields)
        deleted.append(str(t.get("name")))
    await asyncio.sleep(WRITE_DELAY)
    _, after = await tags_by_name()
    left = [t.get("name") for t in after if str(t.get("id")) in ids]
    if left:
        raise buxfer_apix.BuxferError(f"Buxfer still shows {', '.join(repr(l) for l in left)} after the delete")
    return (note + f"🗑️ Deleted {len(deleted)} tag{'s' if len(deleted) != 1 else ''} (this can't be undone; "
            "their transactions lost them and their budgets were deleted):\n" + "\n".join(lines))

@mcp.tool(name="delete_tags", title="Delete tags", annotations=WRITE)
async def delete_tags(tags: str, ctx: Context = None) -> str:
    """Delete Buxfer tags, by id or full name (comma-separated, up to 50). Can't be undone: Buxfer removes the tag from every transaction and deletes its budgets. A tag with tags under it is refused unless they're deleted in the same call. Deleting more than one asks the person to confirm in the app's own dialog where the app supports it. Only works when the server's config allows writes to the tags (BUXFER_WRITE_TAGS); needs the Buxfer website session (sign_in)."""
    logger.info("Deleting tags")
    try:
        refs = split_refs(tags)
        if not refs:
            return "❌ Error: Give at least one tag"
        if len(refs) > DELETE_MAX:
            return f"❌ Error: At most {DELETE_MAX} tags per call"
        if not credentials.get_session():
            return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
        return with_source(await website_delete_tags(refs, ctx), "website")
    except (buxfer_apix.SessionError, write_policy.PolicyError) as e:
        return f"🔒 {e}"
    except (ValueError, buxfer_apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error deleting tags: {e}")
        return f"❌ Error: {str(e)}"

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
    accounts = await buxfer_apix.fetch_items("accounts")
    before = await buxfer_apix.fetch_rules()
    old = None
    if rule_id:
        old = next((r for r in before if str(r.get("id")) == str(rule_id)), None)
        if not old:
            raise ValueError(f"No rule with id {rule_id} (see list_rules)")
        await check_rule_policy(*rule_scope(old))
        token, action, fields, html = await buxfer_apix.get_form_page("/rule/edit", {"id": rule_id})
        if str(fields.get("id")) != str(rule_id):
            raise buxfer_apix.BuxferError("Buxfer's edit form is for a different rule; nothing was changed")
    else:
        token, action, fields, html = await buxfer_apix.get_form_page("/rule/add")
    options = buxfer_apix.parse_form_options(html)
    new, account_ids, tag_names = await rule_fields(filters, actions, options, accounts)
    await check_rule_policy(account_ids, tag_names)
    # start from the form, without its filter and action rows
    fields = {k: v for k, v in fields.items()
              if k and not re.match(r"(filter|action|matchType|value)-", k) and k != "applyRule"}
    fields.update(new)
    if apply_to_past:
        fields["applyRule"] = "on"
    await buxfer_apix.post_form(action, token, fields)
    await asyncio.sleep(WRITE_DELAY)
    after = await buxfer_apix.fetch_rules()
    if rule_id:
        got = next((r for r in after if str(r.get("id")) == str(rule_id)), None)
    else:
        known = {str(r.get("id")) for r in before}
        fresh = [r for r in after if str(r.get("id")) not in known]
        got = fresh[0] if len(fresh) == 1 else None
    if not got:
        raise buxfer_apix.BuxferError("Buxfer accepted the rule, but it doesn't read back as expected; check list_rules")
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
            return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
        if rule_id and not str(rule_id).strip().isdigit():
            return "❌ Error: rule_id is a number from list_rules"
        return with_source(await website_save_rule(str(rule_id).strip(), filters, actions, apply_to_past), "website")
    except (buxfer_apix.SessionError, write_policy.PolicyError) as e:
        return f"🔒 {e}"
    except (ValueError, buxfer_apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error saving a rule: {e}")
        return f"❌ Error: {str(e)}"

async def website_delete_rules(ids, ctx):
    rules = {str(r.get("id")): r for r in await buxfer_apix.fetch_rules()}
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
            await asyncio.sleep(WRITE_DELAY)
        token, action, fields = await buxfer_apix.get_form("/rule/delete", {"id": i})
        if str(fields.get("id")) != i or "all" in str(action).lower():
            raise buxfer_apix.BuxferError(f"Buxfer's delete form isn't for rule {i}; stopped")
        await buxfer_apix.post_form(action, token, fields)
    await asyncio.sleep(WRITE_DELAY)
    left = [r for r in await buxfer_apix.fetch_rules() if str(r.get("id")) in ids]
    if left:
        raise buxfer_apix.BuxferError(f"Buxfer still shows rule {', '.join(str(r.get('id')) for r in left)} after the delete")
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
            return f"🔒 {buxfer_apix.SIGN_IN_MESSAGE}"
        return with_source(await website_delete_rules(ids, ctx), "website")
    except (buxfer_apix.SessionError, write_policy.PolicyError) as e:
        return f"🔒 {e}"
    except (ValueError, buxfer_apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error deleting rules: {e}")
        return f"❌ Error: {str(e)}"

async def run_login_script():
    """Run buxfer_login.py in its own process; returns (ok, message)."""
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

# Signs in: changes only the local keyring, never Buxfer data.
SIGN_IN = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True)

@mcp.tool(name="sign_in", title="Sign in to Buxfer", annotations=SIGN_IN)
async def sign_in(clear: bool = False) -> str:
    """Sign in to Buxfer's website so the rules and transaction-detail tools work. Opens a browser window on the person's computer at Buxfer's login page; the person signs in there themselves (Claude never sees the password), and the session is saved in the OS keyring. Takes up to 5 minutes while waiting for the person. With clear=true, removes the saved session instead. Also checks the API token used by the other tools and reports whether it works."""
    if clear:
        credentials.clear_session()
        return "✅ Buxfer website session removed from the keyring."

    session_text = None
    if credentials.get_session():
        try:
            await buxfer_apix.session_user()
            session_text = "✅ Already signed in to Buxfer's website."
        except buxfer_apix.SessionError:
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
        await make_buxfer_request("GET", "tags")
    except Exception:
        return f"⚠️ The Buxfer API token was refused or couldn't be checked ({TOKEN_HELP})."
    if source == "keyring":
        return "✅ API token OK (from the OS keyring)."
    return f"✅ API token OK, but it's in the Claude config as plain text ({TOKEN_HELP})."

# === SERVER STARTUP ===
if __name__ == "__main__":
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
