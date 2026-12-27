"""Client for Buxfer's website: its API (/apix), and the pages and forms that writes go through. See docs/website-api.md.

Undocumented and subject to change: everything here is isolated so a Buxfer
change only breaks the tools that use it.
"""
import calendar
import datetime
import re
import urllib.parse
from html import unescape
from html.parser import HTMLParser
from typing import NamedTuple

import httpx

from . import audit, credentials, pacing, write_policy
from .formatting import Problem, explain, quote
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


def _asks_to_sign_in(message):
    return "log in" in message.lower() or "login" in message.lower()


async def apix_get(path, params=None):
    cookie = credentials.get_session()
    if not cookie:
        raise SessionError(SIGN_IN_MESSAGE)
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            r = await pacing.read(lambda: client.get(
                f"{APIX_BASE}/{path}",
                params=params or {},
                headers={"cookie": cookie, "accept": "application/json", "user-agent": USER_AGENT},
            ))
    except httpx.HTTPError as e:
        # Never echo the request: headers carry the session.
        raise Problem(f"HTTP error ({type(e).__name__}) calling Buxfer /apix/{path}") from None

    if r.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise SessionError("Buxfer website session has expired. " + SIGN_IN_MESSAGE)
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
    body = await _site_request("GET", "/a/transactions", {**params, "enableForecast": "false"})
    _check_page(body, "Buxfer's transaction list returned an error")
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


class _FormParser(HTMLParser):
    """Collect the first form's action and field values, as a browser would submit them."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.action, self.fields, self._textarea, self._select, self._forms = None, {}, None, None, 0
        self.options, self._option = {}, None  # select name -> [(value, label)]
        self.boxes, self.ticked = {}, set()  # check box name -> the value it posts when ticked; those ticked
        self.kinds = {}  # field name -> the kinds of control that have it

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self._forms += 1
            if self._forms == 1:
                self.action = a.get("action")
            return
        if self._forms > 1:
            return
        name = a.get("name")
        if tag == "input" and name:
            kind = (a.get("type") or "text").lower()
            self.kinds.setdefault(name, set()).add(kind)
            if kind == "checkbox":
                self.boxes[name] = a.get("value", "on")
                if "checked" in a:
                    self.ticked.add(name)
            if kind in ("checkbox", "radio"):
                if "checked" in a:
                    self.fields[name] = a.get("value", "on")
            elif kind not in ("submit", "button", "image", "file"):
                self.fields[name] = a.get("value", "")
        elif tag == "textarea" and name:
            self._textarea = name
            self.fields[name] = ""
        elif tag == "select" and name:
            self._select = name
            self.kinds.setdefault(name, set()).add("select")
            self.fields.setdefault(name, "")
        elif tag == "option" and self._select:
            if "selected" in a or not self.fields.get(self._select):
                self.fields[self._select] = a.get("value", "")
            self.options.setdefault(self._select, []).append([a.get("value", ""), ""])
            self._option = self.options[self._select][-1]

    def handle_endtag(self, tag):
        if tag == "textarea":
            self._textarea = None
        elif tag == "select":
            self._select = None
        if tag in ("option", "select"):
            self._option = None

    def handle_data(self, data):
        if self._textarea:
            self.fields[self._textarea] += data
        if self._option is not None:
            self._option[1] = (self._option[1] + data).strip()


def parse_form(html):
    """(action, fields) of the first form in html."""
    p = _FormParser()
    p.feed(html if isinstance(html, str) else "")
    return p.action, p.fields


def parse_boxes(html):
    """The first form's check boxes: ({name: value when ticked}, the names ticked). Its fields can't say which are
    ticked: a hidden field may share a box's name."""
    p = _FormParser()
    p.feed(html if isinstance(html, str) else "")
    return p.boxes, p.ticked


_DROPDOWN_RE = re.compile(r'<div (?:name="([^"]+)" )?[^>]*class="[^"]*UIDropdown')
_DROPDOWN_INPUT_RE = re.compile(r'<input[^>]*\bname="([^"]+)"')
_DROPDOWN_OPTION_RE = re.compile(r'class="[^"]*\brealOption\b[^"]*" value="([^"]*)"><div class="optionValue">(?:<[a-z][^>]*>)*([^<]*)<')


def parse_form_options(html):
    """{field name: [(value, label)]} for the selects and Buxfer's own dropdowns (<div class="UIDropdown">).
    A dropdown's name is on the div, or only on the hidden input inside it."""
    html = html or ""
    p = _FormParser()
    p.feed(html)
    options = {k: [tuple(o) for o in v] for k, v in p.options.items()}
    starts = [(m.start(), m.group(1)) for m in _DROPDOWN_RE.finditer(html)] + [(len(html), None)]
    for (start, name), (end, _) in zip(starts, starts[1:]):
        if not name:
            m = _DROPDOWN_INPUT_RE.search(html, start, end)
            name = m and m.group(1)
        found = [(unescape(v), unescape(l).strip()) for v, l in _DROPDOWN_OPTION_RE.findall(html, start, end)]
        if name and found:
            options[name] = found
    return options


def is_fixed(html, name):
    """Whether a form gives this field without a choice: hidden inputs only, and none inside one of Buxfer's own
    dropdowns, which keep their choice in a hidden input too."""
    html = html if isinstance(html, str) else ""
    p = _FormParser()
    p.feed(html)
    dropdowns = [m.start() for m in _DROPDOWN_RE.finditer(html)] + [len(html)]
    inside = any(re.search(rf'name="{re.escape(name)}"', html[a:b]) for a, b in zip(dropdowns, dropdowns[1:]))
    return p.kinds.get(name) == {"hidden"} and not inside


