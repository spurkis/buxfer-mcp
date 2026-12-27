"""Client for Buxfer's website: its API (/apix), and the requests that every page and form goes through. What is particular
to one page is in pages/, and reading a form is in forms.py. See docs/website-api.md.

Undocumented and subject to change: everything here is isolated so a Buxfer
change only breaks the tools that use it.
"""
import contextlib
import datetime
import re

import httpx

from . import audit, credentials, forms, pacing, write_policy
from .formatting import Problem, explain
from .version import USER_AGENT

SITE = "https://www.buxfer.com"
APIX_BASE = f"{SITE}/apix"

SIGN_IN_MESSAGE = (
    "Not signed in to Buxfer's website. "
    "Ask Claude to sign in with sign_in."
)

PAGE_SIZE = 10      # /apix/transactions returns 10 on its first page, whatever is asked, and up to 50 on a later one

# transactionType codes the website's filters and forms use
TYPE_CODES = {"expense": 3, "income": 4, "transfer": 6, "refund": 9}


class SessionError(Exception):
    """No website session, or it has expired."""
    rows = ()  # the text is all ours: see formatting.explain


class BuxferError(Problem):
    """Buxfer refused a write, or answered in a way we don't recognise (fail closed)."""


class RefusedError(BuxferError):
    """Buxfer understood a read and answered with an error of its own, as it does for a record it doesn't have. A
    timeout, a server that is down or an unreadable answer is never one: they say nothing about the record."""


SERVER_PROBLEM = "Buxfer's own server had a problem"


def _error_message(response):
    """The message in an error of /apix, or "" when there is none that can be read."""
    try:
        return str(response.json()["error"]["message"] or "")
    except (ValueError, KeyError, TypeError):
        return ""


def asks_to_sign_in(message):
    return "log in" in message.lower() or "login" in message.lower()


def session_cookie():
    """The website session, for a request's cookie header. SessionError without one."""
    cookie = credentials.get_session()
    if not cookie:
        raise SessionError(SIGN_IN_MESSAGE)
    return cookie


@contextlib.asynccontextmanager
async def connect(doing, timeout=30.0):
    """An HTTP client for Buxfer's website. It doesn't follow redirects, which lead to the sign-in page: see
    check_signed_in. doing: what a network error says we were doing. It never echoes the request, whose headers carry
    the session."""
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            yield client
    except httpx.HTTPError as e:
        error = Problem(f"HTTP error ({type(e).__name__}) {doing}")
        error.no_reply = isinstance(e, httpx.ReadTimeout)  # sent, as far as we can tell, and still waiting
        raise error from None


def check_signed_in(response, nothing=""):
    """Raise SessionError when Buxfer sends the request to its sign-in page. nothing: words on what wasn't done."""
    if response.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise SessionError(f"Buxfer website session has expired. {nothing}{SIGN_IN_MESSAGE}")


async def apix_get(path, params=None):
    cookie = session_cookie()
    async with connect(f"calling Buxfer /apix/{path}") as client:
        r = await pacing.read(lambda: client.get(
            f"{APIX_BASE}/{path}",
            params=params or {},
            headers={"cookie": cookie, "accept": "application/json", "user-agent": USER_AGENT},
        ))
    check_signed_in(r)
    if r.status_code >= 500:  # before the words of its message: they may name a session or a login
        raise BuxferError(f"{SERVER_PROBLEM} (HTTP {r.status_code} for /apix/{path}). This says nothing about the sign-in "
                          "or the record. Try again later", says=_error_message(r))
    if "json" not in r.headers.get("content-type", ""):
        raise SessionError("Buxfer returned a web page instead of data; the session has probably expired. " + SIGN_IN_MESSAGE)
    try:
        data = r.json()
    except ValueError:
        raise Problem(f"Buxfer /apix/{path} returned invalid JSON") from None
    err = data.get("error") if isinstance(data, dict) else None
    if r.status_code >= 400 or err:
        msg = err.get("message", "") if isinstance(err, dict) else str(err or "")
        if any(w in msg.lower() for w in ("access denied", "log in", "login", "session")):
            raise SessionError("Buxfer refused the website session. " + SIGN_IN_MESSAGE)
        raise RefusedError(f"Buxfer /apix/{path} returned an error (HTTP {r.status_code})", says=msg)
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


async def fetch_page_strictly(path, params):
    """One page's items, for a check that must not take an answer we don't know for an empty list."""
    data = await apix_get(path, {"navStart": 1, **params})
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise BuxferError(f"Buxfer's /apix/{path} answer wasn't as expected; the website may have changed")
    return items


