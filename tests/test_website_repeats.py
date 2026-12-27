"""save_repeat and delete_repeat (docs/ADR/0004), over a fake Buxfer that answers HTTP requests."""
import calendar
import datetime
import json
import urllib.parse
from html import escape

import httpx
import pytest

from buxfer_mcp import apix, tools, write_policy

from support import answering, call, signed_in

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
    return {"id": i, "name": "Rent", "description": "Rent", "type": "expense", "transactionType": 3, "amount": 100,
            "accountId": 11, "account": dict(SAMPLE), "tags": [{"id": 1, "name": "Sample"}], "periodUnit": "month",
            "periodSize": 1, "startDate": str(NEXT), "stopDate": None, "nextExecution": str(NEXT),
            "numDaysForDueDate": 9, **extra}


def transfer(i=6, **extra):
    r = repeat(i, **{"type": "transfer", "transactionType": 6, "fromAccountId": 11, "toAccountId": 12,
                     "fromAccount": dict(SAMPLE), "toAccount": dict(LIVE), **extra})
    return {k: v for k, v in r.items() if k not in ("account", "accountId")}


NO_ACCOUNT = {"id": 0, "name": "None"}  # what Buxfer has on the empty side of a one-sided transfer, beside a null id
EMPTY_TO = {"toAccountId": None, "toAccount": NO_ACCOUNT}


def without(r, *keys):
    return {k: v for k, v in r.items() if k not in keys}


class Site:
    """Keeps repeats as Buxfer does: skipping a later date splits one into parts under the same id. The list shows only
    the first part, the calendar shows them all, and a delete acts on the part that has its date."""

    def __init__(self, *repeats):
        self.repeats = {str(r["id"]): r for r in repeats}
        self.parts = {i: [self.schedule(r)] for i, r in self.repeats.items()}  # every repeat here is monthly
        self.endless = {i for i, r in self.repeats.items() if not r.get("stopDate")}
        self.part_fields = {}                    # what the edit form has for a date's part, when not the list's
        self.own = {}                            # (repeat id, date) -> what a change gave that date
        self.ticked = {}                         # repeat id -> the boxes its form has ticked
        self.year = TODAY.year                   # the edit form leaves this one out of its dates
        self.requests, self.posts, self.form = [], [], {}
        self.fail = lambda site, path, n: None   # -> a response instead of the usual one (n: posts so far)
        self.after_post = lambda site, form: None
        self.calendar_link = lambda i, d: f"/reminder?id={i}&eventDate={d}"
        self.modes = None                        # the delete form's choices, when not the usual ones

    @staticmethod
    def schedule(r):
        first, stop = apix.parse_day(r.get("nextExecution")), apix.parse_day(r.get("stopDate"))
        dates = [month_on(n) for n in range(30)] if first else []
        return [d for d in dates if d >= first and (not stop or d <= stop)]

    def set_parts(self, i, parts):
        """Keep these parts, and list the first one as Buxfer does."""
        i, parts = str(i), [p for p in parts if p]
        self.parts[i] = parts
        if not parts:
            self.repeats.pop(i, None)
            return
        dates = parts[0]
        after_last = (dates[-1] + datetime.timedelta(days=31)).replace(day=15)
        stop = (None if len(parts) == 1 and i in self.endless else
                dates[0] if len(dates) == 1 else after_last - datetime.timedelta(days=1))
        self.repeats[i] = {**self.repeats[i], "startDate": str(dates[0]), "nextExecution": str(dates[0]),
                           "stopDate": stop and str(stop)}

    def dates(self, i, offset):
        return [d for part in self.parts.get(i, ()) for d in part if (d.year, d.month) == (month_on(offset).year, month_on(offset).month)]

    def form_day(self, date):
        return f"{date:%d %b}" if date.year == self.year else f"{date:%d %b %Y}"

    def fields_html(self, fields, boxes=(), ticked=()):
        return ("".join(f'<input type="hidden" name="{k}" value="{escape(str(v))}">' for k, v in fields.items())
                + "".join(f'<input type="checkbox" name="{b}" value="on"{" checked" if b in ticked else ""}>' for b in boxes))

    def page(self, action, fields, boxes=(), ticked=(), extra=""):
        return {"status": "OK", "authToken": "tok",
                "html": f'<form action="{action}">{self.fields_html(fields, boxes, ticked)}{extra}</form>'}

    def answer(self, method, path, query, form):
        boxes = ("isAlertEnabled", "copyTransaction")
        if path == "/apix/reminders":
            return {"items": [{**r, **self.own_of(i, r["nextExecution"])} for i, r in self.repeats.items()]}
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
            i, date = query["id"], query["eventDate"]
            r = {**self.repeats[i], **self.own_of(i, date)}
            part = next((p for p in self.parts[i] if apix.parse_day(date) in p), None)
            alone, last = part and len(part) == 1, part is self.parts[i][-1]
            # an account that the type doesn't use starts on a live one
            fields = {"reminderId": i, "eventDate": date, "eventId": "77", "editMode": "schedule_event" if alone else query["editMode"],
                      "description": r["description"], "transactionType": r["transactionType"],
                      **{f"{side}Id": r.get(f"{side}Id", 12) or "" for side in ("account", "fromAccount", "toAccount")},
                      "tagNames": ",".join(t["name"] for t in r["tags"]), "amount": "" if r["amount"] is None else r["amount"],
                      "startDate": self.form_day(apix.parse_day(date)),
                      "stopDate": "" if not part or last and i in self.endless else
                                  str(part[-1]) if query["editMode"] == "event" else self.form_day(part[-1]),
                      "periodUnit": "never" if alone else r.get("unit", "2")}
            if query["editMode"] == "schedule_future" and not alone:
                fields.update(periodSize=r["periodSize"], customPeriodUnit=r.get("custom", "2"))
            fields.update(self.part_fields)
            return self.page("/w/reminder/save", {k: v for k, v in fields.items() if v is not None}, boxes,
                             r.get("boxes", self.ticked.get(i, ())))
        if path == "/reminder/delete":
            fields = {"id": query["id"], "eventDate": query.get("eventDate") or self.repeats[query["id"]]["nextExecution"],
                      **self.form}
            date = apix.parse_day(fields["eventDate"])
            part = next((p for p in self.parts[query["id"]] if date in p), [date, None])
            modes = self.modes
            if modes is None:
                if len(part) == 1:  # its last date: no choice
                    return self.page("/w/reminder/delete", {**fields, "editMode": "event"})
                modes = ("event", "schedule_future") + (() if part[0] == date else ("schedule_event",))
            radios = "".join(f'<input type="radio" name="editMode" value="{m}"{" checked" if m == "event" else ""}>'
                             for m in modes)
            return self.page("/w/reminder/delete", fields, extra=radios)
        if path == "/reminders":
            assert query["periodType"] == "month_current"
            links = [self.calendar_link(i, d) for i in self.repeats for d in self.dates(i, int(query["periodOffset"]))]
            return {"status": "OK", "html": "".join(f'<a href="{escape(x)}">x</a>' for x in ["/reminder/add", *links])}
        if path == "/w/reminder/save":
            (self.edit if form.get("reminderId") else self.create)(form)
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
        r = repeat(int(i), name=f["description"], description=f["description"], type=kind, transactionType=int(f["transactionType"]),
                   amount=float(f["amount"]), tags=[{"name": t} for t in f.get("tagNames", "").split(",") if t],
                   periodUnit=UNITS[f["customPeriodUnit"] if f["periodUnit"] == "custom" else f["periodUnit"]],
                   periodSize=int(f["periodSize"]), startDate=str(apix.parse_day(f["startDate"])),
                   stopDate=str(apix.parse_day(f["stopDate"])) if f.get("stopDate") else None,
                   nextExecution=str(apix.parse_day(f["startDate"])))
        del r["account"], r["accountId"]
        for side in ("fromAccount", "toAccount") if kind == "transfer" else ("account",):
            r[side], r[f"{side}Id"] = accounts.get(f[f"{side}Id"], NO_ACCOUNT), int(f[f"{side}Id"] or 0) or None
        self.repeats[i] = r
        self.parts[i] = [self.schedule(r)]
        self.ticked[i] = [b for b in ("isAlertEnabled", "copyTransaction") if b in f]

    def own_of(self, i, date):
        return self.own.get((str(i), apix.parse_day(date)), {})

    def edit(self, f):
        """As the live probe of 2026-12-25 saw it: the id stays, a change reaches one part, and tags are shared."""
        i, date, day = f["reminderId"], apix.parse_day(f["eventDate"]), apix.parse_day(f["startDate"])
        at = next(n for n, p in enumerate(self.parts[i]) if date in p)
        part = self.parts[i][at]
        n = part.index(date)
        accounts = {str(a["id"]): a for a in (SAMPLE, LIVE)}
        kind = {str(v): k for k, v in apix.TYPE_CODES.items()}[f["transactionType"]]
        own = {"description": f["description"], "name": f["description"], "type": kind, "transactionType": int(f["transactionType"]),
               "amount": float(f["amount"]) if f["amount"] else None, "boxes": [b for b in ("isAlertEnabled", "copyTransaction") if b in f]}
        for side in ("account", "fromAccount", "toAccount"):
            own[side], own[f"{side}Id"] = accounts.get(f[f"{side}Id"], NO_ACCOUNT), int(f[f"{side}Id"] or 0) or None
        if f["editMode"] == "event":
            new = [part[:n], [day], part[n + 1:]]
            self.own[i, day] = own
        else:
            assert f["editMode"] == "schedule_future"
            dates, stop = part[n:], apix.parse_day(f["stopDate"])
            if at == len(self.parts[i]) - 1 and not stop:
                dates = [month_on(m) for m in range(30) if month_on(m) >= date]
                self.endless.add(i)
            elif at == len(self.parts[i]) - 1:
                self.endless.discard(i)
            dates = [d + (day - date) for d in dates]
            dates = [d for d in dates if not stop or d <= stop]
            own.update(periodSize=int(f["periodSize"]), unit=f["periodUnit"], custom=f["customPeriodUnit"],
                       periodUnit=UNITS[f["customPeriodUnit"] if f["periodUnit"] == "custom" else f["periodUnit"]])
            new = [part[:n], dates]
            self.own.update({(i, d): own for d in dates})
        tags = [{"name": t} for t in f["tagNames"].split(",") if t]
        self.repeats[i]["tags"] = tags
        self.set_parts(i, self.parts[i][:at] + new + self.parts[i][at + 1:])

    def delete(self, f):
        date, parts = apix.parse_day(f["eventDate"]), []
        for part in self.parts[f["id"]]:
            if date not in part:
                parts.append(part)
                continue
            n = part.index(date)
            parts += [part[:n], part[n + 1:]] if f["editMode"] == "event" else [part[:n]]
            if f["editMode"] != "event" and part == self.parts[f["id"]][-1]:
                self.endless.discard(f["id"])
        self.set_parts(f["id"], parts)

    async def handle(self, request):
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
        return call(name, args, [answering(self.handle), signed_in()])

    def save(self, **args):
        return self.call("save_repeat", **{k: v for k, v in {**NEW, **args}.items() if v is not None})

    def change(self, apply_to="this_and_future", date="", i="5", **args):
        return self.call("save_repeat", repeat_id=i, apply_to=apply_to, date=date, **args)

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
    source = '"Sample Account"' if posted[1] else "(none)"
    assert text.startswith("✅") and f'Account: {source} --> "Live Account"' in text, text


