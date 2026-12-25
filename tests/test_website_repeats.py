"""save_repeat and delete_repeat (docs/ADR/0004), over a fake Buxfer that answers HTTP requests."""
import calendar
import datetime
import json
import urllib.parse
from html import escape
from unittest.mock import patch

import httpx
import pytest

from buxfer_mcp import apix, credentials, write_policy

from test_hardening import call, log  # noqa: F401 (log is a fixture)

pytestmark = pytest.mark.usefixtures("allow_writes")

TODAY = datetime.date.today()
LIMIT = "BUXFER_WRITE_REPEATS"


def month_on(n, day=15):
    """The 15th (or another day), n months from this one."""
    y, m = divmod(TODAY.year * 12 + TODAY.month - 1 + n, 12)
    return datetime.date(y, m + 1, min(day, calendar.monthrange(y, m + 1)[1]))


NEXT, LATER, LAST = month_on(1), month_on(2), month_on(3)
SAMPLE, LIVE = {"id": 11, "name": "Sample Account", "balance": 5}, {"id": 12, "name": "Live Account", "balance": 6}
UNITS = {"0": "day", "1": "week", "2": "month", "3": "year"}


def repeat(i=5, **extra):
    """A monthly repeat as /apix/reminders has it."""
    return {"id": i, "name": "Rent", "description": "Rent", "type": "expense", "transactionType": "expense", "amount": 100,
            "accountId": 11, "account": dict(SAMPLE), "tags": [{"id": 1, "name": "Sample"}], "periodUnit": "month",
            "periodSize": 1, "startDate": str(NEXT), "stopDate": None, "nextExecution": str(NEXT),
            "numDaysForDueDate": 9, **extra}


def transfer(i=6, **extra):
    r = repeat(i, type="transfer", transactionType="transfer", fromAccount=dict(SAMPLE), toAccount=dict(LIVE), **extra)
    return {k: v for k, v in r.items() if k not in ("account", "accountId")}


def without(r, *keys):
    return {k: v for k, v in r.items() if k not in keys}