def _site_headers(cookie):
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


async def _site_request(method, path, params=None, data=None, only_200=False, timeout=30.0, reads=False):
    """reads: a POST that changes nothing in Buxfer. Any other is refused unless the write policy was checked."""
    if method != "GET" and not reads:
        must_have_checked()
    cookie = credentials.get_session()
    if not cookie:
        raise SessionError(SIGN_IN_MESSAGE)
    url = site_url(path)
    path, url = url.path, str(url)  # errors name the path only, never a query
    send = pacing.read if method == "GET" else pacing.write
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            r = await send(lambda: client.request(
                method, url, params={**(params or {}), "__mode": "async"},
                data=data, headers=_site_headers(cookie)))
    except httpx.HTTPError as e:
        error = Problem(f"HTTP error ({type(e).__name__}) calling Buxfer {path}")
        error.no_reply = isinstance(e, httpx.ReadTimeout)  # sent, as far as we can tell, and still waiting
        raise error from None
    if r.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise SessionError("Buxfer website session has expired. " + SIGN_IN_MESSAGE)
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
    if r.status_code >= 500 and _asks_to_sign_in(msg):  # callers would take these words for an expired session
        raise BuxferError(f"{SERVER_PROBLEM} (HTTP {r.status_code} for {path})", says=msg)
    return body


async def get_form(path, params=None):
    """GET a website dialog: (authToken, action, fields). Raises BuxferError if it holds no form."""
    token, action, fields, _ = await get_form_page(path, params)
    return token, action, fields


async def get_form_page(path, params=None):
    """As get_form, plus the dialog's HTML (for its dropdowns' choices)."""
    body = await _site_request("GET", path, params)
    if body.get("status") != "OK":
        msg = str(body.get("mesg") or "").strip()
        if _asks_to_sign_in(msg):
            raise SessionError("Buxfer refused the website session. " + SIGN_IN_MESSAGE)
        raise BuxferError(f"Buxfer {path} returned an error", says=msg)
    action, fields = parse_form(body.get("html"))
    if not action or not body.get("authToken"):
        raise BuxferError(f"Buxfer {path} didn't return the expected form; nothing was changed")
    if path in FORM_ACTIONS:
        check_action(action, FORM_ACTIONS[path])
    return body["authToken"], action, fields, body.get("html") or ""


async def _post_write(action, token, fields, **options):
    site_url(action)  # before the try: when it's refused, nothing was sent
    try:
        body = await _site_request("POST", action, data={**fields, "__authToken": token}, **options)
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
    body = await _post_write(action, token, fields)
    if body.get("status") != "OK":
        raise BuxferError("Buxfer refused the change", says=body.get("mesg"))
    return str(body.get("mesg") or "")


async def post_form_body(action, token, fields):
    """POST a website form and return Buxfer's whole answer (for replies that hold a next form)."""
    body = await _post_write(action, token, fields)
    if body.get("status") != "OK":
        raise BuxferError("Buxfer refused the change", says=body.get("mesg"))
    return body


async def post_for_form(path, token, data):
    """POST that answers with a dialog (e.g. the bulk-edit form): (authToken, action, fields)."""
    try:
        body = await _site_request("POST", path, data={**data, "__authToken": token})
    except pacing.BusyError as e:
        raise BuxferError(f"{e} This only asked for a form; nothing was changed") from None
    _check_page(body, f"Buxfer {path} returned an error")
    action, fields = parse_form(body.get("html"))
    if not action:
        raise BuxferError(f"Buxfer {path} didn't return the expected form; nothing was changed")
    check_action(action, path)  # Buxfer's bulk dialog posts to the address it came from
    return body.get("authToken") or token, action, fields


# === Repeating transactions: the calendar page. See docs/website-api.md, "Repeating transactions". ===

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


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        self.links += [v for k, v in attrs if k == "href" and v]


async def fetch_repeat_dates(repeat_id, offset):
    """{date: the link's own eventDate} of one repeat in Buxfer's calendar, offset months from this one. Only the
    links to /reminder?id=&eventDate= are read. An unreadable date in one stops it: taken for no date, it would look
    skipped or deleted."""
    body = await _site_request("GET", "/reminders", {"periodType": "month_current", "periodOffset": offset})
    _check_page(body, "Buxfer's calendar of repeating transactions returned an error")
    p = _LinkParser()
    p.feed(body.get("html") if isinstance(body.get("html"), str) else "")
    dates = {}
    for link in p.links:
        try:
            url = urllib.parse.urlsplit(link)
        except ValueError:
            continue
        query = urllib.parse.parse_qs(url.query)
        if url.path != "/reminder" or query.get("id") != [str(repeat_id)]:
            continue
        raw = (query.get("eventDate") or [""])[0]
        date = parse_day(raw)
        if not date:
            raise BuxferError("A date in Buxfer's calendar of repeating transactions couldn't be read; the website may "
                              "have changed", [f"Date: {quote(raw)}"])
        dates[date] = raw
    return dates


# === Budgets. See docs/website-api.md, "Budgets". ===

