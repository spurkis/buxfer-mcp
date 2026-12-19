"""Read-only client for Buxfer's website API (/apix). See docs/website-api.md.

Undocumented and subject to change: everything here is isolated so a Buxfer
change only breaks the tools that use it.
"""
import asyncio

import httpx

import credentials
from version import USER_AGENT

APIX_BASE = "https://www.buxfer.com/apix"

SIGN_IN_MESSAGE = (
    "Not signed in to Buxfer's website. "
    "Ask Claude to sign in with txSetSession."
)

PAGE_SIZE = 10      # /apix/transactions returns 10 per page, whatever is asked
PAGE_DELAY = 0.5    # seconds between transaction pages: a respectful client, not a burst of requests

# transactionType codes the website's filters and forms use
TYPE_CODES = {"expense": 3, "income": 4, "transfer": 6, "refund": 9}


class SessionError(Exception):
    """No website session, or it has expired."""


async def apix_get(path, params=None):
    cookie = credentials.get_session()
    if not cookie:
        raise SessionError(SIGN_IN_MESSAGE)
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            r = await client.get(
                f"{APIX_BASE}/{path}",
                params=params or {},
                headers={"cookie": cookie, "accept": "application/json", "user-agent": USER_AGENT},
            )
    except httpx.HTTPError as e:
        # Never echo the request: headers carry the session.
        raise ValueError(f"HTTP error ({type(e).__name__}) calling Buxfer /apix/{path}") from None

    if r.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise SessionError("Buxfer website session has expired. " + SIGN_IN_MESSAGE)
    if "json" not in r.headers.get("content-type", ""):
        raise SessionError("Buxfer returned a web page instead of data; the session has probably expired. " + SIGN_IN_MESSAGE)
    try:
        data = r.json()
    except ValueError:
        raise ValueError(f"Buxfer /apix/{path} returned invalid JSON") from None
    err = data.get("error") if isinstance(data, dict) else None
    if r.status_code >= 400 or err:
        msg = err.get("message", "") if isinstance(err, dict) else str(err or "")
        if any(w in msg.lower() for w in ("access denied", "log in", "login", "session")):
            raise SessionError("Buxfer refused the website session. " + SIGN_IN_MESSAGE)
        raise ValueError(f"Buxfer /apix/{path} returned an error (HTTP {r.status_code}): {msg}".strip())
    return data


async def session_user():
    """Return the signed-in user's id, or raise SessionError."""
    data = await apix_get("session")
    if not data.get("id"):
        raise SessionError(SIGN_IN_MESSAGE)
    return data.get("id")


async def fetch_rules(max_pages=20):
    items, nav = [], 1
    for _ in range(max_pages):
        page = await apix_get("rules", {"navStart": nav})
        batch = page.get("items", [])
        if not batch:
            break
        items.extend(batch)
        nav += len(batch)
        try:
            if len(items) >= int(page.get("numTotalItems", 0)):
                break
        except (TypeError, ValueError):
            break
    return items


async def fetch_transaction(transaction_id):
    return await apix_get("transaction", {"id": transaction_id})


async def fetch_items(path, params=None):
    """A list that the website returns whole in one page (accounts, tags, reminders)."""
    data = await apix_get(path, {"navStart": 1, **(params or {})})
    return data.get("items", []) or []


async def fetch_budgets():
    """The current period's budgets: (budgetedItems, otherItems)."""
    data = await apix_get("budgets")
    return data.get("budgetedItems", []) or [], data.get("otherItems", []) or []


async def fetch_transactions(params, limit, start=1):
    """Up to limit transactions from navStart=start, 10 per request, one request at a time.

    Returns (items, more): more is True when Buxfer may have further matches.
    The website gives no overall total."""
    items, nav = [], start
    while True:
        page = await apix_get("transactions", {**params, "navStart": nav})
        batch = page.get("items", []) or []
        items.extend(batch)
        if len(batch) < PAGE_SIZE:
            return items[:limit], len(items) > limit
        if len(items) >= limit:
            return items[:limit], True
        nav += len(batch)
        await asyncio.sleep(PAGE_DELAY)