class Site:
    def __init__(self, *repeats):
        self.repeats = {str(r["id"]): r for r in repeats}
        self.skipped, self.ticked = {}, {}       # repeat id -> dates skipped; the boxes its form has ticked
        self.requests, self.posts, self.form = [], [], {}
        self.fail = lambda site, path, n: None   # -> a response instead of the usual one (n: posts so far)
        self.after_post = lambda site, form: None
        self.calendar_link = lambda i, d: f"/reminder?id={i}&eventDate={d}"
        self.modes = ("event", "schedule_future", "schedule_event")

    def dates(self, i, offset):
        r = self.repeats[i]
        if not r["nextExecution"]:
            return []
        d = month_on(offset)
        on = not r.get("stopDate") or d <= apix.parse_day(r["stopDate"])
        return [d] if d >= apix.parse_day(r["nextExecution"]) and on and d not in self.skipped.get(i, ()) else []

    def fields_html(self, fields, boxes=(), ticked=()):
        return ("".join(f'<input name="{k}" value="{escape(str(v))}">' for k, v in fields.items())
                + "".join(f'<input type="checkbox" name="{b}" value="on"{" checked" if b in ticked else ""}>' for b in boxes))

    def page(self, action, fields, boxes=(), ticked=(), extra=""):
        return {"status": "OK", "authToken": "tok",
                "html": f'<form action="{action}">{self.fields_html(fields, boxes, ticked)}{extra}</form>'}

    def answer(self, method, path, query, form):
        boxes = ("isAlertEnabled", "copyTransaction")
        if path == "/apix/reminders":
            return {"items": list(self.repeats.values())}
        if path == "/apix/accounts":
            return {"items": [SAMPLE, LIVE]}
        if path == "/apix/tags":
            return {"items": [{"id": 1, "name": "Sample"}, {"id": 2, "name": "Other"}]}
        if path == "/reminder/add":  # every account starts on a live one
            fields = {**dict.fromkeys(("description", "stopDate", "amount", "tagNames"), ""), "startDate": "1 Jan 2025",
                      "periodUnit": "2", "periodSize": "1", "customPeriodUnit": "2", "transactionType": "3",
                      "accountId": "12", "fromAccountId": "12", "toAccountId": "12", "reminderId": "", **self.form}
            return self.page("/w/reminder/save", {k: v for k, v in fields.items() if v is not None}, boxes)
        if path == "/reminder/edit":
            return self.page("/w/reminder/save", {"reminderId": query["id"], "eventDate": query["eventDate"],
                                                  "editMode": query["editMode"]}, boxes, self.ticked.get(query["id"], ()))
        if path == "/reminder/delete":
            fields = {"id": query["id"], "eventDate": query.get("eventDate") or self.repeats[query["id"]]["nextExecution"],
                      **self.form}
            radios = "".join(f'<input type="radio" name="editMode" value="{m}"{" checked" if m == "event" else ""}>'
                             for m in self.modes)
            return self.page("/w/reminder/delete", fields, extra=radios)
        if path == "/reminders":
            assert query["periodType"] == "month_current"
            links = [self.calendar_link(i, d) for i in self.repeats for d in self.dates(i, int(query["periodOffset"]))]
            return {"status": "OK", "html": "".join(f'<a href="{escape(x)}">x</a>' for x in ["/reminder/add", *links])}
        if path == "/w/reminder/save":
            self.create(form)
        elif path == "/w/reminder/delete":
            self.delete(form)
        else:
            raise AssertionError(path)
        self.after_post(self, form)
        return {"status": "OK", "html": "a whole page"}

    def create(self, f):
        i = str(max(map(int, self.repeats), default=0) + 100)
        kind = {str(v): k for k, v in apix.TYPE_CODES.items()}[f["transactionType"]]
        accounts = {str(a["id"]): a for a in (SAMPLE, LIVE)}
        r = repeat(int(i), name=f["description"], description=f["description"], type=kind, transactionType=kind,
                   amount=float(f["amount"]), tags=[{"name": t} for t in f.get("tagNames", "").split(",") if t],
                   periodUnit=UNITS[f["customPeriodUnit"] if f["periodUnit"] == "custom" else f["periodUnit"]],
                   periodSize=int(f["periodSize"]), startDate=str(apix.parse_day(f["startDate"])),
                   stopDate=str(apix.parse_day(f["stopDate"])) if f.get("stopDate") else None,
                   nextExecution=str(apix.parse_day(f["startDate"])))
        del r["account"], r["accountId"]
        for side in ("account", "fromAccount", "toAccount"):
            if f.get(f"{side}Id"):
                r[side] = accounts[f[f"{side}Id"]]
        self.repeats[i] = r
        self.ticked[i] = [b for b in ("isAlertEnabled", "copyTransaction") if b in f]

    def delete(self, f):
        r, date = self.repeats[f["id"]], apix.parse_day(f["eventDate"])
        first = date == apix.parse_day(r["nextExecution"])
        if f["editMode"] == "event":
            self.skipped.setdefault(f["id"], set()).add(date)
            if first:
                r = {**r, "startDate": str(LATER), "nextExecution": str(LATER)}
        else:
            r = None if first else {**r, "stopDate": str(date - datetime.timedelta(days=1))}
        if r:
            self.repeats[f["id"]] = r
        else:
            del self.repeats[f["id"]]

    async def handle(self, _transport, request):
        path, query = request.url.path, dict(request.url.params)
        self.requests.append(path)
        form = None
        if request.method == "POST":
            assert request.headers["x-requested-with"] and query["__mode"] == "async"
            form = dict(urllib.parse.parse_qsl((await request.aread()).decode(), keep_blank_values=True))
            assert form.pop("__authToken") == "tok"
            self.posts.append((path, form))
        failed = self.fail(self, path, len(self.posts))
        r = failed or httpx.Response(200, json=self.answer(request.method, path, query, form))
        r.request = request
        return r

    def call(self, name, **args):
        site = self

        async def send(transport, request):
            return await site.handle(transport, request)
        return call(name, args, [patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
                                 patch.object(credentials, "get_session", return_value="s=1")])

    def save(self, **args):
        return self.call("save_repeat", **{k: v for k, v in {**NEW, **args}.items() if v is not None})

    def remove(self, i="5", apply_to="this_and_future", **args):
        return self.call("delete_repeat", repeat_id=i, apply_to=apply_to, **args)