BUDGET_ADD, BUDGET_EDIT, BUDGET_SAVE = "/budget/add", "/budget/edit", "/w/budget/save"
NO_BUDGET = "Sorry, an error was encountered. Please contact support@buxfer.com for help."
BUDGET_COLUMNS = ("Budgeted", "", "Start", "Repeat Until", "")  # the unnamed ones: how often, and the links
ROLLOVER = "Rollover"  # a third column, there only when some entry has rollover on
EVERY_RE = re.compile(r"per (?:([1-9]\d{0,2}) )?(day|week|month|year)s?")


def add_periods(entry, n):
    """The first day of the period n after an entry's first one."""
    start, size = entry["start"], entry["size"] * n
    if entry["unit"] in ("day", "week"):
        return start + datetime.timedelta(days=size * (7 if entry["unit"] == "week" else 1))
    year, month = divmod(start.year * 12 + start.month - 1 + size * (12 if entry["unit"] == "year" else 1), 12)
    return datetime.date(year, month + 1, min(start.day, calendar.monthrange(year, month + 1)[1]))


def period_at(entry, date):
    """(first day of the entry's period that has this date, first day of the next one)."""
    n = 0
    while add_periods(entry, n + 1) <= date:
        n += 1
    return add_periods(entry, n), add_periods(entry, n + 1)


class _TableParser(HTMLParser):
    """The rows of the tables with class UIItemList: [[(text, [links])]], one list of rows per table."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.depth, self.cell = [], 0, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            if self.depth or "UIItemList" in (a.get("class") or "").split():
                self.depth += 1
            if self.depth == 1:
                self.tables.append([])
        elif self.depth == 1 and tag == "tr":
            self.tables[-1].append([])
        elif self.depth == 1 and tag in ("th", "td") and self.tables[-1]:
            self.cell = ["", []]
            self.tables[-1][-1].append(self.cell)
        elif tag == "a" and self.cell is not None and a.get("href"):
            self.cell[1].append(a["href"])

    def handle_endtag(self, tag):
        if tag == "table" and self.depth:
            self.depth -= 1
        if self.depth == 1 and tag in ("th", "td", "tr") or not self.depth:
            self.cell = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell[0] += data


def _budget_entry(names, row):
    """One row of a budget's list. ValueError for anything that isn't as we know it."""
    if len(row) != len(names):
        raise ValueError
    texts = [" ".join(text.split()) for text, _ in row]
    if not re.fullmatch(r"\d[\d,]*(\.\d+)?", texts[0], re.ASCII):
        raise ValueError
    links = {}
    for link in row[-1][1]:
        url = urllib.parse.urlsplit(link)
        links[url.path] = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
    edit, delete = links[BUDGET_EDIT], links["/budget/delete"]
    same = [(edit[a], delete[b]) for a, b in (("id", "budgetId"), ("eventId", "eventId"), ("eventDate", "eventDate"))]
    if any(a != b for a, b in same) or not (edit["id"].isdecimal() and edit["eventId"].isdecimal()):
        raise ValueError
    start, until = parse_day(texts[-3]), texts[-2]
    if not start or start != parse_day(edit["eventDate"]):
        raise ValueError
    last = None if until == "forever" else start if until == "never" else parse_day(until)
    if until != "forever" and (not last or last < start):
        raise ValueError
    rollover = {"": False, "\u2713": True}[texts[2]] if len(names) > len(BUDGET_COLUMNS) else False
    every = EVERY_RE.fullmatch(texts[1])
    entry = {"budget_id": edit["id"], "event_id": edit["eventId"], "amount": float(texts[0].replace(",", "")),
             "every": texts[1], "size": int(every[1] or 1) if every else 0, "unit": every[2] if every else "",
             "start": start, "last": last, "until": last, "once": until == "never", "rollover": rollover}
    if last and entry["unit"]:  # Buxfer writes the last period as its first day, or as the day before a deleted one
        entry["last"] = period_at(entry, last)[0]
    return entry


def parse_budget_list(html):
    """The entries in a budget's details list, oldest first. BuxferError when the list isn't exactly as we know it: a
    renamed Rollover column, taken for none, would turn rollover off without a word."""
    p = _TableParser()
    p.feed(html if isinstance(html, str) else "")
    try:
        (head, *rows), = p.tables
        names = tuple(" ".join(text.split()) for text, _ in head)
        if names not in (BUDGET_COLUMNS, (*BUDGET_COLUMNS[:2], ROLLOVER, *BUDGET_COLUMNS[2:])) or not rows:
            raise ValueError
        entries = [_budget_entry(names, row) for row in rows]
        if len({e["budget_id"] for e in entries}) != 1 or len({e["start"] for e in entries}) != len(entries):
            raise ValueError
    except (ValueError, KeyError, OverflowError):  # OverflowError: a date past the year 9999
        raise BuxferError("Buxfer's list of this budget's entries isn't as expected; the website may have changed") from None
    return sorted(entries, key=lambda e: e["start"])


async def fetch_budget_entries(tag_id):
    """The entries of a tag's budget, oldest first. None for the general error that Buxfer gives for a tag without
    one: by itself that proves little, as a real fault may look the same."""
    body = await _site_request("GET", BUDGET_EDIT, {"tagId": tag_id})
    if body.get("status") != "OK":
        message = str(body.get("mesg") or "").strip()
        if message == NO_BUDGET:
            return None
        if _asks_to_sign_in(message):
            raise SessionError("Buxfer refused the website session. " + SIGN_IN_MESSAGE)
        raise BuxferError(f"Buxfer {BUDGET_EDIT} returned an error", says=message)
    return parse_budget_list(body.get("html"))


class _ChoicesParser(HTMLParser):
    """The choices of Buxfer's own dropdowns: {field name: [(value, label, whether it's selected)]}."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.choices, self.depth, self.name, self.found, self.option = {}, 0, None, [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "input" and self.depth and not self.name:
            self.name = a.get("name")
        if tag != "div":
            return
        if self.depth:
            self.depth += 1
        elif "UIDropdown" in classes:
            self.depth, self.name, self.found, self.option = 1, a.get("name"), [], None
        if self.depth and "realOption" in classes:
            self.option = [a.get("value") or "", "", "selected" in classes, self.depth]
            self.found.append(self.option)

    def handle_endtag(self, tag):
        if tag != "div" or not self.depth:
            return
        if self.option and self.depth == self.option[3]:
            self.option = None
        self.depth -= 1
        if not self.depth and self.name:
            self.choices[self.name] = [(v, " ".join(label.split()), on) for v, label, on, _ in self.found]

    def handle_data(self, data):
        if self.option:
            self.option[1] += data


