"""Buxfer's public API (/api, with the API token): the fallback for reads, and for
save_transaction, when there is no website session.

Code that started from upstream (brianliston/buxfer, itself from
vic7ord1st/Buxfer-MCP-Server) is kept together in this module, apart from the
rest of the server.
"""
import asyncio
import json

import httpx

from . import credentials
from .app import logger
from .formatting import MAX_DISPLAY, fmt_amount, format_detail, format_raw_transactions, format_txn_account, signed_amount
from .version import USER_AGENT
from .website import fetch_details

BUXFER_API_BASE = "https://www.buxfer.com/api"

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
    
    # Without a clear answer to a write, it may have been saved
    unsure = ("; it may have been saved, so check in Buxfer before sending it again (a list by date can leave out future transactions)" if method.upper() == "POST" else "")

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
        maybe = unsure if e.response.status_code >= 500 else ""
        raise ValueError(f"Buxfer API returned HTTP {e.response.status_code} for endpoint '{endpoint}'{maybe}") from None
    except httpx.HTTPError as e:
        raise ValueError(f"HTTP error ({type(e).__name__}) calling Buxfer endpoint '{endpoint}'{unsure}") from None
    except json.JSONDecodeError:
        raise ValueError(f"Buxfer endpoint '{endpoint}' returned invalid JSON{unsure}") from None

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