async def fetch_budgets():
    """The current period's budgets: (budgetedItems, otherItems)."""
    data = await apix_get("budgets")
    return data.get("budgetedItems", []) or [], data.get("otherItems", []) or []


async def fetch_transactions(params, limit, start=1):
    """Up to limit transactions from navStart=start, 10 or more per request, one request at a time.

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


async def fetch_page(params, position):
    """The page of transactions that holds this position (from 1): (position of its first item, items, position of
    the next page, or None at the end). Pages start at 1, 11, 21: other starts are untested."""
    first = (position - 1) // PAGE_SIZE * PAGE_SIZE + 1
    page = await apix_get("transactions", {**params, "navStart": first})
    items = page.get("items", []) or []
    return first, items, first + len(items) if len(items) >= PAGE_SIZE else None


TOTAL_RE = re.compile(r"\d[\d,]*\s*-\s*\d[\d,]*\s+of\s+(\d[\d,]*)")


async def fetch_total(params):
    """How many transactions match params, from the "1 - 100 of N" line of the website's list page.

    /a/transactions returns the list as HTML (the account page's own request); only the total is
    read from it, so no rows are scraped. Same filters as /apix/transactions; forecast left out."""
    body = await site_request("GET", "/a/transactions", {**params, "enableForecast": "false"})
    check_page(body, "Buxfer's transaction list returned an error")
    html = body.get("html") or ""
    m = TOTAL_RE.search(html)
    if m:
        return int(m.group(1).replace(",", ""))
    if 'class="transactionRow"' in html:
        raise BuxferError("Buxfer's transaction list has rows but no total; the website may have changed")
    return 0


# === Website forms (writes). See docs/website-api.md, "Adding a transaction". ===

class UnsureError(BuxferError):
    """A write was sent, but without a clear answer: it may have been saved. Never a SessionError, as
    those say that nothing was saved."""

    no_reply = False  # whether it only ran out of time waiting for the reply

    def __init__(self, reason, rows=()):
        super().__init__(f"Buxfer gave no clear answer, so this may or may not have gone through: {reason} "
                         "Check in Buxfer before sending it again.", rows)


def site_headers(cookie):
    return {"cookie": cookie, "x-requested-with": "XMLHttpRequest", "user-agent": USER_AGENT,
            "accept": "application/json, text/javascript, */*"}


# Where each dialog's form posts, for those whose caller doesn't check it
FORM_ACTIONS = {
    "/transaction/add": "/w/transaction/add", "/transaction/edit": "/w/transaction/add",
    "/transaction/delete": "/w/transaction/delete",
    "/tag/add": "/w/tag/add", "/tag/edit": "/w/tag/edit", "/tag/delete": "/w/tag/delete",
    "/rule/add": "/w/rule/add", "/rule/edit": "/w/rule/add", "/rule/delete": "/w/rule/delete",
}


def site_url(path):
    """The full address of a path on Buxfer's website. The session goes with every request, so anything else is
    refused, a form's own action included."""
    try:
        url = httpx.URL(f"{SITE}{path}") if re.match(r"/(?![/\\])", str(path)) else None
    except httpx.InvalidURL:
        url = None
    if not url or (url.scheme, url.host, url.port, url.userinfo) != ("https", "www.buxfer.com", None, b""):
        raise BuxferError("Buxfer's page has an address that isn't as expected, so nothing was sent to it; the website "
                          "may have changed")
    return url


def check_action(action, expected):
    """Raise unless a form posts where it should. A query is fine: Buxfer's own pages may add one."""
    if site_url(action).path != expected:
        raise BuxferError("Buxfer's form doesn't post where it should, so it wasn't sent; the website may have changed. "
                          "Nothing was changed")


def must_have_checked():
    """Call before anything that may change Buxfer: raises PolicyError when no write check passed in this tool call."""
    try:
        write_policy.must_have_checked()
    except write_policy.PolicyError:
        audit.held_back()
        raise


async def site_request(method, path, params=None, data=None, only_200=False, timeout=30.0, reads=False):
    """reads: a POST that changes nothing in Buxfer. Any other is refused unless the write policy was checked."""
    if method != "GET" and not reads:
        must_have_checked()
    cookie = session_cookie()
    url = site_url(path)
    path, url = url.path, str(url)  # errors name the path only, never a query
    send = pacing.read if method == "GET" else pacing.write
    async with connect(f"calling Buxfer {path}", timeout) as client:
        r = await send(lambda: client.request(
            method, url, params={**(params or {}), "__mode": "async"},
            data=data, headers=site_headers(cookie)))
    check_signed_in(r)
    if only_200 and r.status_code != 200:
        raise BuxferError(f"Buxfer {path} answered with HTTP {r.status_code}")
    try:
        body = r.json()
    except ValueError:
        unchanged = "; nothing was changed by this step" if method == "GET" else ""
        raise BuxferError(f"Buxfer {path} didn't answer with data (HTTP {r.status_code}){unchanged}. "
                          + (f"{SERVER_PROBLEM}." if r.status_code >= 500 else
                             "The website may have changed or the session expired.")) from None
    if not isinstance(body, dict):
        raise BuxferError(f"Buxfer {path} gave an unexpected answer")
    msg = str(body.get("mesg") or "").strip()
    if r.status_code >= 500 and asks_to_sign_in(msg):  # callers would take these words for an expired session
        raise BuxferError(f"{SERVER_PROBLEM} (HTTP {r.status_code} for {path})", says=msg)
    return body


async def get_form(path, params=None):
    """GET a website dialog: (authToken, action, fields). Raises BuxferError if it holds no form."""
    token, action, fields, _ = await get_form_page(path, params)
    return token, action, fields


async def get_form_page(path, params=None):
    """As get_form, plus the dialog's HTML (for its dropdowns' choices)."""
    body = await site_request("GET", path, params)
    if body.get("status") != "OK":
        msg = str(body.get("mesg") or "").strip()
        if asks_to_sign_in(msg):
            raise SessionError("Buxfer refused the website session. " + SIGN_IN_MESSAGE)
        raise BuxferError(f"Buxfer {path} returned an error", says=msg)
    action, fields = forms.parse_form(body.get("html"))
    if not action or not body.get("authToken"):
        raise BuxferError(f"Buxfer {path} didn't return the expected form; nothing was changed")
    if path in FORM_ACTIONS:
        check_action(action, FORM_ACTIONS[path])
    return body["authToken"], action, fields, body.get("html") or ""


async def post_write(action, token, fields, **options):
    site_url(action)  # before the try: when it's refused, nothing was sent
    try:
        body = await site_request("POST", action, data={**fields, "__authToken": token}, **options)
    except pacing.BusyError as e:
        if not e.sent:
            raise
        raise UnsureError(str(e)) from None
    except (SessionError, ValueError) as e:
        text, rows = explain(e)
        unsure = UnsureError(text.rstrip(".") + ".", rows)
        unsure.no_reply = getattr(e, "no_reply", False)
        raise unsure from None
    if "status" not in body:
        raise UnsureError("the reply had no status.")
    return body


async def post_form(action, token, fields):
    """POST a website form. Returns Buxfer's message; raises BuxferError when it refuses, UnsureError when
    it may have been saved."""
    body = await post_write(action, token, fields)
    if body.get("status") != "OK":
        raise BuxferError("Buxfer refused the change", says=body.get("mesg"))
    return str(body.get("mesg") or "")


async def post_form_body(action, token, fields):
    """POST a website form and return Buxfer's whole answer (for replies that hold a next form)."""
    body = await post_write(action, token, fields)
    if body.get("status") != "OK":
        raise BuxferError("Buxfer refused the change", says=body.get("mesg"))
    return body


async def post_for_form(path, token, data):
    """POST that answers with a dialog (e.g. the bulk-edit form): (authToken, action, fields)."""
    try:
        body = await site_request("POST", path, data={**data, "__authToken": token})
    except pacing.BusyError as e:
        raise BuxferError(f"{e} This only asked for a form; nothing was changed") from None
    check_page(body, f"Buxfer {path} returned an error")
    action, fields = forms.parse_form(body.get("html"))
    if not action:
        raise BuxferError(f"Buxfer {path} didn't return the expected form; nothing was changed")
    check_action(action, path)  # Buxfer's bulk dialog posts to the address it came from
    return body.get("authToken") or token, action, fields


def parse_day(text):
    """A date as Buxfer's lists, links and forms write it ('2025-06-15', '15 Jun 2025'), or None."""
    text = str(text or "").strip()
    if re.fullmatch(r"\d{4}-\d\d-\d\d[T ][\d:.]+Z?", text):
        text = text[:10]
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def check_page(body, text):
    if body.get("status") != "OK":
        msg = str(body.get("mesg") or "").strip()
        if asks_to_sign_in(msg):
            raise SessionError("Buxfer refused the website session. " + SIGN_IN_MESSAGE)
        raise BuxferError(text, says=msg)