def parse_choices(html):
    p = _ChoicesParser()
    p.feed(html if isinstance(html, str) else "")
    return p.choices


NO_ACCOUNT = "0"  # the edit form's value for "No account"


async def fetch_budget_edit(entry, tag_id, date, mode):
    """An entry's edit form for one of its periods: (token, action, fields, html, details), where details is what only
    this form has: {"type", "account_id" ("0" for none), "account"}. BuxferError when the form isn't for this entry, or
    its account can't be told. A blank account, with nothing selected and no choice for none, is a budget for all accounts.
    An id that isn't among the choices is an archived account's: "account" is then ""."""
    token, action, fields, html = await get_form_page(BUDGET_EDIT, {
        "id": entry["budget_id"], "eventId": entry["event_id"], "eventDate": date.isoformat(), "editMode": mode})
    try:
        amount = float(str(fields.get("budgetedAmount")).replace(",", ""))
    except ValueError:
        amount = None
    if (str(action).split("?")[0] != BUDGET_SAVE or fields.get("budgetId") != entry["budget_id"]
            or fields.get("tagId") != str(tag_id) or parse_day(fields.get("eventDate")) != date
            or amount is None or abs(amount - entry["amount"]) > 0.005
            or fields.get("inputType") not in ("expense", "income")):
        raise BuxferError("Buxfer's edit form for a budget entry isn't as expected; nothing was changed")
    choices, account = parse_choices(html).get("accountId", ()), fields.get("accountId")
    if account == "" and choices and not any(on or value in ("", NO_ACCOUNT) for value, _, on in choices):
        account, choices = NO_ACCOUNT, [(NO_ACCOUNT, "", True)]  # how a budget saved for all accounts came back live
    elif (account and NO_ACCOUNT in [value for value, *_ in choices]
          and not any(on or value == account for value, _, on in choices)):
        choices = [(account, "", True)]  # how one on an archived account did: only the field has the account
    chosen = [(value, label) for value, label, on in choices if on]
    if len(chosen) != 1 or not chosen[0][0].isdecimal() or chosen[0][0] != account:
        raise BuxferError("The account of a budget entry can't be told from Buxfer's edit form; nothing was changed")
    return token, action, fields, html, {"type": fields["inputType"], "account_id": chosen[0][0], "account": chosen[0][1]}


async def fetch_budget_details(entry, tag_id):
    """What only an entry's edit form has: {"type", "account_id", "account"}. See fetch_budget_edit."""
    return (await fetch_budget_edit(entry, tag_id, entry["start"], "schedule_future"))[-1]


async def fetch_budget_start():
    """The start that Buxfer's Add Budget wizard gives a new budget: the first of this month."""
    _, action, fields = await get_form(BUDGET_ADD)
    start = parse_day(fields.get("startDate"))
    if str(action).split("?")[0] != BUDGET_ADD or not start:
        raise BuxferError("Buxfer's form for a new budget isn't as expected; nothing was changed")
    return start


async def fetch_budget_form(choices):
    """The wizard's last step, with these choices made: (token, action, fields, html). None when it answers with
    something else, as it does for a tag that has a budget: then it shows that budget's list."""
    body = await _site_request("GET", BUDGET_ADD, {"isRolledOver": "false", "isTagPreselected": "false", "accountId": "",
                                                   "stage": "accountId", "previousStage": "budgetedAmount", **choices})
    action, fields = parse_form(body.get("html"))
    if body.get("status") != "OK" or str(action).split("?")[0] != BUDGET_SAVE or not body.get("authToken"):
        return None
    return body["authToken"], action, fields, body["html"]


async def offers_new_budget(tag_name):
    """Whether the wizard would let this tag have a new budget, which it does only when it has none. Changes nothing."""
    return await fetch_budget_form({"startDate": datetime.date.today().replace(day=1).isoformat(), "inputType": "expense",
                                    "tagName": tag_name, "periodUnit": "2", "budgetedAmount": "1.00"}) is not None


# === Sync. See docs/website-api.md, "Sync". ===