NEW = {"description": "Phone", "amount": 30, "period": "month", "start_date": str(NEXT), "account_id": "11"}


# === create ===

def test_create_an_expense_that_adds_its_transactions():
    site = Site(repeat())
    text, is_error = site.save(tags=["sample"], stop_date=str(LAST))
    assert not is_error and text.startswith("✅ Created"), text
    assert "Buxfer adds the transaction by itself on each date" in text and "ID: 105" in text and "Source: Buxfer website" in text
    (path, form), = site.posts
    assert path == "/w/reminder/save" and form == {
        "description": "Phone", "startDate": NEXT.strftime("%d %b %Y"), "periodUnit": "2", "periodSize": "1",
        "customPeriodUnit": "2", "stopDate": LAST.strftime("%d %b %Y"), "amount": "30.00", "transactionType": "3",
        "accountId": "11", "fromAccountId": "", "toAccountId": "", "tagNames": "Sample", "reminderId": "",
        "copyTransaction": "on"}
    assert site.repeats["5"] == repeat()


def test_a_reminder_only_and_an_email():
    site = Site()
    text, _ = site.save(auto_add=False, email_alert=True, stop_date="never")
    form = site.posts[0][1]
    assert "copyTransaction" not in form and form["isAlertEnabled"] == "on" and form["stopDate"] == ""
    assert text.startswith("✅") and "reminder only" in text and "emails the person" in text


@pytest.mark.parametrize("period, every, posted", [
    ("day", 1, ("0", "0", "1")), ("Week", "2", ("custom", "1", "2")), ("year", "", ("3", "3", "1")), ("month", 31, ("custom", "2", "31"))])
def test_how_often(period, every, posted):
    site = Site()
    text, _ = site.save(period=period, every=every)
    form = site.posts[0][1]
    assert (form["periodUnit"], form["customPeriodUnit"], form["periodSize"]) == posted and text.startswith("✅"), text


@pytest.mark.parametrize("args, posted", [
    ({"from_account_id": "11", "to_account_id": "12"}, ("", "11", "12")),
    ({"account_name": "sample account", "to_account_id": "12"}, ("", "11", "12")),
    ({"to_account_id": "12"}, ("", "", "12"))])
def test_a_transfer_shows_both_accounts(args, posted):
    site = Site()
    text, _ = site.save(transaction_type="transfer", account_id=None, **args)
    form = site.posts[0][1]
    assert (form["accountId"], form["fromAccountId"], form["toAccountId"]) == posted and form["transactionType"] == "6"
    source = '"Sample Account"' if posted[1] else "Unknown"
    assert text.startswith("✅") and f'Account: {source} --> "Live Account"' in text, text


@pytest.mark.parametrize("args, said", [
    ({"apply_to": "one_date"}, "arguments it doesn't take"), ({"repeat_id": "5"}, "arguments it doesn't take"),
    ({"period": "fortnight"}, "`period`"), ({"period": None}, "`period`"), ({"every": 0}, "`every`"), ({"every": 32}, "`every`"),
    ({"amount": 0}, "more than 0"), ({"amount": -5}, "more than 0"), ({"amount": ""}, "`amount`"),
    ({"description": " "}, "description is required"),
    ({"start_date": str(TODAY - datetime.timedelta(days=2))}, "in the past"), ({"start_date": "soon"}, "YYYY-MM-DD"),
    ({"stop_date": str(TODAY)}, "stop_date is before"), ({"account_id": None}, "Give account_id"),
    ({"account_name": "Sample Account"}, "not both"), ({"to_account_id": "12"}, "only for transfers"),
    ({"account_id": "99"}, "No account with id"),
    ({"transaction_type": "transfer", "to_account_id": "11"}, "two different accounts"),
    ({"transaction_type": "transfer", "from_account_id": "12"}, "source once"),
    ({"transaction_type": "transfer", "account_id": None}, "A transfer needs"),
    ({"transaction_type": "loan"}, "`transaction_type`"), ({"tags": ["Nope"]}, "No tag named")])
