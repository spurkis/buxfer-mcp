"""Buxfer's budget pages: a tag's entries, their edit form and the Add Budget wizard. See docs/website-api.md, "Budgets"."""
import calendar
import datetime
import re
import urllib.parse
from html.parser import HTMLParser

from .. import apix, forms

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
    start, until = apix.parse_day(texts[-3]), texts[-2]
    if not start or start != apix.parse_day(edit["eventDate"]):
        raise ValueError
    last = None if until == "forever" else start if until == "never" else apix.parse_day(until)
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
        raise apix.BuxferError("Buxfer's list of this budget's entries isn't as expected; the website may have changed") from None
    return sorted(entries, key=lambda e: e["start"])


async def fetch_budget_entries(tag_id):
    """The entries of a tag's budget, oldest first. None for the general error that Buxfer gives for a tag without
    one: by itself that proves little, as a real fault may look the same."""
    body = await apix.site_request("GET", BUDGET_EDIT, {"tagId": tag_id})
    if body.get("status") != "OK":
        message = str(body.get("mesg") or "").strip()
        if message == NO_BUDGET:
            return None
        if apix.asks_to_sign_in(message):
            raise apix.SessionError("Buxfer refused the website session. " + apix.SIGN_IN_MESSAGE)
        raise apix.BuxferError(f"Buxfer {BUDGET_EDIT} returned an error", says=message)
    return parse_budget_list(body.get("html"))


NO_ACCOUNT = "0"  # the edit form's value for "No account"


async def fetch_budget_edit(entry, tag_id, date, mode):
    """An entry's edit form for one of its periods: (token, action, fields, html, details), where details is what only
    this form has: {"type", "account_id" ("0" for none), "account"}. BuxferError when the form isn't for this entry, or
    its account can't be told. A blank account, with nothing selected and no choice for none, is a budget for all accounts.
    An id that isn't among the choices is an archived account's: "account" is then ""."""
    token, action, fields, html = await apix.get_form_page(BUDGET_EDIT, {
        "id": entry["budget_id"], "eventId": entry["event_id"], "eventDate": date.isoformat(), "editMode": mode})
    try:
        amount = float(str(fields.get("budgetedAmount")).replace(",", ""))
    except ValueError:
        amount = None
    if (str(action).split("?")[0] != BUDGET_SAVE or fields.get("budgetId") != entry["budget_id"]
            or fields.get("tagId") != str(tag_id) or apix.parse_day(fields.get("eventDate")) != date
            or amount is None or abs(amount - entry["amount"]) > 0.005
            or fields.get("inputType") not in ("expense", "income")):
        raise apix.BuxferError("Buxfer's edit form for a budget entry isn't as expected; nothing was changed")
    choices, account = forms.parse_choices(html).get("accountId", ()), fields.get("accountId")
    if account == "" and choices and not any(on or value in ("", NO_ACCOUNT) for value, _, on in choices):
        account, choices = NO_ACCOUNT, [(NO_ACCOUNT, "", True)]  # how a budget saved for all accounts came back live
    elif (account and NO_ACCOUNT in [value for value, *_ in choices]
          and not any(on or value == account for value, _, on in choices)):
        choices = [(account, "", True)]  # how one on an archived account did: only the field has the account
    chosen = [(value, label) for value, label, on in choices if on]
    if len(chosen) != 1 or not chosen[0][0].isdecimal() or chosen[0][0] != account:
        raise apix.BuxferError("The account of a budget entry can't be told from Buxfer's edit form; nothing was changed")
    return token, action, fields, html, {"type": fields["inputType"], "account_id": chosen[0][0], "account": chosen[0][1]}


async def fetch_budget_details(entry, tag_id):
    """What only an entry's edit form has: {"type", "account_id", "account"}. See fetch_budget_edit."""
    return (await fetch_budget_edit(entry, tag_id, entry["start"], "schedule_future"))[-1]


async def fetch_budget_start():
    """The start that Buxfer's Add Budget wizard gives a new budget: the first of this month."""
    _, action, fields = await apix.get_form(BUDGET_ADD)
    start = apix.parse_day(fields.get("startDate"))
    if str(action).split("?")[0] != BUDGET_ADD or not start:
        raise apix.BuxferError("Buxfer's form for a new budget isn't as expected; nothing was changed")
    return start


async def fetch_budget_form(choices):
    """The wizard's last step, with these choices made: (token, action, fields, html). None when it answers with
    something else, as it does for a tag that has a budget: then it shows that budget's list."""
    body = await apix.site_request("GET", BUDGET_ADD, {"isRolledOver": "false", "isTagPreselected": "false", "accountId": "",
                                                   "stage": "accountId", "previousStage": "budgetedAmount", **choices})
    action, fields = forms.parse_form(body.get("html"))
    if body.get("status") != "OK" or str(action).split("?")[0] != BUDGET_SAVE or not body.get("authToken"):
        return None
    return body["authToken"], action, fields, body["html"]


async def offers_new_budget(tag_name):
    """Whether the wizard would let this tag have a new budget, which it does only when it has none. Changes nothing."""
    return await fetch_budget_form({"startDate": datetime.date.today().replace(day=1).isoformat(), "inputType": "expense",
                                    "tagName": tag_name, "periodUnit": "2", "budgetedAmount": "1.00"}) is not None