SYNC_INACTIVE, SYNC_RUNNING, SYNC_COMPLETED, SYNC_CANCELLED = range(4)  # the progress's status
SYNC_NEEDS_ANSWER, SYNC_FAILED = 3, 4  # syncStatus: the accounts the bank wants an answer for, and those that failed


class SyncProgress(NamedTuple):
    """Where the sync that runs now is, or how the last one ended."""
    status: int
    total: int
    syncing: int
    synced: int
    failed: int
    needs_answer: int
    transactions: int
    events: frozenset  # the ids of the sync's events: a new sync has new ones


_SYNC_COUNTS = ("status", "numSyncableAccounts", "numSyncingAccounts", "numSyncedAccounts", "numFailedAccounts",
                "numChallengeErrors", "numTransactions")


async def fetch_sync_progress():
    """GET /sync/all/progress. Anything we don't know stops it: a sync mustn't start on a guess."""
    body = await _site_request("GET", "/sync/all/progress")
    _check_page(body, "Buxfer's sync progress returned an error")
    return _sync_progress(body)


def _sync_progress(body):
    progress = body.get("progress")
    if not isinstance(progress, dict):
        raise BuxferError("Buxfer's sync progress wasn't as expected: there is no `progress`. The website may have changed")
    odd = [k for k in _SYNC_COUNTS if type(progress.get(k)) is not int or progress[k] < 0]
    events = progress.get("syncEventIds")
    if not isinstance(events, list) or any(not re.fullmatch(r"\d{1,20}", str(e), re.ASCII) for e in events):
        odd.append("syncEventIds")
    if "status" not in odd and progress["status"] > SYNC_CANCELLED:
        odd.append("status")
    if odd:
        raise BuxferError(f"Buxfer's sync progress couldn't be read: {', '.join(f'`{k}`' for k in odd)} is missing or "
                          "isn't a value we know. The website may have changed")
    return SyncProgress(*(progress[k] for k in _SYNC_COUNTS), frozenset(map(str, events)))


def _check_page(body, text):
    if body.get("status") != "OK":
        msg = str(body.get("mesg") or "").strip()
        if _asks_to_sign_in(msg):
            raise SessionError("Buxfer refused the website session. " + SIGN_IN_MESSAGE)
        raise BuxferError(text, says=msg)