def test_create_refuses_what_does_not_fit(args, said):
    """ADR 0004, check 2."""
    site = Site()
    text, is_error = site.save(**args)
    assert is_error and said in text and site.posts == [], text


@pytest.mark.parametrize("form", [
    {"accountId": None}, {"toAccountId": None}, {"tagNames": None}, {"reminderId": "5"}, {"editMode": "schedule_event"}])
def test_create_stops_when_the_form_is_not_as_expected(form):
    """Check 9."""
    site = Site()
    site.form = form
    text, is_error = site.save()
    assert is_error and "nothing was changed" in text and site.posts == [], text


def test_create_stops_without_the_check_boxes_or_our_choice():
    for old, new in (("copyTransaction", "autoAdd"), ('<input name="periodUnit" value="2">',
                                                      '<select name="periodUnit"><option value="monthly">Month</option></select>')):
        site = Site()
        real = site.answer

        def answer(method, path, query, form):
            body = real(method, path, query, form)
            return {**body, "html": body["html"].replace(old, new)} if path == "/reminder/add" else body
        site.answer = answer
        text, is_error = site.save()
        assert is_error and "nothing was changed" in text and site.posts == [], text


def add_another(site, form):
    site.repeats["900"] = repeat(900, description="Elsewhere")


def lose_the_new_one(site, form):
    del site.repeats[max(site.repeats, key=int)]


def change_another(site, form):
    site.repeats["5"]["amount"] = 7


def save_differently(site, form):
    site.repeats["105"].update(amount=31, account=LIVE)


@pytest.mark.parametrize("what, said", [
    (lose_the_new_one, "isn't in Buxfer's list"), (add_another, "2 new ones, not one"),
    (change_another, "Another one changed"), (save_differently, "Not saved as asked: amount, account"),
    (lambda s, f: s.ticked.update({"105": []}), "Not saved as asked: auto_add")])
def test_create_that_does_not_read_back_is_a_warning(log, what, said):
    """Check 10."""
    site = Site(repeat())
    site.after_post = what
    text, is_error = site.save()
    assert not is_error and text.startswith("⚠️") and "Don't send it again" in text and said in text, text
    assert len(site.posts) == 1 and log()[0]["result"] == "check"


@pytest.mark.parametrize("path", ["/apix/reminders", "/reminder/edit"])
def test_create_that_cannot_be_read_back_is_a_warning(path):
    site = Site(repeat())
    site.fail = lambda s, p, n: httpx.Response(502, text="bad") if n and p == path else None
    text, is_error = site.save()
    assert not is_error and text.startswith("⚠️ Buxfer accepted this") and "Don't send it again" in text and len(site.posts) == 1


def test_wrong_fields_are_pointed_out_even_when_the_boxes_cannot_be_read():
    site = Site()
    site.after_post = lambda s, f: s.repeats["100"].update(amount=31, account=LIVE)
    site.fail = lambda s, p, n: httpx.Response(502, text="bad") if p == "/reminder/edit" else None
    text, _ = site.save()
    assert text.startswith("⚠️") and "Not saved as asked: amount, account." in text and "by itself couldn't be read" in text, text


def test_a_hidden_field_beside_a_check_box_is_not_a_tick():
    site = Site()
    real = site.fields_html
    site.fields_html = lambda *a, **k: '<input type="hidden" name="copyTransaction" value="0">' + real(*a, **k)
    assert "reminder only" in site.save(auto_add=False)[0] and "copyTransaction" not in site.posts[0][1]
    assert "by itself on each date" in site.save()[0] and site.posts[1][1]["copyTransaction"] == "on"


def test_a_write_without_a_clear_answer_says_so(log):
    for go in (lambda s: s.save(), lambda s: s.remove()):
        site = Site(repeat())
        site.fail = lambda s, p, n: httpx.Response(502, text="bad") if p.startswith("/w/") else None
        text, is_error = go(site)
        assert is_error and "may or may not have gone through" in text and "list_repeats" in text and len(site.posts) == 1
    assert [e["result"] for e in log()] == ["error", "error"]