@pytest.mark.parametrize("args, said", [
    ({"apply_to": "one_date"}, "give its repeat_id"), ({"date": str(NEXT)}, "give its repeat_id"),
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
    for old, new in (("copyTransaction", "autoAdd"), ('<input type="hidden" name="periodUnit" value="2">',
                                                      '<select name="periodUnit"><option value="monthly">Month</option></select>')):
        site = Site()
        real = site.answer

        def answer(method, path, query, form):
            body = real(method, path, query, form)
            return {**body, "html": body["html"].replace(old, new)} if path == "/reminder/add" else body
        site.answer = answer
        text, is_error = site.save()
        assert is_error and "nothing was changed" in text and site.posts == [], text


@pytest.mark.parametrize("path, act", [
    ("/reminder/add", lambda s: s.save()), ("/reminder/edit", lambda s: s.change(amount=5)), ("/reminder/delete", lambda s: s.remove())])
def test_a_form_for_another_address_is_not_sent(path, act):
    site = Site(repeat())
    real = site.answer

    def answer(method, asked, query, form):
        body = real(method, asked, query, form)
        return {**body, "html": body["html"].replace('action="/w/reminder/', 'action="/w/other/')} if asked == path else body
    site.answer = answer
    text, is_error = act(site)
    assert is_error and "nothing was" in text.lower() and path in site.requests and site.posts == [], text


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
    ("BUXFER_WRITE_ACCOUNTS", "11", repeat(transactionType="swap", targetAccountId=12)),  # a type we don't know
    ("BUXFER_WRITE_ACCOUNTS", "11", repeat(type="investment", transactionType=3)),
    ("BUXFER_WRITE_ACCOUNTS", "11", transfer(5, targetAccountId=12, **EMPTY_TO)),
    ("BUXFER_WRITE_ACCOUNTS", "11", without(transfer(5, toAccount=NO_ACCOUNT), "toAccountId")),
    # the other side isn't there at all, or is somewhere we don't look
    ("BUXFER_WRITE_ACCOUNTS", "11", without(transfer(5), "toAccount", "toAccountId")),
    ("BUXFER_WRITE_ACCOUNTS", "11", without(transfer(5, destination=dict(LIVE)), "toAccount", "toAccountId")),
    ("BUXFER_WRITE_ACCOUNTS", "11", repeat(transactionType=6, targetAccountId=12)),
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
    to_none, from_none = transfer(6, **EMPTY_TO), transfer(6, toAccountId=11, toAccount=SAMPLE, fromAccountId=None,
                                                             fromAccount=NO_ACCOUNT)
    for i, r in (("5", repeat()), ("6", to_none), ("6", from_none), ("5", repeat(tags=[]))):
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
    assert site.posts[0][1]["editMode"] == "event" and len(site.posts) == 1
    assert ("still has the later dates" in text) == (date == LATER)  # the list now stops before the gap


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
    site.after_post = lambda s, f: s.repeats.update({"5": repeat(nextExecution=None, stopDate=str(NEXT))})
    assert "It was the last one" in site.remove(apply_to="one_date", date=str(NEXT))[0]
    site = Site(repeat())  # but one without a stop date should go on
    site.after_post = put_back(nextExecution=None)
    assert site.remove(apply_to="one_date", date=str(NEXT))[0].startswith("⚠️")


# --- a repeat in parts, after a later date was skipped ---

def in_parts(*gaps, stop=None):
    """A repeat with these months skipped."""
    site = Site(repeat(stopDate=stop and str(stop)))
    parts = [[]]
    for d in site.parts["5"][0]:
        if d in map(month_on, gaps):
            parts.append([])
        else:
            parts[-1].append(d)
    site.set_parts("5", parts)
    return site


def left(site):
    return [d for p in site.parts.get("5", ()) for d in p]


def test_the_fake_splits_as_buxfer_does():
    site = Site(repeat())
    site.remove(apply_to="one_date", date=str(LAST))
    r = site.repeats["5"]
    assert (r["nextExecution"], r["stopDate"]) == (str(NEXT), str(LAST - datetime.timedelta(days=1)))
    assert LAST not in left(site) and month_on(4) in left(site) and len(site.parts["5"]) == 2


@pytest.mark.parametrize("gaps", [(3,), (3, 5), (4,), (3, 5, 7)])
@pytest.mark.parametrize("start", [None, LATER])
def test_deleting_reaches_every_part(log, gaps, start):
    site = in_parts(*gaps)
    text, _ = site.remove(date=str(start) if start else "")
    assert text.startswith("🗑️ Ended" if start else "🗑️ Deleted the repeating transaction"), text
    assert left(site) == ([NEXT] if start else []) and len(site.posts) == len(gaps) + 1
    assert log()[0]["result"] == "ok" and log()[0]["ids"] == ["5"]


@pytest.mark.parametrize("n, posts", [(4, 1), (5, 1), (2, 2)])
def test_ending_from_a_date_in_any_part(n, posts):
    site = in_parts(3)
    assert site.remove(date=str(month_on(n)))[0].startswith("🗑️ Ended")
    assert left(site) == [d for d in (NEXT, LATER, month_on(4)) if d < month_on(n)] and len(site.posts) == posts


@pytest.mark.parametrize("n", [1, 2, 4, 6, 7])
def test_skipping_a_date_in_any_part(n):
    """The first, last and only date of a part included."""
    site = in_parts(3, 5)
    before = left(site)
    text, _ = site.remove(apply_to="one_date", date=str(month_on(n)))
    assert text.startswith(f"🗑️ Skipped {month_on(n)}"), text
    assert left(site) == [d for d in before if d != month_on(n)] and len(site.posts) == 1


def test_a_repeat_with_one_date_left_can_be_deleted():
    """Buxfer's form then has no choice, only a hidden editMode=event."""
    site = Site(repeat(stopDate=str(NEXT)))
    assert site.remove()[0].startswith("🗑️ Deleted the repeating transaction")
    assert site.posts[0][1]["editMode"] == "event" and "5" not in site.repeats


DROPDOWN = ('<div class="UIPopup UIDropdown"><div><input type="hidden" name="editMode" value="event"></div>'
            '<div class="dropdownOption realOption" value="this_and_later"><div class="optionValue">x</div></div></div>')


@pytest.mark.parametrize("control", [
    None, DROPDOWN, '<select name="editMode"><option value="event" selected>x</option><option value="later">y</option></select>',
    '<input type="hidden" name="editMode" value="event"><input type="radio" name="editMode" value="later">'])
def test_a_choice_that_changed_never_becomes_a_skip(control):
    """Only a form without any choice means that one date is left."""
    site = Site(repeat())
    site.modes = ("event", "this_and_later")
    if control:
        real = site.page
        site.page = lambda action, fields, extra="", **k: real(action, fields, extra=control if extra else "", **k)
    text, is_error = site.remove()
    assert is_error and "choice of dates" in text and site.posts == [], text


def test_deleting_reaches_the_dates_after_one_that_was_changed_by_itself(log):
    """Such a date is a part of its own, with the next part right after it."""
    for changed in (NEXT, LATER):
        site = Site(repeat())
        assert site.change("one_date", str(changed), amount=120)[0].startswith("✅")
        n = len(site.posts)
        text, _ = site.remove()
        assert text.startswith("🗑️ Deleted the repeating transaction") and left(site) == [], text
        assert len(site.posts) - n == (2 if changed == NEXT else 3) and log()[-1]["result"] == "ok"


def test_skipping_a_date_that_was_changed_by_itself():
    site = Site(repeat())
    site.change("one_date", str(NEXT), amount=120)
    text, _ = site.remove(apply_to="one_date", date=str(NEXT))
    assert text.startswith(f"🗑️ Skipped {NEXT}. The next date is {LATER}"), text


def test_a_delete_that_was_never_sent_is_not_logged(log):
    site = Site(repeat())
    site.form = {"id": "7"}
    assert site.remove()[1] and log() == []


def test_the_calendar_is_read_to_the_end_only_once():
    site = in_parts(3, 5, 7)
    assert site.remove(date=str(LATER))[0].startswith("🗑️ Ended")
    assert len(site.posts) == 4 and site.requests.count("/reminders") < 40


def test_skipping_the_last_date_before_a_stop_date():
    site = Site(repeat(stopDate=str(LAST)))
    assert site.remove(apply_to="one_date", date=str(LAST))[0].startswith("🗑️ Skipped") and left(site) == [NEXT, LATER]


@pytest.mark.parametrize("how, said", [
    (lambda s, p, n: httpx.Response(200, json={"status": "ERROR", "mesg": "No"}) if p.startswith("/w/") and n == 2 else None, "refused"),
    (lambda s, p, n: httpx.Response(502, text="bad") if p.startswith("/w/") and n == 2 else None, "may or may not"),
    (lambda s, p, n: httpx.Response(502, text="bad") if p == "/reminder/delete" and n == 1 else None, "HTTP 502")])
def test_a_part_that_cannot_be_deleted_is_a_warning_that_says_how_to_go_on(log, how, said):
    site = in_parts(3)
    site.fail = how
    text, is_error = site.remove()
    assert not is_error and text.startswith("⚠️ Deleted only in part") and said in text, text
    assert f"date={month_on(4)}" in text and "Don't send it again" not in text and log()[0]["result"] == "check"
    site.fail = lambda s, p, n: None
    assert site.remove(date=str(month_on(4)))[0].startswith("🗑️ Deleted") and left(site) == []


def test_a_failed_read_after_a_later_part_does_not_ask_for_it_again():
    site = in_parts(3)
    site.fail = lambda s, p, n: httpx.Response(502, text="bad") if n == 2 and p == "/apix/reminders" else None
    assert site.remove()[0].startswith("⚠️ Buxfer accepted this") and len(site.posts) == 2


def test_no_more_parts_than_the_most_for_one_call():
    site = in_parts(*range(2, 30, 2))
    text, _ = site.remove()
    assert text.startswith("⚠️ Deleted only in part") and len(site.posts) == 12 and "more than 12 parts" in text


@pytest.mark.parametrize("setting, value, fields", [
    ("BUXFER_WRITE_ACCOUNTS", "11", {"accountId": "12"}), ("BUXFER_WRITE_TAGS", "Sample", {"tagNames": "Sample,Other"}),
    ("BUXFER_WRITE_ACCOUNTS", "11", {"transactionType": "6", "fromAccountId": "11", "toAccountId": "12"}),
    (LIMIT, "Rent", {"description": "Other"}), (LIMIT, "Rent", {"tagNames": None}), (LIMIT, "Rent", {"reminderId": "7"})])
def test_the_limits_hold_for_a_part_the_list_does_not_show(monkeypatch, setting, value, fields):
    monkeypatch.setenv(setting, value)
    for args in ({"date": str(month_on(5))}, {"apply_to": "one_date", "date": str(month_on(5))}):
        site = in_parts(3)
        site.part_fields = fields
        text, is_error = site.remove(**args)
        assert is_error and site.posts == [], text
    site = in_parts(3)
    site.part_fields = fields
    text, _ = site.remove(date=str(LATER))  # the first part may go, the next may not
    assert text.startswith("⚠️ Deleted only in part") and len(site.posts) == 1 and month_on(4) in left(site)
    assert ("call delete_repeat again" in text) == (setting not in text)  # a limit would refuse it again
    site = in_parts(3)
    assert site.remove(date=str(LATER))[0].startswith("🗑️ Ended")


def test_past_dates_in_this_months_calendar_are_ignored():
    site = Site(repeat(nextExecution=str(LATER)))
    site.dates = lambda i, offset: [NEXT] * (offset == 1 and not site.posts) + Site.dates(site, i, offset)
    assert site.remove(apply_to="one_date", date=str(LAST))[0].startswith("🗑️ Skipped")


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
    site.repeats["5"], site.parts["5"] = repeat(), [Site.schedule(repeat())]


def drop(site, form):
    site.repeats.pop("5", None)


def lose(*dates):
    """More dates go than were asked for."""
    return lambda site, form: site.set_parts("5", [[d for d in p if d not in dates] for p in site.parts["5"]])


def lose_after(date):
    return lambda site, form: site.set_parts("5", [[d for d in p if d <= date] for p in site.parts["5"]])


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
    ({"apply_to": "one_date", "date": str(LATER)}, lose(LAST), "other dates"),
    ({"apply_to": "one_date", "date": str(LATER)}, put_back(amount=1), "other details"),
    ({"apply_to": "one_date", "date": str(NEXT)}, put_back(nextExecution=None), "next date isn't"),
    ({"apply_to": "one_date", "date": str(NEXT)}, put_back(nextExecution=str(LAST)), "next date isn't"),
    ({"apply_to": "one_date", "date": str(NEXT)}, lose(LATER), "other dates"),
    ({"apply_to": "one_date", "date": str(LATER)}, lose_after(NEXT), "other dates"),
    ({"date": str(month_on(4))}, lose_after(NEXT), "other dates"),  # ended too early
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
    assert site.remove()[0].startswith("🗑️ Deleted all dates to come")


def test_changes_that_happen_by_themselves_are_not_reported():
    site = Site(repeat(), repeat(7))
    site.after_post = lambda s, f: s.repeats["7"].update(numDaysForDueDate=8, account={**SAMPLE, "balance": 99})
    assert site.remove()[0].startswith("🗑️")


# === change ===

ONE = {"apply_to": "one_date", "date": str(NEXT)}


def amounts(site, i="5", n=5):
    return [{**site.repeats[i], **site.own_of(i, d)}["amount"] for d in left(site)[:n]]


def test_change_posts_the_form_as_it_was_but_for_the_change():
    """Check 9."""
    site = Site(repeat(), repeat(7))
    site.ticked["5"] = ["copyTransaction"]
    text, is_error = site.change(amount="1,250.5")
    assert not is_error and text.startswith(f"✅ Changed {NEXT} and the dates after it. Buxfer adds the transaction by itself"), text
    assert "Before:" in text and "Now:" in text and "1,250.50" in text and "Source: Buxfer website" in text
    (path, form), = site.posts
    assert path == "/w/reminder/save" and form == {
        "reminderId": "5", "eventDate": str(NEXT), "eventId": "77", "editMode": "schedule_future", "description": "Rent",
        "transactionType": "3", "accountId": "11", "fromAccountId": "", "toAccountId": "", "tagNames": "Sample",
        "amount": "1250.50", "startDate": NEXT.strftime("%d %b %Y"), "stopDate": "", "periodUnit": "2", "periodSize": "1",
        "customPeriodUnit": "2", "copyTransaction": "on"}
    assert amounts(site) == [1250.5] * 5 and site.repeats["7"] == repeat(7)


@pytest.mark.parametrize("n", [1, 2, 3])
def test_change_one_date(log, n):
    site = Site(repeat())
    text, _ = site.change("one_date", str(month_on(n)), amount=120, description="Rent, with extras")
    assert text.startswith(f"✅ Changed {month_on(n)} only. The other dates stay") and "reminder only" in text, text
    assert f"Date: {month_on(n)}" in text and len(site.posts) == 1 and site.posts[0][1]["editMode"] == "event"
    assert amounts(site) == [120 if m == n else 100 for m in range(1, 6)]
    assert (log()[0]["action"], log()[0]["apply_to"], log()[0]["result"]) == ("edit", "one_date", "ok")
    assert sorted(log()[0]["fields"]) == ["amount", "description"]


@pytest.mark.parametrize("n", [1, 2])
def test_move_one_date(n):
    site = Site(repeat())
    to = month_on(n) + datetime.timedelta(days=2)
    text, _ = site.change("one_date", str(month_on(n)), start_date=str(to), amount=120)
    assert text.startswith(f"✅ Changed {month_on(n)} only, now on {to}."), text
    assert to in left(site) and month_on(n) not in left(site) and len(site.posts) == 1


def test_a_change_never_reaches_a_date_already_added(log):
    """The calendar also links the dates whose transactions Buxfer has added."""
    added = LATER - datetime.timedelta(days=1)  # in the same month, so the server reads it
    site, asked = Site(repeat(nextExecution=str(LATER))), []
    site.dates = lambda i, offset: [added] * (offset == 2) + Site.dates(site, i, offset)
    answer = site.answer
    site.answer = lambda method, path, query, form: asked.append(query.get("eventDate")) or answer(method, path, query, form)
    for apply_to in ("one_date", "this_and_future"):
        text, is_error = site.change(apply_to, str(added), amount=120)
        assert is_error and "before the next date" in text and site.posts == [] and log() == [], text
    text, _ = site.change(amount=120)
    assert text.startswith(f"✅ Changed {LATER} and the dates after it."), text
    (path, form), = site.posts
    assert path == "/w/reminder/save" and form["eventDate"] == str(LATER) and form["editMode"] == "schedule_future"
    assert str(LATER) in asked and str(added) not in asked


def test_change_from_a_later_date():
    site = Site(repeat())
    text, _ = site.change(date=str(LAST), amount=120)
    assert text.startswith(f"✅ Changed {LAST} and"), text
    assert amounts(site) == [100, 100, 120, 120, 120] and "Tags belong" not in text


def test_tags_change_on_every_date():
    site = Site(repeat())
    text, _ = site.change(date=str(LATER), tags=["other"])
    assert text.startswith("✅") and "Tags belong to the whole" in text and site.posts[0][1]["tagNames"] == "Other", text
    assert "Tags belong" not in Site(repeat()).change(tags=["Other"])[0]


def test_a_date_left_between_two_changed_ones_is_named_too():
    site = Site(repeat())
    site.change("one_date", str(LATER), amount=120)  # leaves the date before it alone
    assert f"but not {NEXT}, {LATER}." in site.change(amount=130)[0] and amounts(site) == [100, 120, 130, 130, 130]


@pytest.mark.parametrize("day", [1, 9])
def test_a_date_in_the_current_year(day):
    """Buxfer's form then has no year in it (seen live)."""
    site = Site(repeat(stopDate=str(NEXT + datetime.timedelta(days=day)), periodUnit="day"))
    site.year = NEXT.year
    site.parts["5"] = [[NEXT + datetime.timedelta(days=n) for n in range(day + 1)]]
    assert site.change(amount=120)[0].startswith("✅")
    form = site.posts[0][1]
    assert form["startDate"] == f"{NEXT:%d %b %Y}" and form["stopDate"] == f"{NEXT + datetime.timedelta(days=day):%d %b %Y}"
    assert site.change("one_date", str(NEXT), amount=130)[0].startswith("✅")


@pytest.mark.parametrize("field, value", [
    ("startDate", LATER.strftime("%d %b")), ("startDate", "15 Foo"), ("stopDate", (NEXT - datetime.timedelta(days=1)).strftime("%d %b"))])
def test_a_date_without_a_year_that_does_not_fit_stops_the_change(field, value):
    site = Site(repeat())
    site.part_fields = {field: value}
    text, is_error = site.change(amount=5)
    assert is_error and site.posts == [], text


def test_change_reaches_every_part(log):
    site = in_parts(3, 6)
    text, _ = site.change(amount=120)
    assert text.startswith("✅") and amounts(site, n=8) == [120] * 8 and len(site.posts) == 3, text
    assert text.count("Now:") == 3 and log()[0]["ids"] == ["5"] and log()[0]["result"] == "ok"


def test_tags_alone_need_one_save_even_in_parts():
    site = in_parts(3, 5)
    assert site.change(tags=["Other"])[0].startswith("✅") and len(site.posts) == 1


@pytest.mark.parametrize("n", [1, 3])
def test_a_date_changed_by_itself_is_left_and_named(n):
    """Buxfer has only its whole-schedule form for such a date, which is never sent."""
    site = Site(repeat())
    site.change("one_date", str(month_on(n)), amount=120)
    text, _ = site.change(amount=130, tags=["Other"])
    assert text.startswith(f"⚠️ Changed the dates from {NEXT} on, but not {month_on(n)}.") and "change it in Buxfer" in text, text
    assert amounts(site) == [120 if m == n else 130 for m in range(1, 6)]
    assert not any(f["editMode"] == "schedule_event" for _, f in site.posts)
    # one that already is as asked needs no warning
    assert site.change(amount=120)[0].startswith("✅") and amounts(site) == [120] * 5
    count = len(site.posts)
    for args in ({"amount": 125}, {"start_date": str(month_on(n) + datetime.timedelta(days=1))}):
        text, is_error = site.change("one_date", str(month_on(n)), **args)
        assert is_error and "can't be changed here" in text and len(site.posts) == count, text


@pytest.mark.parametrize("args", [{"stop_date": str(LAST)}, {"stop_date": "never"}, {"period": "week"}, {"every": 2},
                                  {"start_date": str(NEXT + datetime.timedelta(days=1))}])
def test_the_only_date_left_has_no_schedule_to_change(args):
    site = Site(repeat(stopDate=str(NEXT)))
    text, is_error = site.change(**args)
    assert is_error and "can't be changed here" in text and site.posts == [], text


def test_change_the_schedule():
    site = Site(repeat())
    to = NEXT + datetime.timedelta(days=2)
    text, _ = site.change(start_date=str(to), stop_date=str(LAST + datetime.timedelta(days=2)))
    assert text.startswith(f"✅ Changed {NEXT}, now on {to} and") and left(site)[0] == to and len(left(site)) == 3, text
    text, _ = Site(repeat(stopDate=str(month_on(4)))).change(stop_date="never")
    assert text.startswith("✅") and "until" not in text.split("Now:")[1], text
    site = Site(repeat())
    assert site.change(date=str(LATER), start_date=str(LATER + datetime.timedelta(days=2)))[0].startswith("✅")
    assert left(site)[:2] == [NEXT, LATER + datetime.timedelta(days=2)]


@pytest.mark.parametrize("own, args, posted", [
    ({}, {"every": 3}, ("custom", "2", "3")), ({}, {"period": "week"}, ("1", "1", "1")),
    ({"unit": "fortnight", "custom": "1", "periodSize": 2, "periodUnit": "week"}, {"every": 1}, ("1", "1", "1")),
    ({"unit": "fortnight", "custom": "1", "periodSize": 2, "periodUnit": "week"}, {"period": "month"}, ("custom", "2", "2")),
    ({"unit": "fortnight", "custom": "1", "periodSize": 2, "periodUnit": "week"}, {"amount": 5}, ("fortnight", "1", "2"))])
def test_how_often_after_a_change(own, args, posted):
    site = Site(repeat())
    site.repeats["5"].update(own)
    UNITS["fortnight"] = "week"
    try:
        text, _ = site.change(**args)
    finally:
        del UNITS["fortnight"]
    f = site.posts[0][1]
    assert text.startswith("✅") and (f["periodUnit"], f["customPeriodUnit"], f["periodSize"]) == posted, text


def test_auto_add_changes_only_when_asked():
    site = Site(repeat())
    site.ticked["5"] = ["copyTransaction", "isAlertEnabled"]
    text, _ = site.change(auto_add=False)
    assert text.startswith("✅") and "reminder only" in text and "emails the person" in text, text
    assert "copyTransaction" not in site.posts[0][1] and site.posts[0][1]["isAlertEnabled"] == "on"
    assert "Buxfer adds the transaction" in site.change(auto_add="true", email_alert=False)[0]


@pytest.mark.parametrize("r, args, posted", [
    (repeat(), {"account_id": "12"}, ("12", "", "")), (repeat(), {"account_name": "live account"}, ("12", "", "")),
    (repeat(), {"transaction_type": "refund"}, ("11", "", "")),
    (repeat(), {"transaction_type": "transfer", "from_account_id": "11", "to_account_id": "12"}, ("", "11", "12")),
    (transfer(5), {"amount": 5}, ("", "11", "12")), (transfer(5), {"transaction_type": "income", "account_id": "11"}, ("11", "", "")),
    (transfer(5, **EMPTY_TO), {"amount": 5}, ("", "11", "")),
    (transfer(5, **EMPTY_TO), {"to_account_id": "12"}, ("", "11", "12"))])
def test_accounts_after_a_change(r, args, posted):
    site = Site(r)
    text, _ = site.change(**args)
    f = site.posts[0][1]
    assert text.startswith("✅") and (f["accountId"], f["fromAccountId"], f["toAccountId"]) == posted, text


@pytest.mark.parametrize("r, fields", [
    (repeat(), {"accountId": "12"}), (transfer(5, **EMPTY_TO), {"toAccountId": "12"}), (transfer(5), {"toAccountId": ""}),
    (repeat(), {"accountId": None}), (repeat(), {"reminderId": "7"}), (repeat(), {"eventDate": str(LATER)}),
    (repeat(), {"startDate": str(LATER)}), (repeat(), {"editMode": "schedule_event"}), (repeat(), {"editMode": "event"}),
    (repeat(), {"stopDate": "soon"}), (repeat(), {"transactionType": "77"}), (repeat(), {"periodUnit": "never"}),
    (repeat(stopDate=str(LAST)), {"stopDate": ""})])
def test_change_stops_when_the_form_is_not_as_expected(r, fields):
    """Check 9: also when it starts on an account that isn't the repeat's."""
    site = Site(r)
    site.part_fields = fields
    text, is_error = site.change(amount=5)
    assert is_error and site.posts == [], text


@pytest.mark.parametrize("args, said", [
    ({"apply_to": ""}, "`apply_to`"), ({"apply_to": "all"}, "`apply_to`"), ({"apply_to": "one_date"}, "needs `date`"),
    ({**ONE, "auto_add": True}, "`auto_add` can't"), ({**ONE, "email_alert": False}, "`email_alert` can't"),
    ({**ONE, "period": "week", "every": 2}, "`period`, `every` can't"), ({**ONE, "stop_date": "never"}, "`stop_date` can't"),
    ({**ONE, "tags": ["Other"]}, "one set of tags"), ({"i": "x"}, "is a number"), ({"i": "8"}, "No repeating transaction with id 8"),
    ({"amount": None}, "Nothing to change"), ({"amount": 0}, "more than 0"), ({"description": " "}, "can't be blank"),
    ({"date": str(TODAY - datetime.timedelta(days=40))}, "before the next date"), ({"date": "soon"}, "YYYY-MM-DD"),
    ({"date": str(LATER + datetime.timedelta(days=1))}, "doesn't show"), ({"date": str(month_on(13))}, "more than 12 months"),
    ({"start_date": str(TODAY - datetime.timedelta(days=2))}, "in the past"), ({"stop_date": str(TODAY)}, "before its first date"),
    ({**ONE, "start_date": str(LATER)}, "can't move"), ({"date": str(LAST), "start_date": str(LATER)}, "can't move"),
    ({"start_date": str(month_on(13))}, "more than 12 months"), ({"amount": 100}, "already like that"),
    ({"tags": ["Nope"]}, "No tag named"), ({"account_id": "99"}, "No account with id"),
    ({"to_account_id": "12"}, "only for transfers"), ({"transaction_type": "transfer"}, "A transfer needs")])
def test_change_refuses_what_does_not_fit(log, args, said):
    """Checks 1, 2 and 11."""
    site = Site(repeat())
    text, is_error = site.change(**{"amount": 5, **args})
    if said == "already like that":
        assert is_error and said in text and site.posts == []
        return
    assert is_error and said in text and site.posts == [] and log() == [], text
    assert said != "more than 0" or not site.requests


@pytest.mark.parametrize("args", [{"stop_date": str(month_on(6))}, {"every": 2}, {"start_date": str(NEXT + datetime.timedelta(days=1))}])
def test_the_schedule_of_a_repeat_in_parts_is_left_alone(args):
    site = in_parts(3)
    text, is_error = site.change(**args)
    assert is_error and "keeps the later dates apart" in text and site.posts == [], text
    assert site.change(date=str(month_on(4)), **({"every": 2} if "every" in args else {"amount": 5}))[0].startswith("✅")


def test_without_a_calendar_nothing_is_changed():
    """Check 11."""
    for args in ({"amount": 5}, {**ONE, "amount": 5}, {"date": str(LATER), "amount": 5}):
        site = Site(repeat())
        site.calendar_link = lambda i, d: f"/reminder/{i}/{d}"
        text, is_error = site.change(**args)
        assert is_error and site.posts == [], text


@pytest.mark.parametrize("value, args, ok", [
    ("Rent", {"amount": 5}, True), ("Rent", {"description": "Lease"}, False), ("Lease", {"description": "Lease"}, False),
    ("Rent, Lease", {"description": "Lease"}, True), ("5", {"description": "Lease"}, True), ("6", {"amount": 5}, False)])
def test_both_names_must_be_allowed(monkeypatch, value, args, ok):
    """Check 3."""
    monkeypatch.setenv(LIMIT, value)
    site = Site(repeat())
    text, _ = site.change(**args)
    assert text.startswith("✅" if ok else "🔒") and len(site.posts) == ok, text


@pytest.mark.parametrize("setting, value, r, args, ok", [
    ("BUXFER_WRITE_ACCOUNTS", "11", repeat(), {"amount": 5}, True),
    ("BUXFER_WRITE_ACCOUNTS", "Sample*", repeat(), {"account_id": "12"}, False),
    ("BUXFER_WRITE_ACCOUNTS", "12", repeat(), {"account_id": "12"}, False),
    ("BUXFER_WRITE_ACCOUNTS", "11", transfer(5), {"amount": 5}, False),
    ("BUXFER_WRITE_ACCOUNTS", "11", transfer(5, **EMPTY_TO), {"amount": 5}, True),
    ("BUXFER_WRITE_ACCOUNTS", "11", transfer(5, **EMPTY_TO), {"to_account_id": "12"}, False),
    ("BUXFER_WRITE_TAGS", "Sample", repeat(), {"amount": 5}, True), ("BUXFER_WRITE_TAGS", "Sample", repeat(), {"tags": ["Other"]}, False),
    ("BUXFER_WRITE_TAGS", "Other", repeat(), {"tags": ["Other"]}, False), ("BUXFER_ALLOW_DELETE", "no", repeat(), {"amount": 5}, True)])
def test_the_other_limits_for_a_change(monkeypatch, setting, value, r, args, ok):
    """Checks 5, 6 and 7."""
    monkeypatch.setenv(setting, value)
    site = Site(r)
    text, _ = site.change(**args)
    assert text.startswith("✅" if ok else "🔒") and len(site.posts) == ok and (ok or setting in text), text


def test_a_later_part_outside_the_limits_stops_the_whole_change(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = in_parts(3)
    site.own["5", month_on(4)] = {"accountId": 12, "account": LIVE}
    text, _ = site.change(amount=5)
    assert text.startswith("🔒") and site.posts == [], text


@pytest.mark.parametrize("how, said", [
    (lambda s, p, n: httpx.Response(200, json={"status": "ERROR", "mesg": "No"}) if p.startswith("/w/") and n == 2 else None, "refused"),
    (lambda s, p, n: httpx.Response(502, text="bad") if p.startswith("/w/") and n == 2 else None, "may or may not"),
    (lambda s, p, n: httpx.Response(502, text="bad") if p == "/reminder/edit" and n == 1 else None, "HTTP 502")])
def test_a_part_that_cannot_be_changed_is_a_warning_that_says_how_to_go_on(log, how, said):
    site = in_parts(3)
    site.fail = how
    text, is_error = site.change(amount=5)
    assert not is_error and text.startswith("⚠️ Changed only in part") and said in text, text
    assert f"date={month_on(4)}" in text and log()[0]["result"] == "check"
    site.fail = lambda s, p, n: None
    assert site.change(date=str(month_on(4)), amount=5)[0].startswith("✅") and amounts(site) == [5] * 5


def test_a_part_that_leaves_the_limits_during_a_change_is_not_changed(monkeypatch):
    monkeypatch.setenv(LIMIT, "Rent")
    site = in_parts(3)
    site.after_post = lambda s, form: s.own.update({("5", month_on(4)): {"description": "Other", "name": "Other"}})
    text, _ = site.change(amount=5)
    assert text.startswith("⚠️ Changed only in part") and LIMIT in text and len(site.posts) == 1, text


def test_a_part_that_leaves_the_limits_during_a_delete_is_not_deleted(monkeypatch):
    monkeypatch.setenv(LIMIT, "Rent")
    site = in_parts(3)
    site.after_post = lambda s, form: s.repeats["5"].update(description="Other", name="Other")
    text, _ = site.remove()
    assert text.startswith("⚠️") and LIMIT in text and len(site.posts) == 1, text


def test_a_change_to_a_choice_the_form_does_not_offer_is_not_sent():
    site = Site(repeat())
    real, field = site.answer, '<input type="hidden" name="periodUnit" value="2">'

    def answer(method, path, query, form):
        body = real(method, path, query, form)
        return {**body, "html": body["html"].replace(field, '<select name="periodUnit"><option value="2" selected>Month</option></select>')
                } if path == "/reminder/edit" else body
    site.answer = answer
    text, is_error = site.change(period="year")
    assert is_error and "/reminder/edit" in site.requests and site.posts == [], text


def test_no_more_parts_than_the_most_for_one_change(monkeypatch):
    monkeypatch.setattr(tools.repeats, "MAX_PARTS", 2)
    site = in_parts(3, 6, 9)
    text, _ = site.change(amount=5)
    assert text.startswith("⚠️ Changed only in part") and f"date={month_on(7)}" in text and len(site.posts) == 2, text
    assert site.change(amount=5, date=str(month_on(7)))[0].startswith("✅") and amounts(site, n=9) == [5] * 9


# --- the first review's findings ---

@pytest.mark.parametrize("own, setting, value", [
    ({"accountId": 12, "account": LIVE}, "BUXFER_WRITE_ACCOUNTS", "11"),
    ({"description": "Other", "name": "Other"}, LIMIT, "Rent")])
def test_new_tags_need_every_part_inside_the_limits(monkeypatch, own, setting, value):
    """Tags reach every part, so one before the date asked for counts too."""
    monkeypatch.setenv(setting, value)
    site = in_parts(3, 6)
    site.own.update({("5", month_on(n)): own for n in (4, 5)})
    text, _ = site.change(date=str(month_on(7)), tags=["Other"])
    assert text.startswith("🔒") and setting in text and site.posts == [], text
    assert site.change(date=str(month_on(7)), amount=5)[0].startswith("✅")  # which leaves that part alone


def test_new_tags_need_all_parts_to_be_checked(monkeypatch):
    monkeypatch.setattr(tools.repeats, "MAX_PARTS", 2)
    site = in_parts(3, 6, 9)
    assert site.change(tags=["Other"])[0].startswith("⚠️ Changed only in part")  # no limits: fine
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = in_parts(3, 6, 9)
    text, is_error = site.change(tags=["Other"])
    assert is_error and "tags can't change here" in text and site.posts == [], text


def test_tags_of_the_only_date_left_are_not_called_right():
    site = Site(repeat(stopDate=str(NEXT)))
    text, is_error = site.change(tags=["Other"])
    assert is_error and "can't be changed here" in text and "already" not in text and site.posts == [], text


def test_parts_that_are_as_asked_do_not_hide_later_ones(monkeypatch):
    monkeypatch.setattr(tools.repeats, "MAX_PARTS", 2)
    site = in_parts(3, 6, 9)
    site.change(amount=5)
    text, is_error = site.change(amount=5)
    assert is_error and "already" not in text and f"date={month_on(7)}" in text and len(site.posts) == 2, text


@pytest.mark.parametrize("what", [
    lambda s, f: s.repeats["7"].update(amount=1), lambda s, f: s.repeats.pop("5"),
    lambda s, f: setattr(s, "fail", lambda s, p, n: httpx.Response(502, text="bad"))])
def test_every_warning_names_the_dates_that_were_not_changed(monkeypatch, what):
    monkeypatch.setattr(tools.repeats, "MAX_PARTS", 2)
    site = Site(repeat(), repeat(7))
    site.change("one_date", str(NEXT), amount=120)
    site.set_parts("5", [[NEXT], [LATER, LAST], [month_on(5), month_on(6)]])
    site.after_post = what
    text, _ = site.change(amount=130)
    assert text.startswith("⚠️") and f"{NEXT} can't be changed here" in text and f"from {month_on(5)} on" in text, text


def test_a_part_that_failed_claims_no_more_than_is_known():
    for how, said in ((httpx.Response(502, text="bad"), "isn't clear"),
                      (httpx.Response(200, json={"status": "ERROR", "mesg": "No"}), "weren't changed")):
        site = in_parts(3)
        site.fail = lambda s, p, n: how if p.startswith("/w/") and n == 2 else None
        text, _ = site.change(amount=5, tags=["Other"])
        assert "it wasn't checked" in text and said in text and "all its dates should have the new ones" in text, text
        assert ("weren't changed" in text) == (said == "weren't changed")


def keep_dates(*dates):
    return lambda site, form: site.parts["5"].insert(0, list(dates))


@pytest.mark.parametrize("args, dates", [
    ({"date": str(LATER), "start_date": str(LATER + datetime.timedelta(days=2))}, [LATER]),
    ({"date": str(LATER), "start_date": str(LATER - datetime.timedelta(days=2))}, [LATER]),
    ({"start_date": str(NEXT + datetime.timedelta(days=2))}, [NEXT]),
    ({"date": str(LATER), "stop_date": str(month_on(5))}, [month_on(6)]),
    ({"stop_date": str(month_on(5))}, [month_on(6)])])
def test_a_date_that_should_be_gone_is_a_warning(args, dates):
    assert Site(repeat()).change(**args)[0].startswith("✅")
    site = Site(repeat())
    site.after_post = keep_dates(*dates)
    text, _ = site.change(**args)
    assert text.startswith("⚠️") and "calendar" in text, text


def test_dates_past_what_the_calendar_shows():
    def split_far():
        site = Site(repeat())
        site.set_parts("5", [[d for d in site.parts["5"][0] if d < month_on(15)], [d for d in site.parts["5"][0] if d > month_on(15)]])
        return site
    text, _ = split_far().change(amount=5)
    assert text.startswith("✅") and "only 12 months ahead" in text, text
    for stop in ("never", str(month_on(20))):
        site = split_far()
        text, is_error = site.change(stop_date=stop)
        assert is_error and "too few to tell" in text and site.posts == [], text
    assert "12 months ahead" not in Site(repeat()).change(amount=5)[0]
    assert "after its end" not in Site(repeat(stopDate=str(month_on(4)))).change(stop_date="never")[0]


def test_nothing_to_send_also_says_how_far_was_looked():
    """Such as a yearly repeat whose next date was changed by itself."""
    site = Site(repeat())
    site.set_parts("5", [[NEXT], [month_on(13), month_on(25)]])
    for args, said in (({"amount": 100}, "already like that"), ({"amount": 5}, "can't be changed here")):
        text, is_error = site.change(**args)
        assert is_error and said in text and "only 12 months ahead" in text and site.posts == [], text
    text, _ = site.change("one_date", str(NEXT), amount=100)
    assert "already like that" in text and "12 months" not in text


def unsaved(site, form):
    site.own.clear()


def change_date(date, **extra):
    return lambda site, form: site.own.update({("5", date): {**site.own_of("5", date), **extra}})


@pytest.mark.parametrize("args, what, said", [
    ({}, unsaved, "Not saved as asked: amount"), (ONE, unsaved, "Not saved as asked: amount"),
    ({}, drop, "gone from Buxfer's list"), ({}, lose(LATER), "calendar"), (ONE, lose(LATER), "calendar"),
    (ONE, change_date(LATER, amount=5), f"another date, {LATER}, changed"),
    ({"date": str(LATER)}, change_date(NEXT, amount=5), f"another date, {NEXT}, changed"),
    ({"date": str(LATER)}, change_date(NEXT, boxes=["copyTransaction"]), f"another date, {NEXT}, changed"),
    ({}, change_date(month_on(12), amount=100), f"a later date, {month_on(12)}, isn't as asked"),
    ({}, lambda s, f: s.repeats["5"].update(nextExecution=str(LATER)), "next date isn't"),
    ({}, change_date(NEXT, accountId=12), "Not saved as asked: account"),
    ({}, lambda s, f: s.repeats["7"].update(amount=1), "other repeating transactions changed"),
    ({}, add_another, "Another one is new")])
def test_change_that_does_not_read_back_is_a_warning(log, args, what, said):
    """Check 10."""
    site = Site(repeat(), repeat(7))
    site.after_post = what
    text, is_error = site.change(**args, amount=5)
    assert not is_error and text.startswith("⚠️") and "Don't send it again" in text and said in text, text
    assert len(site.posts) == 1 and log()[0]["result"] == "check"


@pytest.mark.parametrize("path", ["/apix/reminders", "/reminder/edit", "/reminders"])
def test_change_that_cannot_be_read_back_is_a_warning(path):
    site = Site(repeat())
    site.fail = lambda s, p, n: httpx.Response(302, headers={"location": "/login"}) if n and p == path else None
    text, is_error = site.change(amount=5)
    assert not is_error and text.startswith("⚠️ Buxfer accepted this") and len(site.posts) == 1, text


def test_a_change_without_a_clear_answer_says_so(log):
    site = Site(repeat())
    site.fail = lambda s, p, n: httpx.Response(502, text="bad") if p.startswith("/w/") else None
    text, is_error = site.change(amount=5)
    assert is_error and "may or may not have gone through" in text and "list_repeats" in text and log()[0]["result"] == "error"


def test_a_repeat_without_an_amount_keeps_it_that_way():
    site = Site(repeat(amount=None))
    text, _ = site.change(description="Lease")
    assert text.startswith("✅") and site.posts[0][1]["amount"] == "" and "no amount" in text, text


# === the log ===

def test_the_audit_log_holds_no_name_amount_or_date(log):
    """Check 12."""
    site = Site(repeat())
    site.save()
    site.change("one_date", str(LAST), amount=30, description="Phone")
    site.remove(date=str(LATER), apply_to="one_date")
    created, changed, deleted = log()
    assert (created["tool"], created["action"], created["ids"], created["result"]) == ("save_repeat", "create", ["105"], "ok")
    assert (deleted["action"], deleted["apply_to"], deleted["ids"], deleted["result"]) == ("delete", "one_date", ["5"], "ok")
    text = json.dumps([{k: v for k, v in e.items() if k != "time"} for e in (created, changed, deleted)])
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