class _SyncListParser(HTMLParser):
    """The rows of the sync dialog's table.UIItemList: [({account id: name}, error)]. One row can hold several
    accounts. Only links to /account?id= are taken: the one to /sync?accountId= may start a sync."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.dialog = self.table = False
        self.rows, self.cells = [], []  # cells: whether each row has any, which a heading doesn't
        self._tables = self._divs = 0  # how deep we are in the list's table, and in a row's error
        self._account = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        self.dialog = self.dialog or "UISyncAllInfo" in classes
        if tag == "table" and (self._tables or "UIItemList" in classes):
            self._tables += 1
            self.table = True
        if not self._tables:
            return
        if tag == "tr" and self._tables == 1:
            self.rows.append(({}, []))
            self.cells.append(False)
            self._divs, self._account = 0, None
        elif tag == "td" and self.rows:
            self.cells[-1] = True
        elif tag == "div" and self.rows and (self._divs or "readableText" in classes):
            self._divs += 1
        elif tag == "a" and self.rows:
            self._account = self._account_id(a.get("href"))
            if self._account:
                self.rows[-1][0].setdefault(self._account, [])

    @staticmethod
    def _account_id(href):
        try:
            url = urllib.parse.urlsplit(href or "")
        except ValueError:
            return None
        found = urllib.parse.parse_qs(url.query).get("id", [""])[0] if url.path == "/account" else ""
        return found if re.fullmatch(r"\d{1,20}", found, re.ASCII) else None

    def handle_endtag(self, tag):
        if tag == "table" and self._tables:
            self._tables -= 1
        elif tag == "div" and self._divs:
            self._divs -= 1
        elif tag == "a":
            self._account = None

    def handle_data(self, data):
        if not self._tables or not self.rows:
            return
        accounts, error = self.rows[-1]
        if self._account:
            accounts[self._account].append(data)
        elif self._divs:
            error.append(data)


async def fetch_sync_accounts(sync_status):
    """The accounts with one result in the last sync, from /sync/all/info: {id: (name, Buxfer's error)}."""
    body = await _site_request("GET", "/sync/all/info", {"syncStatus": sync_status})
    _check_page(body, "Buxfer's list of synced accounts returned an error")
    p = _SyncListParser()
    p.feed(body.get("html") if isinstance(body.get("html"), str) else "")
    found = {}
    for (accounts, error), cells in zip(p.rows, p.cells):
        error = " ".join("".join(error).split())
        if (error or cells) and not accounts:
            raise BuxferError("Buxfer's list of synced accounts has a row whose account couldn't be read")
        for i, name in accounts.items():
            found[i] = (" ".join("".join(name).split()), error)
    if not p.dialog or not p.table:
        raise BuxferError("Buxfer's list of synced accounts wasn't as expected; the website may have changed")
    return found


async def sync_token():
    """An authToken for the two requests below, which have no form of their own. It comes from a small form that changes
    nothing, not from the dashboard, whose page can start a sync."""
    token, _, _ = await get_form("/tag/add")
    return token


async def start_sync(token):
    """Start Buxfer's Sync All: every account that can sync. Buxfer's page then sends continue_sync once.
    Returns the progress in Buxfer's reply, which shows the new sync, or None when it can't be read.
    Only Buxfer's known way to refuse counts as a refusal (BuxferError): taking any other for one would let a second
    start follow."""
    body = await _post_write("/w/sync/all/start", token, {}, only_200=True)
    if body["status"] == "ERROR":
        raise BuxferError("Buxfer refused to start the sync", says=body.get("mesg"))
    if body["status"] != "OK":
        raise UnsureError("the reply had a status we don't know.")
    try:
        return _sync_progress(body)
    except BuxferError:
        return None


# Connecting and sending get less than the gate's 30 seconds, so a request that runs out of time there was sent
CONTINUE_TIMEOUT = httpx.Timeout(30.0, connect=8.0, write=8.0, pool=8.0)


async def continue_sync(token):
    """The second step. Returns False when Buxfer took it but didn't reply in time, as it did in the live run: it seems
    to keep the request open while it works, and the sync went on to its end."""
    try:
        body = await _post_write("/w/sync/all/continue", token, {}, timeout=CONTINUE_TIMEOUT)
    except UnsureError as e:
        if e.no_reply:
            return False
        raise
    if body.get("status") != "OK":
        raise BuxferError("Buxfer refused the change", says=body.get("mesg"))
    return True


# === Statement upload (two steps; see docs/website-api.md, "Uploading a statement") ===

UPLOAD_ID_RE = re.compile(r"finishUpload\s*\((.*?)\)\s*;?", re.S)
# key/value pairs of the options object Buxfer passes to finishUpload({...})
UPLOAD_OPTION_RE = re.compile(r"[\"']?(\w+)[\"']?\s*:\s*(?:[\"']([^\"']*)[\"']|([\w.-]+))")


STATUS_MAX = 300  # a longer text in the status box isn't the short result we expect
STATUS_TAGS = {"b", "strong", "em", "span", "br"}  # the only tags allowed in that box


class _StatusParser(HTMLParser):
    """The text of the first <div class="UIPageStatus success ...">. `bad` when the reply also shows another outcome,
    or the div holds more than text: then it isn't the form seen live, and may take in other page content."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.inside, self.done, self.bad = [], False, False, False

    def handle_starttag(self, tag, attrs):
        classes = set((dict(attrs).get("class") or "").split()) if tag == "div" else set()
        status = "UIPageStatus" in classes
        if status and classes & {"error", "warning"}:
            self.bad = True
        if self.inside:
            if tag not in STATUS_TAGS:
                self.bad = True
            elif tag == "br":
                self.parts.append(" ")
        elif status and "success" in classes and not self.done:
            self.inside = True

    def handle_endtag(self, tag):
        if not self.inside:
            return
        if tag == "div":
            self.inside, self.done = False, True
        elif tag not in STATUS_TAGS:
            self.bad = True

    def handle_data(self, data):
        if self.inside:
            self.parts.append(data)


def status_message(html):
    """The result Buxfer shows in a reply's page content, such as after an upload; "" when it isn't found.
    Never raises: it's read after a write that Buxfer accepted."""
    if not isinstance(html, str):
        return ""
    p = _StatusParser()
    p.feed(html)
    text = " ".join("".join(p.parts).split())
    text = _redact(text, len(text))
    address = "://" in text or "authtoken" in text.lower()
    return text if p.done and not p.bad and not address and len(text) <= STATUS_MAX else ""


def _redact(text, limit=300):
    """Drop anything token-like before quoting Buxfer's reply in an error."""
    return re.sub(r"v\d(?::|%3[Aa])[0-9a-fA-F:%]{16,}", "<token>", text)[:limit]


async def upload_file(file_name, data):
    """Stage a file with Buxfer (POST /w/upload/file). Returns its uploadId. Imports nothing by itself."""
    must_have_checked()
    cookie = credentials.get_session()
    if not cookie:
        raise SessionError(SIGN_IN_MESSAGE)
    prefix = "ui-upload"
    query = {"idPrefix": prefix, "allowMultiple": "false", "shouldAutoSubmit": "false", "inputName": "uploadId"}
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
            r = await pacing.read(lambda: client.get(f"{SITE}/upload/file", params=query, headers=_site_headers(cookie)))
            if r.status_code in (301, 302, 303, 307, 308, 401, 403):
                raise SessionError("Buxfer website session has expired. " + SIGN_IN_MESSAGE)
            action, fields = parse_form(r.text)
            if action != "/w/upload/file" or not fields.get("__authToken"):
                raise BuxferError("Buxfer's upload form wasn't as expected; nothing was uploaded")
            fields = {k: v for k, v in fields.items() if k and k != "fileName[]"}
            fields.update({"idPrefix": fields.get("idPrefix") or prefix, "inputName": "uploadId",
                           "shouldAutoSubmit": "false", "allowMultiple": "false"})
            r = await pacing.write(lambda: client.post(
                f"{SITE}/w/upload/file", data=fields,
                files={"fileName[]": (file_name, data, "application/octet-stream")},
                headers={k: v for k, v in _site_headers(cookie).items() if k != "x-requested-with"}),
                limit=pacing.UPLOAD_LIMIT)
    except pacing.BusyError as e:
        raise BuxferError(f"{e} The file was at most staged; nothing was imported") from None
    except httpx.HTTPError as e:
        raise Problem(f"HTTP error ({type(e).__name__}) uploading to Buxfer") from None
    if r.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise SessionError("Buxfer website session has expired. " + SIGN_IN_MESSAGE)
    m = UPLOAD_ID_RE.search(r.text)
    # e.g. finishUpload({"uploadId":1161856,"idPrefix":"ui-upload",...}): the id is a bare number
    options = {k: q or b for k, q, b in UPLOAD_OPTION_RE.findall(m.group(1))} if m else {}
    upload_id = options.get("uploadId")
    if not upload_id and m:
        # positional form, e.g. finishUpload('prefix', 'id')
        ids = [i for i in re.findall(r"[\"']([A-Za-z0-9_.:-]{4,})[\"']", m.group(1))
               if i not in (fields["idPrefix"], "uploadId")]
        upload_id = ids[-1] if ids else ""
    if not upload_id:
        raise BuxferError(f"Buxfer didn't confirm the upload (HTTP {r.status_code}); nothing was imported",
                          [f"Buxfer's reply: {quote(_redact(r.text))}"])
    # The website then asks for the staged file's details (FileUploader.finishUpload); do the same
    info = {**{"idPrefix": fields["idPrefix"], "inputName": "uploadId"}, **options, "uploadId": upload_id}
    body = await _site_request("GET", "/upload/file/info", info)
    if body.get("status") != "OK" or parse_form(f'<form action="x">{body.get("html") or ""}</form>')[1].get("uploadId") != upload_id:
        raise BuxferError("Buxfer didn't accept the staged file; nothing was imported", says=body.get("mesg"))
    return upload_id


# === Membership (read only). See docs/website-api.md, "Membership". ===

INVOICE_MAX = 2 * 1024 * 1024
INVOICE_RE = re.compile(r'class="[^"]*\binvoiceInfoContainer\b')  # an error or sign-in page doesn't have it
PAYMENT_COLUMNS = ("date", "type", "amount", "plan", "period", "method")


async def fetch_invoice(invoice_id):
    """One invoice, as the web page (text) that Buxfer serves. Raises BuxferError for anything else."""
    cookie = credentials.get_session()
    if not cookie:
        raise SessionError(SIGN_IN_MESSAGE)
    path = "/membership/invoice"
    headers = {"cookie": cookie, "user-agent": USER_AGENT, "accept": "text/html"}
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            r = await pacing.read(lambda: client.get(f"{SITE}{path}", params={"id": invoice_id}, headers=headers))
    except httpx.HTTPError as e:
        raise Problem(f"HTTP error ({type(e).__name__}) calling Buxfer {path}") from None
    if r.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise SessionError("Buxfer website session has expired. " + SIGN_IN_MESSAGE)
    if "json" in r.headers.get("content-type", ""):
        try:
            body = r.json()
        except ValueError:
            body = None
        body = body if isinstance(body, dict) else {}
        err = body.get("error")
        raise BuxferError("Buxfer didn't return the invoice",
                          says=body.get("mesg") or (err.get("message") if isinstance(err, dict) else err))
    if r.status_code >= 500:
        raise BuxferError(f"Buxfer didn't return the invoice: {SERVER_PROBLEM} (HTTP {r.status_code}). Try again later")
    if r.status_code != 200 or len(r.content) > INVOICE_MAX or not INVOICE_RE.search(r.text):
        raise BuxferError(f"Buxfer didn't return an invoice (HTTP {r.status_code}). The id may be wrong, the session "
                          "may have expired, or the website may have changed")
    return r.text


class _MembershipParser(HTMLParser):
    """The labelled fields and the payments table of the Membership page. Links' text is left out: it's buttons
    such as Change and Cancel."""
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.fields = []  # [label, value]
        self.rows = []    # [{"cells": [text], "invoice": id}]; the first is the heading
        self.has_table = False
        self._open = []   # (tag, classes) of the elements around the text

    def _inside(self, name, tag=None):
        return any(name in classes and tag in (None, t) for t, classes in self._open)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag not in self.VOID:
            self._open.append((tag, classes))
        if "labelledInputContainer" in classes:
            self.fields.append(["", ""])
        if self._inside("UIMembershipPaymentList"):
            if tag == "table":
                self.has_table = True
            elif tag == "tr":
                self.rows.append({"cells": [], "invoice": ""})
            elif tag in ("td", "th") and self.rows:
                self.rows[-1]["cells"].append("")
            elif tag == "a" and self.rows:
                try:
                    link = urllib.parse.urlsplit(a.get("href") or "")
                except ValueError:
                    return
                if link.path == "/membership/invoice":
                    self.rows[-1]["invoice"] = urllib.parse.parse_qs(link.query).get("id", [""])[0]

    def handle_endtag(self, tag):
        for i in range(len(self._open) - 1, -1, -1):
            if self._open[i][0] == tag:
                del self._open[i:]
                return

    def handle_data(self, data):
        tags = [t for t, _ in self._open]
        text = " ".join(data.split())
        if not text or "a" in tags or "script" in tags or "style" in tags:
            return
        if self._inside("UIMembershipPaymentList"):
            if ("td" in tags or "th" in tags) and self.rows and self.rows[-1]["cells"]:
                cells = self.rows[-1]["cells"]
                cells[-1] = f"{cells[-1]} {text}".strip()
        elif self._inside("labelledInputContainer"):
            field, part = self.fields[-1], 0 if self._inside("inputLabel") else 1
            field[part] = f"{field[part]} {text}".strip()


async def fetch_membership():
    """The person's membership: ({label in lower case: value}, payments). A payment is a dict with the keys in
    PAYMENT_COLUMNS, as text, and invoice, the id in its link ("" without one). payments is None when the page has
    no payments table."""
    body = await _site_request("GET", "/settings", {"type": "membership"})
    html = body.get("html") if isinstance(body.get("html"), str) else ""
    p = _MembershipParser()
    p.feed(html)
    fields = {}
    for label, value in p.fields:
        fields.setdefault(label.lower(), value)
    if not fields.get("plan"):
        msg = str(body.get("mesg") or "").strip()
        if _asks_to_sign_in(msg):
            raise SessionError("Buxfer refused the website session. " + SIGN_IN_MESSAGE)
        raise BuxferError("Buxfer's Membership page has no plan. The session may have expired, or the website may have "
                          "changed", says=msg)
    changed = BuxferError("Buxfer's list of membership payments isn't as expected; the website may have changed")
    if not p.has_table:
        if "/membership/invoice" in html:
            raise changed
        return fields, None
    heading = [c.lower() for c in p.rows[0]["cells"]] if p.rows else []
    if any(heading.count(c) != 1 for c in PAYMENT_COLUMNS):
        raise changed
    payments = []
    for row in p.rows[1:]:
        if len(row["cells"]) != len(heading):
            raise changed
        payments.append({**{c: row["cells"][heading.index(c)] for c in PAYMENT_COLUMNS}, "invoice": row["invoice"]})
    return fields, payments


# === Transactions export. See docs/website-api.md, "Downloading transactions". ===

EXPORT_MAX = 50 * 1024 * 1024
EXPORT_FIELDS = ("accountId", "startDate", "endDate", "format", "downloadType")
NOT_SAVED = "No file was saved."


async def _read_capped(stream, most):
    """(response, body) of a client.stream(). Stops once the body, decompressed, passes most bytes."""
    async with stream as r:
        data = bytearray()
        if r.status_code == 200:
            async for chunk in r.aiter_bytes():
                data += chunk
                if len(data) > most:
                    raise BuxferError(f"The file is over {most // (1024 * 1024)} MB. {NOT_SAVED} Ask for a shorter period")
        r.body = bytes(data)
        return r


async def export_transactions(account_ids, start, end, kind):
    """The file Buxfer's Download dialog makes, as bytes. start and end: YYYY-MM-DD. The file's link can hold a path
    on Buxfer's server, so it goes in no answer, log or error."""
    accounts = ",".join(account_ids)
    wanted = {"accountId": accounts, "startDate": start, "endDate": end}
    token, action, fields, html = await get_form_page("/download", wanted)
    formats = [value for value, _ in parse_form_options(html).get("format", [])]
    if action != "/w/transactions/export" or any(f not in fields for f in EXPORT_FIELDS) or kind not in formats:
        raise BuxferError(f"Buxfer's download form wasn't as expected, so the website may have changed. {NOT_SAVED}")
    # The form starts on a real account when it isn't given one, and might start on a tag
    fields = {k: v for k, v in fields.items() if k and k != "__authToken"}
    fields.update({**wanted, "format": kind, "downloadType": "transactions", "tags": "-1"})
    try:
        body = await _site_request("POST", action, data={**fields, "__authToken": token}, reads=True)
    except pacing.BusyError as e:
        raise BuxferError(f"{e} {NOT_SAVED}") from None
    except SessionError:
        raise
    except ValueError as e:
        text, rows = explain(e)
        raise BuxferError(f"{text.rstrip('.')}. {NOT_SAVED} An export changes nothing in Buxfer, so it's safe to ask "
                          "again", rows) from None
    if body.get("status") != "OK":
        raise BuxferError(f"Buxfer couldn't make the file. {NOT_SAVED}", says=body.get("mesg"))
    return await _fetch_export(body.get("redirectUrl"))


async def _fetch_export(link):
    try:
        url = httpx.URL(urllib.parse.urljoin(SITE, link if isinstance(link, str) else ""))
        parts = urllib.parse.urlsplit(str(url))
        ours = (parts.scheme, parts.netloc, parts.path) == ("https", "www.buxfer.com", "/download/file")
    except (ValueError, httpx.InvalidURL):
        ours = False
    if not ours:  # the session goes nowhere else
        raise BuxferError(f"Buxfer's link to the file wasn't as expected, so the website may have changed. {NOT_SAVED}")
    cookie = credentials.get_session()
    if not cookie:
        raise SessionError(SIGN_IN_MESSAGE)
    headers = {"cookie": cookie, "user-agent": USER_AGENT}
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            r = await pacing.read(lambda: _read_capped(client.stream("GET", url, headers=headers), EXPORT_MAX),
                                  limit=pacing.UPLOAD_LIMIT)
    except httpx.HTTPError as e:
        raise Problem(f"HTTP error ({type(e).__name__}) fetching the file from Buxfer. {NOT_SAVED}") from None
    except pacing.BusyError as e:
        raise BuxferError(f"{e} {NOT_SAVED}") from None
    if r.status_code in (301, 302, 303, 307, 308, 401, 403):  # to the sign-in page, though its type says CSV
        raise SessionError(f"Buxfer website session has expired. {NOT_SAVED} " + SIGN_IN_MESSAGE)
    if r.status_code != 200:
        raise BuxferError(f"Buxfer didn't return the file (HTTP {r.status_code}). {NOT_SAVED}")
    return r.body