def test_a_twin_is_pointed_out():
    site = Site(repeat())
    text, _ = site.save(description="Rent", amount=100, start_date=str(LATER))
    assert text.startswith("✅") and "was there already" in text and "ID: 5 " in text
    assert "was there already" not in Site(repeat()).save()[0]


# === limits ===

@pytest.mark.parametrize("value, create, delete", [
    ("rent", False, True), ("Ph*", True, False), ("5", False, True), ("Phone, 5", True, True), ("all", True, True),
    ("105", False, False)])
def test_the_repeat_limit(monkeypatch, value, create, delete):
    """Checks 3 and 4."""
    monkeypatch.setenv(LIMIT, value)
    site = Site(repeat())
    text, _ = site.save()
    assert text.startswith("✅" if create else "🔒") and len(site.posts) == create, text
    if not create:
        assert LIMIT in text and '"Phone"' in text and ("lists only ids" in text) == value.isdigit()
    site = Site(repeat())
    text, _ = site.remove()
    assert text.startswith("🗑️" if delete else "🔒") and len(site.posts) == delete, text


def test_a_name_allows_every_repeat_that_has_it_and_digits_are_an_id(monkeypatch):
    monkeypatch.setenv(LIMIT, "Rent, 2026")
    for i in ("5", "7"):
        assert Site(repeat(5), repeat(7)).remove(i)[0].startswith("🗑️")
    assert Site().save(description="2026")[0].startswith("🔒")


def test_both_names_must_be_allowed_when_buxfer_gives_two(monkeypatch):
    monkeypatch.setenv(LIMIT, "Rent")
    assert Site(repeat(name="Other")).remove()[0].startswith("🔒")


@pytest.mark.parametrize("setting, value, r, args", [
    ("BUXFER_WRITE_ACCOUNTS", "Live*", repeat(), {}),
    ("BUXFER_WRITE_ACCOUNTS", "Sample*", transfer(5), {"transaction_type": "transfer", "to_account_id": "12"}),
    ("BUXFER_WRITE_ACCOUNTS", "12", transfer(5), {"transaction_type": "transfer", "to_account_id": "12"}),
    ("BUXFER_WRITE_TAGS", "Other", repeat(), {"tags": ["Sample"]})])
def test_account_and_tag_limits(monkeypatch, setting, value, r, args):
    """Checks 5 and 6."""
    monkeypatch.setenv(setting, value)
    for text, is_error in (Site(r).save(**args), Site(r).remove()):
        assert is_error and text.startswith("🔒") and setting in text, text


@pytest.mark.parametrize("setting, value, r", [
    ("BUXFER_WRITE_ACCOUNTS", "11", {k: v for k, v in repeat().items() if k not in ("account", "accountId")}),
    ("BUXFER_WRITE_ACCOUNTS", "11", repeat(accountId="x")),
    ("BUXFER_WRITE_ACCOUNTS", "11", repeat(toAccount={"name": "Live Account"})),
    ("BUXFER_WRITE_ACCOUNTS", "11", repeat(type="transfer")),
    ("BUXFER_WRITE_ACCOUNTS", "11", {**transfer(5, targetAccountId=12), "toAccount": None}),
    # the other side isn't there at all, or is somewhere we don't look
    ("BUXFER_WRITE_ACCOUNTS", "11", without(transfer(5), "toAccount")),
    ("BUXFER_WRITE_ACCOUNTS", "11", without(transfer(5, destination=dict(LIVE)), "toAccount")),
    ("BUXFER_WRITE_ACCOUNTS", "11", repeat(transactionType="transfer", targetAccountId=12)),
    ("BUXFER_WRITE_ACCOUNTS", "11", without(repeat(targetAccountId=12), "type", "transactionType")),
    ("BUXFER_WRITE_TAGS", "Sample", repeat(tags=[{"id": 1}])), ("BUXFER_WRITE_TAGS", "Sample", repeat(tags="Sample")),
    ("BUXFER_WRITE_TAGS", "Sample", {k: v for k, v in repeat().items() if k != "tags"})])
def test_what_cannot_be_read_is_not_allowed(monkeypatch, setting, value, r):
    monkeypatch.setenv(setting, value)
    site = Site(r)
    text, _ = site.remove()
    assert text.startswith("🔒") and "couldn't be read" in text and setting in text and site.posts == [], text


def test_the_limits_allow_what_they_name(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample")
    one_sided = {**transfer(6), "toAccount": None}
    for i, r in (("5", repeat()), ("6", one_sided), ("5", repeat(tags=[]))):
        assert Site(r).remove(i)[0].startswith("🗑️")
    assert Site().save(tags=["Sample"])[0].startswith("✅")


def test_writes_and_deletes_can_be_off(monkeypatch):
    """Check 7."""
    monkeypatch.setenv("BUXFER_ALLOW_DELETE", "no")
    site = Site(repeat())
    for args in ({}, {"apply_to": "one_date", "date": str(NEXT)}):
        text, _ = site.remove(**args)
        assert text.startswith("🔒") and "BUXFER_ALLOW_DELETE is no" in text
    assert site.requests == [] and site.save()[0].startswith("✅")
    monkeypatch.setenv("BUXFER_WRITES", "transactions, rules")
    site = Site(repeat())
    assert "repeats writes are off" in site.save()[0] and "repeats writes are off" in site.remove()[0]
    assert site.requests == []


def test_an_empty_or_misspelled_repeat_limit_stops_every_tool(monkeypatch):
    """Check 8."""
    monkeypatch.setenv(LIMIT, " ")
    text, is_error = call("list_accounts", {})
    assert is_error and f"{LIMIT} is empty" in text
    monkeypatch.delenv(LIMIT)
    monkeypatch.setenv("BUXFER_WRITE_REPEAT", "Rent")
    text, is_error = call("list_accounts", {})
    assert is_error and '"BUXFER_WRITE_REPEAT" isn\'t a setting' in text and LIMIT in text


# === delete ===

def test_delete_from_the_next_date():
    site = Site(repeat(), repeat(7))
    text, is_error = site.remove()
    assert not is_error and text.startswith("🗑️ Deleted the repeating transaction") and '"Rent"' in text
    assert site.posts == [("/w/reminder/delete", {"id": "5", "eventDate": str(NEXT), "editMode": "schedule_future"})]
    assert list(site.repeats) == ["7"] and "/reminders" not in site.requests


def test_end_from_a_later_date():
    site = Site(repeat())
    text, _ = site.remove(date=str(LATER))
    assert text.startswith(f"🗑️ Ended the repeating transaction before {LATER}") and "Now:" in text, text
    assert site.posts[0][1] == {"id": "5", "eventDate": str(LATER), "editMode": "schedule_future"}


@pytest.mark.parametrize("date", [NEXT, LATER])
def test_skip_one_date(date):
    site = Site(repeat())
    text, _ = site.remove(apply_to="one_date", date=str(date))
    assert text.startswith(f"🗑️ Skipped {date}. The next date is {LATER if date == NEXT else NEXT} ("), text
    assert "couldn't be compared" not in text
    assert site.posts[0][1]["editMode"] == "event" and site.skipped == {"5": {date}}


def test_the_calendars_own_way_of_writing_a_date_is_sent_back():
    site = Site(repeat())
    site.calendar_link = lambda i, d: f"https://www.buxfer.com/reminder?eventDate={d:%d+%b+%Y}&id={i}"
    assert site.remove(date=str(LATER))[0].startswith("🗑️ Ended")
    assert site.posts[0][1]["eventDate"] == LATER.strftime("%d %b %Y")


@pytest.mark.parametrize("args, said", [
    ({"apply_to": "one_date"}, "needs date"), ({"apply_to": "all"}, "`apply_to`"), ({"apply_to": None}, "`apply_to`"),
    ({"apply_to": "schedule_event"}, "`apply_to`"),
    ({"i": "x"}, "is a number"), ({"i": "8"}, "No repeating transaction with id 8"),
    ({"date": str(TODAY - datetime.timedelta(days=40))}, "before the next date"),
    ({"date": str(LATER + datetime.timedelta(days=1))}, "doesn't show"),
    ({"date": str(month_on(13))}, "more than 12 months"), ({"date": "tomorrow"}, "YYYY-MM-DD")])
def test_delete_refuses_a_wrong_date_or_choice(args, said):
    """Checks 1, 2 and 11."""
    site = Site(repeat())
    text, is_error = site.remove(**args)
    assert is_error and said in text and site.posts == [], text


@pytest.mark.parametrize("break_it", [
    lambda s: setattr(s, "fail", lambda site, p, n: httpx.Response(200, text="<html>") if p == "/reminders" else None),
    lambda s: setattr(s, "calendar_link", lambda i, d: f"/reminder/{i}/{d}"),
    lambda s: setattr(s, "calendar_link", lambda i, d: f"/reminder?id={i}&eventDate=x"),
    lambda s: setattr(s, "calendar_link", lambda i, d: f"/reminder?id=99&eventDate={d}")])
def test_without_a_calendar_only_the_next_date_works(break_it):
    """Check 11."""
    for apply_to in ("one_date", "this_and_future"):
        site = Site(repeat())
        break_it(site)
        text, is_error = site.remove(apply_to=apply_to, date=str(LATER))
        assert is_error and site.posts == [], text
    site = Site(repeat())
    break_it(site)
    assert site.remove(date=str(NEXT))[0].startswith("🗑️ Deleted")


@pytest.mark.parametrize("link", [lambda i, d: f"/reminder/{i}/{d}", lambda i, d: f"/reminder?id={i}&eventDate=x"])
def test_a_skip_that_the_calendar_cannot_confirm_says_so(link):
    site = Site(repeat())
    site.calendar_link = link
    text, _ = site.remove(apply_to="one_date", date=str(NEXT))
    assert len(site.posts) == 1 and "calendar" in text and "⚠️" in text, text


def test_skipping_the_last_date_says_that_none_is_left():
    site = Site(repeat(stopDate=str(NEXT)))
    site.after_post = put_back(nextExecution=None)
    site.dates = lambda i, offset: [] if site.posts or offset != 1 else [NEXT]
    assert "It was the last one" in site.remove(apply_to="one_date", date=str(NEXT))[0]
    site = Site(repeat())  # but one without a stop date should go on
    site.after_post = put_back(nextExecution=None)
    site.dates = lambda i, offset: [] if site.posts or offset != 1 else [NEXT]
    assert site.remove(apply_to="one_date", date=str(NEXT))[0].startswith("⚠️")


def test_a_repeat_without_a_next_date_is_left_alone():
    text, is_error = Site(repeat(nextExecution=None)).remove()
    assert is_error and "no next date" in text


@pytest.mark.parametrize("form, modes", [
    ({"id": "7"}, None), ({"eventDate": str(LATER)}, None), ({"eventDate": ""}, None), ({}, ()), ({}, ("event", "schedule_event"))])
def test_delete_stops_when_the_form_is_not_as_expected(form, modes):
    """Check 9."""
    site = Site(repeat())
    site.form = form
    if modes is not None:
        site.modes = modes
    text, is_error = site.remove()
    assert is_error and "nothing was changed" in text and site.posts == [], text


def restore(site, form):
    site.repeats["5"], site.skipped = repeat(), {}


def drop(site, form):
    site.repeats.pop("5", None)


def skip_more(site, form):
    site.skipped = {"5": {LATER, LAST}}


def put_back(**extra):
    return lambda site, form: site.repeats.update({"5": {**site.repeats["5"], **extra}})


@pytest.mark.parametrize("args, what, said", [
    ({}, restore, "still shows a date"),
    ({"date": str(LATER)}, restore, "still shows a date"),
    ({"date": str(LATER)}, drop, "whole repeating transaction is gone"),
    ({"date": str(LATER)}, put_back(amount=1), "other details"),
    ({"date": str(LATER)}, put_back(nextExecution=str(TODAY)), "other dates"),
    ({"apply_to": "one_date", "date": str(NEXT)}, restore, "still shows a date"),
    ({"apply_to": "one_date", "date": str(NEXT)}, drop, "whole repeating transaction is gone"),
    ({"apply_to": "one_date", "date": str(LATER)}, skip_more, "other dates"),
    ({"apply_to": "one_date", "date": str(LATER)}, put_back(amount=1), "other details"),
    ({"apply_to": "one_date", "date": str(NEXT)}, put_back(nextExecution=None), "other dates"),
    ({"apply_to": "one_date", "date": str(NEXT)}, put_back(nextExecution=str(LAST)), "other dates"),
    ({"apply_to": "one_date", "date": str(NEXT)}, lambda s, f: s.skipped.update({"5": {LATER}}), "other dates"),
    ({"date": str(month_on(4))}, put_back(stopDate=str(NEXT)), "other dates"),  # ended too early
    ({}, lambda s, f: s.repeats["7"].update(amount=1), "other repeating transactions changed"),
    ({}, lambda s, f: s.repeats.pop("7"), "Another one is gone")])
def test_delete_that_does_not_read_back_is_a_warning(log, args, what, said):
    """Check 10."""
    site = Site(repeat(), repeat(7))
    site.after_post = what
    text, is_error = site.remove(**args)
    assert not is_error and text.startswith("⚠️") and "Don't send it again" in text and said in text, text
    assert len(site.posts) == 1 and log()[0]["result"] == "check"


def test_delete_that_cannot_be_read_back_is_a_warning():
    for path, args in (("/apix/reminders", {}), ("/reminders", {"apply_to": "one_date", "date": str(NEXT)})):
        site = Site(repeat())
        site.fail = lambda s, p, n: httpx.Response(302, headers={"location": "/login"}) if n and p == path else None
        text, is_error = site.remove(**args)
        assert not is_error and text.startswith("⚠️ Buxfer accepted this") and len(site.posts) == 1, text


def test_an_ended_repeat_may_stay_in_the_list():
    site = Site(repeat())
    site.after_post = lambda s, f: s.repeats.update({"5": repeat(nextExecution=None, stopDate=str(TODAY))})
    site.dates = lambda i, offset: []
    assert site.remove()[0].startswith("🗑️ Deleted all dates to come")


def test_changes_that_happen_by_themselves_are_not_reported():
    site = Site(repeat(), repeat(7))
    site.after_post = lambda s, f: s.repeats["7"].update(numDaysForDueDate=8, account={**SAMPLE, "balance": 99})
    assert site.remove()[0].startswith("🗑️")


# === the log ===

def test_the_audit_log_holds_no_name_amount_or_date(log):
    """Check 12."""
    site = Site(repeat())
    site.save()
    site.remove(date=str(LATER), apply_to="one_date")
    created, deleted = log()
    assert (created["tool"], created["action"], created["ids"], created["result"]) == ("save_repeat", "create", ["105"], "ok")
    assert (deleted["action"], deleted["apply_to"], deleted["ids"], deleted["result"]) == ("delete", "one_date", ["5"], "ok")
    text = json.dumps([{k: v for k, v in e.items() if k != "time"} for e in (created, deleted)])
    assert not any(x in text for x in ("Phone", "Rent", "30", "100", str(NEXT), str(LATER), "Sample"))


# === list_repeats ===

def test_list_shows_both_accounts_of_a_transfer_and_no_amount():
    text, _ = Site(transfer(6), repeat(7, amount=None), repeat(8, amount="")).call("list_repeats")
    assert '"Sample Account" --> "Live Account"' in text and text.count("Amount: no amount") == 2
    found, _ = Site(transfer(6), repeat(7)).call("list_repeats", search="live acc")
    assert "ID: 6 " in found and "ID: 7 " not in found


def test_a_limit_entry_with_a_line_break_in_the_name_does_not_match(monkeypatch):
    monkeypatch.setenv(LIMIT, "Rent*")
    with pytest.raises(write_policy.PolicyError):
        write_policy.check_repeat("5", ["Rent\nOther"])
