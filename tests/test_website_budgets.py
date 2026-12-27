"""list_budgets with a tag, save_budget and delete_budget (docs/ADR/0005), over a fake Buxfer that answers HTTP requests.
Its pages copy the markup seen live on 2026-12-25, with made-up ids and names."""
import datetime
import json
import urllib.parse
from html import escape

import httpx
import pytest

from buxfer_mcp import apix, pages, tools

from support import answering, call, signed_in

pytestmark = pytest.mark.usefixtures("allow_writes")

TODAY = datetime.date.today()
ACCOUNTS = [{"id": 11, "name": "Sample Account"}, {"id": 12, "name": "Other Account"}]
CODES = {"1": ("week", 1), "fortnight": ("2 weeks", 2), "2": ("month", 1), "3": ("year", 1), "never": ("month", 1)}


def month(n):
    """The first of the month, n months from this one."""
    y, m = divmod(TODAY.year * 12 + TODAY.month - 1 + n, 12)
    return datetime.date(y, m + 1, 1)


def entry(start, last=None, amount=30.0, **extra):
    """A monthly entry. last None: no end; "never" stands for a budget for once."""
    return {"start": start, "last": last, "amount": amount, "rollover": False, "account": "11", "type": "expense",
            "every": "month", **extra}


def show(d):
    return f"{d.day} {d:%b %Y}"


def short(d):
    """A date as Buxfer's edit form writes it: without the year when it's this one."""
    return show(d) if d.year != TODAY.year else f"{d.day} {d:%b}"


def dropdown(name, options, chosen):
    """One of Buxfer's own dropdowns. options: [(value, label)]."""
    rows = "".join(f'<div class="dropdownOption {"selected " if v == chosen else ""}realOption" value="{v}">\n'
                   f'<div class="optionValue"><div class="uppercase">{escape(label)}</div></div></div>' for v, label in options)
    value = f' value="{chosen}"' if chosen else ""
    return (f'<div{value} name="{name}" class="UIPopup closed UIDropdown enabled"><div><a href="#"><div>SELECT</div></a>'
            f'<input name="{name}" type="hidden"{value}></div><div class="popupOverlayContainer">'
            f'<input class="searchInput" type="text">{rows}</div></div>')


def hidden(fields):
    return "".join(f'<input type="hidden" name="{k}" value="{escape(str(v))}">' for k, v in fields.items() if v is not None)


class Site:
    """Keeps one budget per tag as Buxfer does: saving another replaces it without a word, and a delete acts on the one
    entry that has its date, unless it's for everything."""

    def __init__(self, *entries, tags=None, others=()):
        self.tags = tags or [{"id": 1, "name": "Sample"}, {"id": 2, "name": "Left out"}]
        self.accounts = ACCOUNTS
        self.budgets = {"1": self.number(entries)} if entries else {}
        self.others = {str(i): amount for i, amount in others}   # other tags' budgets this month
        self.requests, self.posts, self.next_id = [], [], 900
        self.repeats, self.tagged, self.miscounted = [], {}, 0
        self.extra = {}  # more fields for each tagged transaction
        self.fail = lambda site, path, n: None        # -> a response instead of the usual one (n: posts so far)
        self.after_post = lambda site, form: None
        self.change_page = lambda path, body: body    # to alter one of Buxfer's answers
        self.edit_fields, self.chosen = {}, None
        self.last_as_event = False  # the delete form for an entry's last period offers only that period

    def number(self, entries):
        return [{**e, "id": str(801 + n)} for n, e in enumerate(entries)]

    @staticmethod
    def ok(html):
        return {"status": "OK", "mesg": "", "authToken": "tok", "html": html}

    ERROR = {"status": "ERROR", "mesg": pages.budgets.NO_BUDGET, "html": "<div>Error</div>"}

    def details_list(self, tag_id):
        entries = self.budgets.get(tag_id)
        if not entries:
            return self.ERROR
        rolls = any(e["rollover"] for e in entries)
        heads = ["<div>Budgeted</div>", " ", *(["Rollover"] if rolls else []), "Start", "Repeat Until", " "]
        html = "<tr>" + "".join(f"<th>{h}</th>" for h in heads) + "</tr>"
        for e in reversed(entries):
            last = ("<div>forever</div>" if e["last"] is None else "never" if e["last"] == "never" else show(e["last"]))
            q = f"eventId={e['id']}&amp;eventDate={e['start']}"
            cells = [f'<div class="UIAmount">{e["amount"]:,.2f}</div>', f"per {escape(e['every'])}",
                     *([f"<div>{'✓' if e['rollover'] else ' '}</div>"] if rolls else []), show(e["start"]), last,
                     f'<a href="/budget/edit?id=90&amp;{q}"></a>'
                     f'<a href="/budget/delete?budgetId=90&amp;{q}&amp;editMode=schedule_future"></a>']
            html += "<tr>" + "".join(f"<td>\n{c}\n</td>" for c in cells) + "</tr>"
        return self.ok(f'<div>Budget Details<table class="UIGrid UIItemList fullWidth">{html}</table>'
                       '<a href="/budget/edit?id=90&amp;editMode=schedule_future">Add Budget</a></div>')

    def with_tag(self, query):
        ids = query["accountId"].split(",") if query.get("accountId") else None  # blank: every account
        return [t for t in self.tagged.get(str(query["tagId"]), []) if (ids is None or set(ids) & set(t))
                and (str(query.get("transactionType")) != str(apix.TYPE_CODES["transfer"]) or len(t) == 2)]

    def answer(self, path, query, form):
        if path == "/apix/tags":
            return {"items": self.tags}
        if path == "/apix/accounts":
            return {"items": self.accounts}
        if path == "/apix/budgets":  # this month only
            names = {str(t["id"]): t["name"] for t in self.tags}
            now = {i: a for i, a in self.others.items()}
            for i, entries in self.budgets.items():
                for e in entries:
                    last = e["start"] if e["last"] == "never" else e["last"]
                    if e["start"] <= TODAY and (last is None or last >= month(0)):
                        now[i] = e["amount"]
            return {"budgetedItems": [{"id": int(i), "name": names.get(i, "Another"), "amounts": {
                "budgeted": {"amount": a}, "activity": {"amount": len(self.requests)}}} for i, a in now.items()],
                "otherItems": [{"id": 1, "name": "Sample", "amounts": {}}]}
        if path == "/apix/reminders":
            return {"items": self.repeats}
        if path == "/apix/transactions":
            if "," in str(query.get("accountId", "")):  # only the list page takes several accounts
                return {"error": {"message": "Sorry, an error was encountered."}}
            rows = [{"id": n, **self.extra, **({"account": {"id": int(t[0])}} if len(t) == 1 else
                                 {"fromAccount": {"id": int(t[0])}, "toAccount": {"id": int(t[1])}})}
                    for n, t in enumerate(self.with_tag(query))]
            start = int(query["navStart"]) - 1
            return {"items": rows[start:start + (10 if start == 0 else 50)]}
        if path == "/a/transactions":  # tagged: the accounts of each transaction with the tag
            n = len(self.with_tag(query)) + self.miscounted
            return self.ok(f'<span>1 - {n} of {n}</span>' if n else "<div>No transactions</div>")
        if path == "/budget/add":
            return self.wizard(query)
        if path == "/budget/edit" and "tagId" in query:
            return self.details_list(query["tagId"])
        if path == "/tag/delete":
            return self.ok(f'<form action="/w/tag/delete">{hidden({"id": query["id"]})}</form>')
        if path == "/tag/edit":
            return self.ok(f'<form action="/w/tag/edit">{hidden({"id": query["id"], "newName": "", "parentTagName": ""})}</form>')
        if path in ("/budget/edit", "/budget/delete"):
            tag_id, e = next(((t, e) for t, es in self.budgets.items() for e in es if e["id"] == query["eventId"]))
            single = e["last"] in ("never", e["start"]) or (self.last_as_event and str(e["last"]) == query["eventDate"])
            if path == "/budget/edit":
                # a budget without an account has nothing selected, and no choice for it
                options = [*([] if e["account"] == "0" else [("0", "No account")]), *((str(a["id"]), a["name"]) for a in self.accounts)]
                day, last = apix.parse_day(query["eventDate"]), e["start"] if e["last"] == "never" else e["last"]
                fields = {"budgetId": "90", "eventDate": query["eventDate"], "originalPeriodUnit": "2", "editMode": query["editMode"],
                          "tagId": tag_id, "inputType": e["type"], "budgetedAmount": f"{e['amount']:,.2f}"}
                if query["editMode"] == "event":
                    fields.update(startDate=day, stopDate=day, periodUnit="2")
                else:
                    fields.update(startDate=short(day), stopDate=short(last) if last else "", periodSize="1", customPeriodUnit="2")
                fields.update(self.edit_fields)
                chosen = ("" if e["account"] == "0" else e["account"]) if self.chosen is None else self.chosen
                return self.ok(f'<form action="/w/budget/save" method="POST">{hidden(fields)}'
                               f'{dropdown("accountId", options, chosen)}{dropdown("periodUnit", [("2", "EVERY MONTH")], "2")}'
                               '<input type="checkbox" name="isRolledOver"></form>')
            mode = "event" if single else query["editMode"]
            radios = "".join(f'<input type="radio" name="editMode" value="{m}"{" checked" if m == mode else ""}>'
                             for m in ("event", "schedule_future"))
            fields = {"eventDate": query["eventDate"], "editMode": mode, "id": query["budgetId"]}
            return self.ok(f'<form action="/w/budget/delete" method="POST">{hidden(fields)}{radios}</form>')
        if path == "/w/budget/save" and "budgetId" in form:
            self.change(form)
        elif path == "/w/budget/save":
            tag_id = next(str(t["id"]) for t in self.tags if t["name"] == form["tagName"])
            unit = form["periodUnit"]
            self.budgets[tag_id] = self.number([entry(
                apix.parse_day(form["startDate"]), "never" if unit == "never" else None, float(form["budgetedAmount"]),
                rollover=form["isRolledOver"] == "on", account=form["accountId"] or "0", type=form["inputType"], every=CODES[unit][0])])
        elif path == "/w/budget/delete":
            self.delete(form)
        elif path == "/w/tag/edit":
            old = next(t["name"] for t in self.tags if str(t["id"]) == form["id"])
            new = " / ".join(x for x in (form.get("parentTagName"), form["newName"]) if x)
            self.tags = [{**t, "name": new + t["name"][len(old):]} if f"{t['name']} / ".startswith(f"{old} / ") else t
                         for t in self.tags]
        elif path == "/w/tag/delete":
            self.tags = [t for t in self.tags if str(t["id"]) != form["id"]]
            self.budgets.pop(form["id"], None)
        else:
            raise AssertionError(path)
        self.after_post(self, form)
        return {"status": "OK", "mesg": "", "html": "the whole dashboard"}

    def wizard(self, query):
        if not query.get("stage"):
            return self.ok(f'<form action="/budget/add">{hidden({"startDate": month(0), "isRolledOver": "false"})}</form>')
        assert query["stage"] == "accountId" and query["previousStage"] == "budgetedAmount"
        tag_id = next(str(t["id"]) for t in self.tags if t["name"] == query["tagName"])
        if tag_id in self.budgets:
            return self.details_list(tag_id)
        fields = {k: query[k] for k in ("startDate", "isRolledOver", "isTagPreselected", "inputType", "tagName", "periodUnit", "budgetedAmount")}
        fields["startDate"] = month(0)  # whatever was asked for: seen live
        return self.ok(f'<form action="/w/budget/save">{hidden({**fields, "stage": "", "previousStage": "accountId"})}'
                       f'{dropdown("accountId", [(str(a["id"]), a["name"]) for a in self.accounts], None)}</form>')

    def change(self, form):
        """Buxfer splits the entry that has the date, and changes nothing in the others."""
        entries, date = self.budgets[form["tagId"]], apix.parse_day(form["eventDate"])
        assert form["budgetId"] == "90" and apix.parse_day(form["startDate"]) == date
        months = [month(n) for n in range(-30, 40)]
        at, out = months.index(date), []
        for e in entries:
            last = e["start"] if e["last"] == "never" else e["last"]
            if date < e["start"] or (last and date > last):
                out.append(e)
                continue
            if date > e["start"]:
                out.append({**e, "last": months[at - 1]})
            one = form["editMode"] == "event"
            assert one or apix.parse_day(form["stopDate"]) == last
            self.next_id += 1
            out.append({**e, "start": date, "last": date if one else last, "id": str(self.next_id), "account": form["accountId"] or "0",
                        "amount": float(form["budgetedAmount"].replace(",", "")), "rollover": form["isRolledOver"] == "on"})
            if one and (last is None or last >= months[at + 1]):
                self.next_id += 1
                out.append({**e, "start": months[at + 1], "id": str(self.next_id)})
        self.budgets[form["tagId"]] = out

    def delete(self, form):
        (tag_id, entries), = self.budgets.items()
        assert form["id"] == "90"
        date, left = apix.parse_day(form["eventDate"]), []
        if form["editMode"] != "schedule_all":
            months = [month(n) for n in range(-30, 40)]
            for e in entries:
                last = e["start"] if e["last"] == "never" else e["last"]
                if date < e["start"] or (last and date > last):  # last may be any day of the last period
                    left.append(e)
                    continue
                at = months.index(date)
                if date > e["start"]:
                    # After one period is deleted, Buxfer ends the entry the day before it; otherwise on a period's first day
                    one = form["editMode"] == "event"
                    left.append({**e, "last": date - datetime.timedelta(days=1) if one else months[at - 1]})
                if form["editMode"] == "event" and (last is None or last >= months[at + 1]):
                    self.next_id += 1
                    left.append({**e, "start": months[at + 1], "id": str(self.next_id)})
        self.budgets = {tag_id: left} if left else {}

    async def handle(self, request):
        path, query = request.url.path, dict(request.url.params)
        self.requests.append(path)
        form = None
        if request.method == "POST":
            assert query == {"__mode": "async"}
            form = dict(urllib.parse.parse_qsl((await request.aread()).decode(), keep_blank_values=True))
            assert form.pop("__authToken") == "tok"
            self.posts.append((path, form))
        r = self.fail(self, path, len(self.posts))
        r = r or httpx.Response(200, json=self.change_page(path, self.answer(path, query, form)))
        r.request = request
        return r

    def call(self, name, **args):
        return call(name, args, [answering(self.handle), signed_in()])

    def save(self, **args):
        return self.call("save_budget", **{k: v for k, v in {**NEW, **args}.items() if v is not None})

    def alter(self, apply_to="this_and_future", tag="Sample", **args):
        return self.call("save_budget", tag=tag, apply_to=apply_to, **{k: str(v) if k == "date" else v for k, v in args.items()})

    def remove(self, apply_to="whole_budget", date="", tag="Sample"):
        return self.call("delete_budget", tag=tag, apply_to=apply_to, date=str(date))

    def runs(self):
        return [(e["start"], e["last"], e["amount"]) for e in self.budgets.get("1", [])]


NEW = {"tag": "Sample", "amount": 30, "period": "month", "account_id": "11"}
REFUSED = httpx.Response(200, json={"status": "ERROR", "mesg": "Sample refusal"})


def refuse(path, n):
    """fail: Buxfer plainly refuses post n on this path."""
    return lambda site, p, posts: httpx.Response(200, json={"status": "ERROR", "mesg": "Sample refusal"}) if p == path and posts == n else None


def broken(path, n):
    """fail: this path gives no usable answer once n posts were sent."""
    return lambda site, p, posts: httpx.Response(200, text="a web page") if p == path and posts == n else None


# === list ===

def test_list_a_tags_budget():
    site = Site(entry(month(-3), month(-1), 20), entry(month(0), month(1), 1234.5, rollover=True, account="0"),
                entry(month(2), type="income", account="12"))
    text, is_error = site.call("list_budgets", tag="1")
    assert not is_error and "3 entries, oldest first" in text and "Source: Buxfer website" in text, text
    lines = [line for line in text.splitlines() if line.startswith("• ")]
    assert lines == [
        f'• 20.00 per month from {month(-3)}, last period {month(-1)} | rollover off | expense | account "Sample Account" (ID 11)',
        f"• 1,234.50 per month from {month(0)}, last period {month(1)} | rollover on | expense | no account named, so all accounts",
        f'• 30.00 per month from {month(2)}, no end | rollover off | income | account "Other Account" (ID 12)']
    assert not site.posts


def test_list_a_tag_without_a_budget_and_an_unknown_tag():
    text, is_error = Site().call("list_budgets", tag="Sample")
    assert not is_error and text.startswith("ℹ️ Buxfer shows no budget")
    text, is_error = Site().call("list_budgets", tag="Nope")
    assert is_error and "No tag named" in text


def test_list_reads_the_accounts_of_the_current_and_later_entries_first():
    site = Site(*(entry(month(n), month(n), 20 + n) for n in range(-10, 5)))
    text, _ = site.call("list_budgets", tag="Sample")
    lines = [line for line in text.splitlines() if line.startswith("• ")]
    assert site.requests.count("/budget/edit") == 1 + 12 and "only 12 were read" in text
    assert ["not read" in line for line in lines] == [False] * 7 + [True] * 3 + [False] * 5


def test_list_without_a_tag_is_as_before():
    """Check 11."""
    site = Site(entry(month(0)))
    text, _ = site.call("list_budgets")
    assert text.startswith("📊 **Buxfer Budgets** (1 total, this period)") and site.requests == ["/apix/budgets"]


# === create ===

def test_create():
    site = Site(others=[(2, 50)])
    text, is_error = site.save()
    assert not is_error and text.startswith("✅ Created the budget."), text
    assert f'• 30.00 per month from {month(0)}, no end | rollover off | expense | account "Sample Account" (ID 11)' in text
    (path, form), = site.posts
    assert path == "/w/budget/save" and form == {
        "startDate": str(month(0)), "isRolledOver": "off", "isTagPreselected": "false", "inputType": "expense",
        "tagName": "Sample", "periodUnit": "2", "budgetedAmount": "30.00", "stage": "", "previousStage": "accountId", "accountId": "11"}


@pytest.mark.parametrize("period, code, shown", [("week", "1", "per week"), ("two_weeks", "fortnight", "per 2 weeks"),
                                                 ("Year", "3", "per year"), ("once", "never", "for one period only")])
def test_every_period(period, code, shown):
    site = Site()
    text, _ = site.save(period=period, rollover=True, budget_type="income", start_date=str(month(1)), account_id=None,
                        account_name="other account")
    form = site.posts[0][1]
    assert form["startDate"] == str(month(1))  # though the form had this month's
    assert (form["periodUnit"], form["isRolledOver"], form["inputType"], form["accountId"]) == (code, "on", "income", "12")
    assert text.startswith("✅") and shown in text and "rollover on | income" in text and str(month(1)) in text, text


@pytest.mark.parametrize("args, says", [
    ({"amount": None}, "amount required"), ({"date": str(month(1))}, "only for a change"), ({"amount": 0}, "more than 0"), ({"amount": 0.004}, "more than 0"), ({"period": "day"}, "period"), ({"period": None}, "period required"), ({"tag": "Nope"}, "No tag named"),
    ({"start_date": str(month(-1))}, "can't be before"), ({"start_date": "soon"}, "isn't a real one"),
    ({"start_date": "2999-01-31"}, "after the 28th"), ({"account_name": "Sample Account"}, "not both"),
    ({"account_id": "99"}, "No account with id"), ({"apply_to": "one_period"}, "apply_to")])
def test_a_create_that_is_refused(args, says):
    """Check 2."""
    site = Site()
    text, is_error = site.save(**args)
    assert is_error and says in text and not site.posts, text


@pytest.mark.parametrize("have", [entry(month(0)), entry(month(-4), month(-2)), entry(month(-2), "never"), entry(month(2))],
                         ids=["now", "ended", "once", "not started"])
def test_a_tag_with_a_budget_is_refused(have):
    """Check 3: /apix/budgets shows only the first of these."""
    site = Site(have)
    text, is_error = site.save(amount=99)
    assert is_error and "has a budget already" in text and "• 30.00" in text and "whole_budget" in text and not site.posts


def test_each_sign_of_a_budget_is_enough():
    """Check 3: any one of the three, or an answer we don't know."""
    listed = Site(others=[(1, 5)])
    no_form = Site()
    no_form.change_page = lambda path, body: Site.ERROR if path == "/budget/add" and "/apix/budgets" in no_form.requests else body
    in_list = Site()
    page = Site(entry(month(3))).details_list("1")
    in_list.change_page = lambda path, body: page if path == "/budget/edit" else body
    unknown = Site()
    unknown.change_page = lambda path, body: {"status": "ERROR", "mesg": "Something new"} if path == "/budget/edit" else body
    changed = Site()
    changed.change_page = lambda path, body: Site.ok("<p>No list</p>") if path == "/budget/edit" else body
    for site, says in ((listed, "don't agree"), (no_form, "don't agree"), (in_list, "has a budget already"),
                       (unknown, "returned an error"), (changed, "isn't as expected")):
        text, is_error = site.save()
        assert is_error and says in text and not site.posts, text


@pytest.mark.parametrize("old, new", [
    ('name="accountId" class', 'name="x" class'), ('name="isRolledOver"', 'name="x"'), ('value="Sample"', 'value="Left out"'), (f'value="{month(0)}"', 'value="soon"'),
    ('value="30.00"', 'value="3.00"'), ('realOption" value="11"', 'realOption" value="13"'), ("/w/budget/save", "/w/elsewhere")])
def test_a_changed_form_stops_a_create(old, new):
    """Check 7."""
    site = Site()
    site.change_page = lambda path, body: {**body, "html": body["html"].replace(old, new)} if path == "/budget/add" else body
    if "soon" in new:  # in the last step only: the first has it too
        site.change_page = lambda path, body: ({**body, "html": body["html"].replace(old, new)}
                                               if path == "/budget/add" and "/w/budget/save" in body["html"] else body)
    text, is_error = site.save()
    assert is_error and not site.posts, text


def test_a_create_that_cannot_be_read_back():
    """Check 9."""
    def gone(site, form):
        site.budgets.clear()

    def twice(site, form):
        site.budgets["1"] = site.number([entry(month(0)), entry(month(5))])
    for after, fail in ((gone, None), (twice, None), (None, broken("/budget/edit", 1)), (None, broken("/apix/budgets", 1))):
        site = Site()
        site.after_post = after or site.after_post
        site.fail = fail or site.fail
        text, is_error = site.save()
        assert not is_error and text.startswith("⚠️ Buxfer accepted this") and "Don't send it again" in text and len(site.posts) == 1, text


def test_a_create_that_saves_something_else(log):
    site = Site(others=[(2, 50)])

    def after(site, form):
        site.budgets["1"][0]["rollover"] = True
        site.others["2"] = 60
    site.after_post = after
    text, is_error = site.save()
    assert not is_error and text.startswith("⚠️ Created") and "Not saved as asked: rollover" in text
    assert 'Tag 2 "Left out": budgeted 50.00 → 60.00' in text and log()[0]["result"] == "check"


def test_a_parents_total_may_change():
    site = Site(tags=[{"id": 5, "name": "Home"}, {"id": 1, "name": "Home / Sample", "parentId": 5}], others=[(5, 10)])
    site.after_post = lambda site, form: site.others.update({"5": 40})
    text, _ = site.save(tag="Home / Sample")
    assert text.startswith("✅"), text


def test_an_unclear_answer_to_a_create():
    site = Site()
    site.fail = broken("/w/budget/save", 1)
    text, is_error = site.save()
    assert is_error and "may or may not have gone through" in text and "list_budgets" in text and len(site.posts) == 1


# === delete ===

THREE = (entry(month(-2), month(1), 20), entry(month(2), month(3), 30), entry(month(4), None, 40))


def test_delete_one_period(log):
    site = Site(entry(month(-2)))
    text, is_error = site.remove("one_period", month(1))
    assert not is_error and text.startswith(f"🗑️ Deleted the period from {month(1)}") and "can't be put back" in text, text
    assert site.runs() == [(month(-2), month(1) - datetime.timedelta(days=1), 30), (month(2), None, 30)]
    assert site.posts == [("/w/budget/delete", {"eventDate": str(month(1)), "editMode": "event", "id": "90"})]
    line, = log()
    assert line["ids"] == ["1"] and line["result"] == "ok" and line["apply_to"] == "one_period"
    assert "30" not in json.dumps({k: v for k, v in line.items() if k != "time"}) and "Sample" not in json.dumps(line) and str(month(1)) not in json.dumps(line)


def test_an_entry_that_ends_the_day_before_a_deleted_period():
    """Seen live: after one_period, Repeat Until is that day, not the first day of the entry's last period."""
    site = Site(entry(month(-1)))
    assert site.remove("one_period", month(1))[0].startswith("🗑️")
    assert site.runs()[0][1] == month(1) - datetime.timedelta(days=1)
    text, _ = site.call("list_budgets", tag="Sample")
    assert f"from {month(-1)}, last period {month(0)}" in text
    site.last_as_event = True
    assert site.remove("one_period", month(0))[0].startswith("🗑️")
    text, _ = site.call("list_budgets", tag="Sample")
    assert f"for one period only, from {month(-1)}" in text and len(site.budgets["1"]) == 2
    assert site.remove("this_and_future", month(2))[0].startswith("🗑️") and len(site.budgets["1"]) == 1


@pytest.mark.parametrize("every, start, until, last", [
    ("month", "2026-12-01", "2027-01-31", "2027-01-01"), ("week", "2026-12-01", "2026-12-21", "2026-12-15"),
    ("month", "2026-10-01", "2026-10-31", "2026-10-01"), ("month", "2026-12-01", "2027-01-01", "2027-01-01"),
    ("blue moon", "2026-12-01", "2027-01-31", "2027-01-31")])
def test_the_last_period_is_given_by_its_first_day(every, start, until, last):
    day = datetime.date.fromisoformat
    got, = pages.budgets.parse_budget_list(Site(entry(day(start), day(until), every=every)).details_list("1")["html"])
    assert got["last"] == day(last)


def test_delete_from_a_date_on_goes_through_the_entries_last_first():
    """Check 8."""
    site = Site(*THREE)
    text, _ = site.remove("this_and_future", month(0))
    assert text.startswith(f"🗑️ Deleted the budget from {month(0)} on"), text
    assert [f["eventDate"] for _, f in site.posts] == [str(month(4)), str(month(2)), str(month(0))]
    assert {f["editMode"] for _, f in site.posts} == {"schedule_future"} and site.runs() == [(month(-2), month(-1), 20)]
    assert text.count("• ") == 4 and text.count("Sample Account") == 3


@pytest.mark.parametrize("entries", [[entry(month(0))], THREE, [entry(month(-3), "never")], [entry(month(3))], [entry(month(-5), month(-3))]],
                         ids=["one", "three", "once", "not started", "ended"])
def test_delete_the_whole_budget(entries):
    site = Site(*entries, others=[(2, 50)])
    text, _ = site.remove()
    assert text.startswith("🗑️ Deleted the whole budget") and not site.budgets and len(site.posts) == 1, text
    assert text.count("Sample Account") == len(entries) and "put back" not in text


def test_a_whole_budget_of_single_periods_is_not_cut_to_one():
    """Buxfer's form may offer only the one period, and the server never takes that for everything."""
    site = Site(entry(month(0), month(0)), entry(month(1), month(1)))
    text, is_error = site.remove()
    assert is_error and "only one period" in text and "in Buxfer" in text and not site.posts
    site = Site(entry(month(0), month(0)), entry(month(1)))
    assert site.remove()[0].startswith("🗑️") and site.posts[0][1]["editMode"] == "schedule_all" and not site.budgets


def test_a_single_last_period():
    site = Site(entry(month(-1), month(-1)), entry(month(0), month(0)))
    text, _ = site.remove("this_and_future", month(0))
    assert text.startswith("🗑️") and site.posts[0][1]["editMode"] == "event" and len(site.runs()) == 1


@pytest.mark.parametrize("apply_to, date, says", [
    ("whole_budget", month(0), "can't be used"), ("one_period", "", "date is required"), ("this_and_future", "", "date is required"),
    ("all", month(0), "apply_to"), ("one_period", month(-1), "is past"), ("one_period", month(1).replace(day=9), f"which is {month(1)}"),
    ("one_period", month(-7), "starts later"), ("one_period", month(9), "no period on"), ("one_period", "2025-02-30", "isn't a real one")])
def test_a_delete_that_is_refused(apply_to, date, says):
    """Checks 1 and 2."""
    site = Site(entry(month(-2), month(3)))
    text, is_error = site.remove(apply_to, date)
    assert is_error and says in text and not site.posts, text


def test_a_tag_without_a_budget_cannot_be_deleted():
    text, is_error = Site().remove()
    assert is_error and "shows no budget" in text


def test_refused_part_way_then_called_again():
    """Check 8: a plain refusal invites the same call, which finishes the rest."""
    site = Site(*THREE)
    site.fail = refuse("/w/budget/delete", 2)
    text, is_error = site.remove("this_and_future", month(0))
    assert not is_error and text.startswith("⚠️ Deleted 1 of 3 entries") and "make the same call again" in text and "Sample refusal" in text
    assert text.index("Deleted from the date on (as it was):") < text.index("40.00") < text.index("Not deleted:") < text.index("30.00") < text.index("Not sent:") < text.index("• 20.00")
    site.fail = lambda *a: None
    text, _ = site.remove("this_and_future", month(0))
    assert text.startswith("🗑️") and [f["eventDate"] for _, f in site.posts[2:]] == [str(month(2)), str(month(0))]


@pytest.mark.parametrize("fail, says", [(broken("/w/budget/delete", 2), "Unclear whether it was deleted"),
                                        (broken("/budget/edit", 1), "couldn't be read again")])
def test_unclear_part_way(fail, says, log):
    """Check 8."""
    site = Site(*THREE)
    site.fail = fail
    text, is_error = site.remove("this_and_future", month(0))
    assert not is_error and text.startswith("⚠️ Deleted 1 of 3") and says in text and "Look with list_budgets" in text
    assert "same call again" not in text and log()[0]["result"] == "check"


def test_every_form_is_checked_before_the_first_delete():
    for days in range(3):
        site = Site(*THREE)
        bad = [month(0), month(2), month(4)][days]

        def change(path, body, bad=bad):
            if path == "/budget/delete" and f'value="{bad}"' in body["html"]:
                return {**body, "html": body["html"].replace('name="id"', 'name="x"')}
            return body
        site.change_page = change
        text, is_error = site.remove("this_and_future", month(0))
        assert is_error and "isn't for this budget" in text and not site.posts, text


def test_a_form_that_changes_part_way_says_to_look_first():
    site = Site(*THREE)
    site.change_page = lambda path, body: ({**body, "html": body["html"].replace('name="id"', 'name="x"')}
                                           if path == "/budget/delete" and site.posts else body)
    text, is_error = site.remove("this_and_future", month(0))
    assert not is_error and text.startswith("⚠️ Deleted 1 of 3") and "Look with list_budgets" in text
    assert "same call again" not in text and len(site.posts) == 1


@pytest.mark.parametrize("last_as_event", [False, True])
def test_from_the_last_period_of_a_longer_entry(last_as_event):
    site = Site(entry(month(-2), month(1)))
    site.last_as_event = last_as_event
    text, _ = site.remove("this_and_future", month(1))
    left = month(1) - datetime.timedelta(days=1) if last_as_event else month(0)
    assert text.startswith("🗑️") and site.runs() == [(month(-2), left, 30)], text
    assert site.posts[0][1]["editMode"] == ("event" if last_as_event else "schedule_future")
    site = Site(entry(month(-2), month(1)))  # not the last period: "event" would leave one
    site.change_page = lambda path, body: ({**body, "html": body["html"].replace('value="schedule_future"', 'value="event"')}
                                           if path == "/budget/delete" else body)
    assert site.remove("this_and_future", month(0))[1] and not site.posts


def test_a_part_that_changed_meanwhile_stops_the_rest():
    site = Site(*THREE)
    site.after_post = lambda s, form: s.budgets["1"][1].update(amount=31.0) if len(s.budgets["1"]) > 1 else None
    text, _ = site.remove("this_and_future", month(0))
    assert text.startswith("⚠️ Deleted 1 of 3") and len(site.posts) == 1


def test_an_unclear_first_delete_is_a_failure():
    """Check 9."""
    site = Site(entry(month(0)))
    site.fail = broken("/w/budget/delete", 1)
    text, is_error = site.remove()
    assert is_error and "may or may not have gone through" in text and "list_budgets" in text


def test_at_most_twelve_deletes():
    """Check 8, and check 7: the whole budget is one post, however many entries it has."""
    many = [entry(month(n), month(n) if n < 12 else None, 20 + n) for n in range(13)]
    site = Site(*many)
    text, is_error = site.remove("this_and_future", month(0))
    assert is_error and "13 entries" in text and f"date={month(1)}" in text and not site.posts
    assert site.remove("this_and_future", month(1))[0].startswith("🗑️") and len(site.posts) == 12
    site = Site(*many)
    assert site.remove()[0].startswith("🗑️") and len(site.posts) == 1


def test_one_unreadable_form_stops_a_whole_delete():
    """Check 7."""
    site = Site(*(entry(month(n), month(n) if n < 12 else None, 20 + n) for n in range(13)))
    site.fail = lambda s, path, n: REFUSED if path == "/budget/edit" and s.requests.count(path) == 14 else None
    text, is_error = site.remove()
    assert is_error and not site.posts, text


@pytest.mark.parametrize("fields, chosen", [
    ({"tagId": "2"}, None), ({"budgetId": "91"}, None), ({"budgetedAmount": "31.00"}, None), ({"budgetedAmount": None}, None),
    ({"eventDate": "2020-01-01"}, None), ({"inputType": None}, None), ({}, ""), ({}, "x7")])
def test_an_edit_form_that_is_not_as_expected(fields, chosen):
    """Check 7, with no limits set: nothing selected isn't "No account"."""
    site = Site(entry(month(0)))
    site.edit_fields, site.chosen = fields, chosen
    text, is_error = site.remove()
    assert is_error and not site.posts, text


@pytest.mark.parametrize("old, new", [("editMode", "x"), ('value="90"', 'value="91"'), ("eventDate", "x"),
                                      ('value="schedule_all"', 'value="schedule_event"'), ("/w/budget/delete", "/w/other")])
def test_a_changed_delete_form_stops(old, new):
    site = Site(entry(month(0)))
    site.change_page = lambda path, body: {**body, "html": body["html"].replace(old, new)} if path == "/budget/delete" else body
    text, is_error = site.remove()
    assert is_error and not site.posts, text


@pytest.mark.parametrize("old, new", [
    ("Rollover", "Carry over"), ("✓", "yes"), ("Repeat Until", "Until"), ("<th>Start</th>", ""), ("30.00", "about 30"),
    ("budgetId=90", "budgetId=91"), ("forever", "always"), ("UIItemList", "x")])
def test_a_list_that_is_not_as_expected(old, new):
    """Check 6: an unknown header or cell is never taken for "no rollover"."""
    site = Site(entry(month(0), rollover=True))
    site.change_page = lambda path, body: {**body, "html": body["html"].replace(old, new)} if "html" in body else body
    text, is_error = site.remove()
    assert is_error and "isn't as expected" in text and not site.posts, text


def test_how_often_is_unknown():
    for every in ("blue moon", "0 months"):
        site = Site(entry(month(0), every=every))
        assert site.remove("one_period", month(0))[1]
    text, is_error = site.remove("one_period", month(0))
    assert is_error and "can't be told" in text and not site.posts
    assert site.remove()[0].startswith("🗑️")


def test_a_delete_that_cannot_be_read_back():
    """Check 9."""
    for fail in (broken("/budget/edit", 1), broken("/apix/budgets", 1), broken("/budget/add", 1)):
        site = Site(entry(month(0)))
        site.fail = fail
        text, is_error = site.remove()
        assert not is_error and text.startswith("⚠️ Buxfer accepted this") and "• 30.00" in text and "Don't send it again" in text, text


def test_nothing_was_changed_is_not_said_after_a_save():
    """The read-back's own error may say so, but only the read changed nothing."""
    def no_account(site):
        def page(path, body):
            return body if path != "/budget/edit" or not site.posts else {**body, "html": body["html"].replace(" selected ", " ")
                                                                         .replace('value="11" name="accountId"', 'name="accountId"')
                                                                         .replace('name="accountId" type="hidden" value="11"', 'name="accountId" type="hidden"')}
        site.change_page = page
        return site
    for act in (lambda: no_account(Site()).save(), lambda: no_account(Site(entry(month(0)))).alter(amount=45)):
        text, is_error = act()
        assert not is_error and text.startswith("⚠️ Buxfer accepted this") and "can't be told" in text, text
        assert "nothing was changed" not in text.lower(), text


@pytest.mark.parametrize("options, value", [([("0", "No account")], ""), ([("", "Pick one")], ""), ([], None), ([], "11")])
def test_only_the_known_form_means_no_account(options, value):
    """Nothing selected is all accounts only in the form Buxfer gives for such a budget: no choice for none, and a blank."""
    site = Site(entry(month(0), account="0"))
    accounts = [(str(a["id"]), a["name"]) for a in site.accounts]
    odd = dropdown("accountId", [*options, *accounts], None).replace(
        '<input name="accountId" type="hidden">', "" if value is None else f'<input name="accountId" type="hidden" value="{value}">')
    site.change_page = lambda path, body: {**body, "html": body["html"].replace(dropdown("accountId", accounts, None), odd)} if (
        path == "/budget/edit") else body
    text, is_error = site.remove()
    assert is_error and "can't be told" in text and not site.posts, text
    site.change_page = lambda path, body: {**body, "html": body["html"].replace(  # an account selected beside the blank
        'class="dropdownOption realOption" value="11"', 'class="dropdownOption selected realOption" value="11"')} if (
        path == "/budget/edit") else body
    text, is_error = site.remove()
    assert is_error and "can't be told" in text and not site.posts, text
    site.change_page = lambda path, body: body
    assert site.remove()[0].startswith("🗑️")


def test_gone_from_the_list_is_not_enough():
    """After a whole delete the other two signs must agree."""
    for page in ("/apix/budgets", "/budget/add"):
        site = Site(entry(month(0)))
        still = site.answer("/apix/budgets", {}, None) if page == "/apix/budgets" else Site.ERROR
        site.change_page = lambda path, body, page=page, still=still: still if path == page and site.posts else body
        text, is_error = site.remove()
        assert not is_error and text.startswith("⚠️ Buxfer accepted this") and "don't agree" in text, text


def test_a_later_period_of_a_budget_that_starts_late_in_a_month():
    start = datetime.date(TODAY.year + 1, 1, 31)
    site = Site(entry(start))
    text, is_error = site.remove("one_period", start.replace(month=3))
    assert is_error and "after the 28th" in text and not site.posts


def test_the_shown_start_must_match_the_link():
    site = Site(entry(month(0)))
    site.change_page = lambda path, body: ({**body, "html": body["html"].replace(f"<td>\n{show(month(0))}", f"<td>\n{show(month(-1))}")}
                                           if "html" in body else body)
    text, is_error = site.remove()
    assert is_error and "isn't as expected" in text and not site.posts


def test_a_long_list_is_cut():
    day = datetime.timedelta(days=1)
    rows = [entry(TODAY + day * n, TODAY + day * n) for n in range(103)]
    text, _ = Site(*rows).call("list_budgets", tag="Sample")
    assert text.count("\n• ") == 100 and "Only the last 100" in text and f"from {TODAY + day * 102}" in text


def test_a_delete_that_takes_too_much_or_too_little():
    site = Site(*THREE, others=[(2, 50)])
    site.after_post = lambda s, form: (s.budgets["1"].pop(), s.others.pop("2"))
    text, is_error = site.remove("one_period", month(2))
    assert not is_error and text.startswith("⚠️") and "Expected to be left:" in text and "50.00 → none" in text
    site = Site(entry(month(0)))
    site.delete = lambda form: None
    text, _ = site.remove()
    assert text.startswith("⚠️ Buxfer accepted deleting") and "Left now:" in text


# === change ===

def test_change_one_period(log):
    site = Site(entry(month(-2), rollover=True), others=[(2, 50)])
    text, is_error = site.alter("one_period", date=month(1), amount=45)
    assert not is_error and text.startswith(f"✅ Changed the budget for the period from {month(1)}."), text
    assert site.runs() == [(month(-2), month(0), 30), (month(1), month(1), 45), (month(2), None, 30)]
    (path, form), = site.posts
    assert path == "/w/budget/save" and (form["editMode"], form["budgetedAmount"], form["isRolledOver"], form["accountId"]) == ("event", "45.00", "on", "11")
    assert text.index("It was:") < text.index("• 30.00") < text.index("Now:") < text.index("• 45.00") and "rollover on" in text
    line, = log()
    assert (line["action"], line["apply_to"], line["fields"], line["result"]) == ("change", "one_period", ["amount"], "ok")
    assert "45" not in json.dumps({k: v for k, v in line.items() if k != "time"}) and "Sample" not in json.dumps(line)


@pytest.mark.parametrize("args, now", [
    ({"amount": 45.5}, (45.5, True, "11")), ({"rollover": False}, (30, False, "11")), ({"account_name": "Other Account"}, (30, True, "12")),
    ({"account_id": "12", "amount": "1,250", "rollover": False}, (1250, False, "12"))])
def test_only_what_was_asked_changes(args, now):
    """Check 6: the form never shows that rollover is on."""
    site = Site(entry(month(-1), month(5), rollover=True))
    text, _ = site.alter(date=month(2), **args)
    before, after = site.budgets["1"]
    assert text.startswith("✅"), text
    assert (after["amount"], after["rollover"], after["account"]) == now and after["last"] == month(5)
    assert (before["last"], before["amount"], before["rollover"], before["account"]) == (month(1), 30, True, "11")


def test_change_without_a_date_starts_at_the_current_period():
    site = Site(entry(month(-2)))
    text, _ = site.alter(amount=40)
    assert text.startswith(f"✅ Changed the budget from {month(0)} on.") and site.runs() == [(month(-2), month(-1), 30), (month(0), None, 40)]
    for entries, first in (([entry(month(2))], month(2)), ([entry(month(-3), month(-1)), entry(month(1))], month(1))):  # check 2
        site = Site(*entries)
        text, _ = site.alter(amount=40)
        assert text.startswith(f"✅ Changed the budget from {first} on.") and site.runs()[-1] == (first, None, 40), text
    text, is_error = Site(entry(month(-3), month(-1))).alter(amount=40)
    assert is_error and "has ended" in text


def test_change_every_later_entry_last_first():
    """Check 8, and those already as asked aren't sent."""
    site = Site(entry(month(-2), month(1), 20), entry(month(2), month(3), 35), entry(month(4), month(4), 50), entry(month(5), None, 40))
    text, _ = site.alter(amount=35)
    assert text.startswith("✅"), text
    assert [f["eventDate"] for _, f in site.posts] == [str(month(5)), str(month(4)), str(month(0))]
    assert {r[2] for r in site.runs() if r[0] >= month(0)} == {35} and site.runs()[0] == (month(-2), month(-1), 20)
    assert text.index("• 20.00") < text.index("• 50.00") < text.index("• 40.00") < text.index("Now:")
    text, _ = site.alter(amount=35)
    assert text.startswith("ℹ️") and "nothing was changed" in text and len(site.posts) == 3


def test_buxfer_may_join_or_split_entries_with_the_same_values():
    site = Site(entry(month(0), month(1), 20), entry(month(2), None, 40))
    site.after_post = lambda s, f: s.budgets.update({"1": s.number([entry(month(0), None, 40)])}) if len(s.posts) == 1 else None
    assert site.alter(date=month(0), amount=40)[0].startswith("✅")


def test_joined_to_the_entry_before():
    """The account is still read, and a wrong one is no ✅."""
    for apply_to, last in (("this_and_future", None), ("one_period", month(1))):
        for account, sign in (("11", "✅"), ("12", "⚠️ Buxfer accepted the change")):
            site = Site(entry(month(0), month(0), 20), entry(month(1), last, 30))
            site.after_post = lambda s, f, account=account, last=last: s.budgets.update({"1": s.number([entry(month(0), last, 20, account=account)])})
            text, _ = site.alter(apply_to, date=month(1), amount=20)
            assert text.startswith(sign) and "• 20.00" in text[text.index("Now:"):], text


def test_a_date_without_a_year_is_this_year():
    today = datetime.date.today()
    form_date = tools.budgets.form_date
    this, following = datetime.date(today.year, 12, 1), datetime.date(today.year + 1, 12, 1)
    assert form_date("1 Dec", this) == this and form_date(f"1 Dec {today.year + 1}", following) == following
    with pytest.raises(apix.BuxferError):
        form_date("1 Dec", following)


def test_a_form_for_the_entrys_own_start_stops_a_change():
    site = Site(entry(month(-2)))
    site.edit_fields = {"startDate": show(month(-2))}
    text, is_error = site.alter(date=month(1), amount=5)
    assert is_error and "date in Buxfer's edit form" in text and not site.posts


@pytest.mark.parametrize("args, says", [
    ({"apply_to": "one_period", "amount": 5}, "date is required"), ({}, "something to change"), ({"period": "month", "amount": 5}, "period can't be used"),
    ({"start_date": "2999-01-01", "budget_type": "income"}, "budget_type, start_date can't"), ({"apply_to": "whole_budget", "amount": 5}, "apply_to"),
    ({"amount": 0}, "more than 0"), ({"amount": 5, "tag": "Nope"}, "No tag named"), ({"amount": 5, "date": month(-1)}, "is past"),
    ({"amount": 5, "date": month(1).replace(day=9)}, f"which is {month(1)}"), ({"amount": 5, "date": month(8)}, "no period on"),
    ({"amount": 5, "tag": "Left out"}, "none to change"), ({"account_id": "99"}, "No account with id"), 
    ({"account_id": "11", "account_name": "Sample Account"}, "not both")])
def test_a_change_that_is_refused(args, says):
    """Checks 1 and 2."""
    site = Site(entry(month(-2), month(3)))
    text, is_error = site.alter(**args)
    assert is_error and says in text and not site.posts, text


def test_a_change_with_accounts_limited(monkeypatch):
    """Check 4: old and new, on every entry touched."""
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample Account")
    two = (entry(month(0), month(1)), entry(month(2), account="12"))
    for entries, args in ((two, {"amount": 5}), (two, {"account_id": "11"}), ([entry(month(0))], {"account_id": "12"}),
                          ([entry(month(0))], {"account_id": "all"}), ([entry(month(0), account="0")], {"account_id": "11"})):
        site = Site(*entries)
        text, is_error = site.alter(**args)
        assert is_error and text.startswith("🔒") and "BUXFER_WRITE_ACCOUNTS" in text and not site.posts, text
    assert Site(*two).alter("one_period", date=month(1), amount=5)[0].startswith("✅")
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Left out")
    assert "BUXFER_WRITE_TAGS" in Site(entry(month(0))).alter(amount=5)[0]


def test_deletes_off_leaves_changes_on(monkeypatch):
    """Check 5."""
    monkeypatch.setenv("BUXFER_ALLOW_DELETE", "no")
    assert Site(entry(month(0))).alter(amount=5)[0].startswith("✅")
    monkeypatch.setenv("BUXFER_WRITES", "transactions")
    site = Site(entry(month(0)))
    assert "BUXFER_WRITES" in site.alter(amount=5)[0] and not site.requests


@pytest.mark.parametrize("fields, chosen", [
    ({"tagId": "2"}, None), ({"budgetId": "91"}, None), ({"budgetedAmount": "31.00"}, None), ({"editMode": "event"}, None), ({"editMode": "x"}, None),
    ({"startDate": "3 Feb 2020"}, None), ({"stopDate": ""}, None), ({"stopDate": "3 Feb 2020"}, None), ({"stopDate": str(month(0))}, None), ({"periodSize": None}, None), ({"periodUnit": None}, None),
    ({}, ""), ({}, "x7")])
def test_an_edit_form_that_stops_a_change(fields, chosen):
    """Check 7."""
    site = Site(entry(month(0), month(3)))
    site.edit_fields, site.chosen = fields, chosen
    if "periodUnit" in fields:
        site.change_page = lambda path, body: {**body, "html": body["html"].replace("periodUnit", "x")} if path == "/budget/edit" else body
    text, is_error = site.alter(amount=5)
    assert is_error and not site.posts, text


def test_a_form_that_no_longer_fits_stops_a_change():
    """The account or type isn't as it was a moment ago, or the new account isn't offered."""
    for fields, chosen, args in (({}, "12", {"amount": 5}), ({"inputType": "income"}, None, {"amount": 5}), ({}, None, {"account_id": "13"})):
        site = Site(entry(month(0)))
        site.accounts = [*ACCOUNTS, {"id": 13, "name": "New Account"}]

        def change(path, body, site=site, fields=fields, chosen=chosen):
            if path == "/budget/edit" and "<form" in body["html"]:  # the form after this one is another
                site.edit_fields, site.chosen, site.accounts = fields, chosen, ACCOUNTS
            return body
        site.change_page = change
        text, is_error = site.alter(**args)
        assert is_error and not site.posts, text


def test_a_change_that_stops_part_way():
    """Check 8."""
    site = Site(*THREE)
    site.fail = refuse("/w/budget/save", 2)
    text, is_error = site.alter(amount=99)
    assert not is_error and text.startswith("⚠️ Changed 1 of 3 entries") and f"same call again, with date={month(0)}" in text and "put back" not in text
    site.fail = lambda *a: None
    assert site.alter(amount=99)[0].startswith("✅") and [f["eventDate"] for _, f in site.posts[2:]] == [str(month(2)), str(month(0))]
    site = Site(*THREE)
    site.fail = broken("/w/budget/save", 2)
    text, _ = site.alter(amount=99)
    assert text.startswith("⚠️ Changed 1 of 3") and "Unclear whether it was changed" in text and "same call again" not in text


def test_at_most_twelve_changes():
    """Check 8: only the entries still to be sent count."""
    many = [entry(month(n), month(n) if n < 12 else None, 20 + n) for n in range(13)]
    site = Site(*many)
    text, is_error = site.alter(amount=99)
    assert is_error and "13 entries" in text and f"date={month(1)}" in text and not site.posts
    assert site.alter(amount=25)[0].startswith("✅") and len(site.posts) == 12


def test_a_change_that_reads_back_otherwise():
    """Check 9."""
    def rollover_off(s, form):
        s.budgets["1"][-1]["rollover"] = False

    def earlier(s, form):
        s.budgets["1"][0]["amount"] = 1

    def account(s, form):
        s.budgets["1"][-1]["account"] = "12"

    def other(s, form):
        s.others["2"] = 60
    def income(s, form):
        s.budgets["1"][-1]["type"] = "income"

    for after, says in ((rollover_off, "rollover"), (income, "type of the entry"), (earlier, "All entries now"), (account, "account of the entry"), (other, "50.00 → 60.00")):
        site = Site(entry(month(-1), rollover=True), others=[(2, 50)])
        site.after_post = after
        text, is_error = site.alter(amount=5)
        assert not is_error and text.startswith("⚠️ Buxfer accepted the change") and says in text and "Don't send it again" in text, text
    site = Site(entry(month(0)))
    site.fail = broken("/budget/edit", 1)
    text, is_error = site.alter(amount=5)
    assert not is_error and text.startswith("⚠️ Buxfer accepted this") and "• 30.00" in text
    site = Site(entry(month(0)))
    site.fail = broken("/w/budget/save", 1)
    text, is_error = site.alter(amount=5)
    assert is_error and "may or may not have gone through" in text


# === dates ===

@pytest.mark.parametrize("unit, size, n, expected", [("week", 1, 5, "2025-01-05"), ("week", 2, 2, "2024-12-29"),
                                                     ("month", 1, 3, "2025-03-01"), ("month", 3, 1, "2025-03-01"), ("year", 1, 2, "2026-12-01")])
def test_periods(unit, size, n, expected):
    e = {"start": datetime.date(2024, 12, 1), "unit": unit, "size": size}
    day = pages.budgets.add_periods(e, n)
    assert str(day) == expected and pages.budgets.period_at(e, day)[0] == day
    assert pages.budgets.period_at(e, day - datetime.timedelta(days=1))[1] == day


# === limits ===

def test_limits_on_tags_and_accounts(monkeypatch):
    """Check 4."""
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Left out")
    for text, is_error in (Site().save(), Site(entry(month(0))).remove()):
        assert is_error and text.startswith("🔒") and "BUXFER_WRITE_TAGS" in text
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample")
    for limit in ("Sample*", "11"):
        monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", limit)
        sites = [Site(), Site(), Site(entry(month(0), month(1), account="12"), entry(month(2))), Site(entry(month(0), account="0"))]
        answers = [sites[0].save(account_id="12"), sites[1].save(account_id="all"), sites[2].remove(), sites[3].remove()]
        assert all(e and t.startswith("🔒") and "BUXFER_WRITE_ACCOUNTS" in t for t, e in answers), answers
        assert not any(s.posts for s in sites)
        assert Site().save()[0].startswith("✅") and Site(entry(month(0))).remove()[0].startswith("🗑️")
        # an entry that isn't touched may have another account
        site = Site(entry(month(0), month(1), account="12"), entry(month(2)))
        assert site.remove("this_and_future", month(2))[0].startswith("🗑️")


def test_a_budget_for_all_accounts(monkeypatch):
    """Check 4, and check 18 over the fake Buxfer: created, changed to one account and back, and deleted."""
    for limit in (None, "all", "*"):
        if limit:
            monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", limit)
        for account in (None, "all"):
            site = Site()
            text, _ = site.save(account_id=account)
            assert text.startswith("✅") and "so all accounts" in text and site.posts[-1][1]["accountId"] == "", text
            text, _ = site.alter(account_id="11")
            assert text.startswith("✅") and site.budgets["1"][-1]["account"] == "11" == site.posts[-1][1]["accountId"], text
            text, _ = site.alter(account_id="all")
            assert text.startswith("✅") and site.budgets["1"][-1]["account"] == "0" == site.posts[-1][1]["accountId"], text
            text, _ = site.alter(amount=45)  # the account stays as it is
            assert text.startswith("✅") and site.budgets["1"][-1]["account"] == "0" and not site.posts[-1][1]["accountId"], text
            assert "nothing was changed" in site.alter(account_id="all")[0]
            assert site.remove()[0].startswith("🗑️")
    # one entry is for all accounts already, and its form has no choice for that
    site = Site(entry(month(0), month(1), account="0"), entry(month(2)))
    text, _ = site.alter(amount=45, account_id="all")
    assert text.startswith("✅") and [f["accountId"] for _, f in site.posts] == ["0", ""], text
    site = Site()
    site.after_post = lambda s, form: s.budgets["1"][0].update(account="11")  # Buxfer picks one by itself
    assert "Not saved as asked: account_id" in site.save(account_id="all")[0]
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample Account, Other *")
    for answer in (Site().save(account_id=None), Site().save(account_id="all"), Site(entry(month(0))).alter(account_id="all")):
        assert answer[1] and "is for all accounts, and BUXFER_WRITE_ACCOUNTS allows only some" in answer[0], answer


@pytest.mark.parametrize("options, chosen", [([("0", "No account")], None), ([("", "No account")], None), ([], "11"), ([], "77")])
def test_a_blank_account_must_mean_none(options, chosen):
    site = Site()
    choices = [*options, *((str(a["id"]), a["name"]) for a in site.accounts)]
    site.change_page = lambda path, body: body if path != "/budget/add" or "dropdownOption" not in body["html"] else {
        **body, "html": body["html"].replace(dropdown("accountId", choices[len(options):], None), dropdown("accountId", choices, chosen))}
    text, is_error = site.save(account_id="all")
    assert is_error and "for no account" in text and not site.posts, text
    if not chosen:
        assert site.save(account_id="11")[0].startswith("✅")


def test_a_selected_account_beside_a_blank_field():
    site = Site()
    site.change_page = lambda path, body: body if path != "/budget/add" else {
        **body, "html": body["html"].replace('class="dropdownOption realOption" value="11"', 'class="dropdownOption selected realOption" value="11"')}
    text, is_error = site.save(account_id="all")
    assert is_error and "for no account" in text and not site.posts, text


def on_archived():
    """A budget on account 77. Buxfer lists only active accounts, so the form has the account's id, and no choice for it."""
    return Site(entry(month(0), account="77"))


@pytest.mark.parametrize("limit", ["77", "all", None])
def test_a_budget_on_an_archived_account(monkeypatch, limit):
    monkeypatch.delenv("BUXFER_WRITE_ACCOUNTS")
    if limit:
        monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", limit)
    site = on_archived()
    text, _ = site.call("list_budgets", tag="Sample")
    assert "probably archived (ID 77)" in text and "not read" not in text, text
    assert site.alter(amount=45)[0].startswith("✅") and site.posts[-1][1]["accountId"] == "77"
    assert site.remove()[0].startswith("🗑️")
    if limit != "77":
        assert on_archived().alter(account_id="11")[0].startswith("✅")
        assert "No account with id" in Site().save(account_id="77")[0]


@pytest.mark.parametrize("act", [lambda s: s.alter(amount=45), lambda s: s.alter(account_id="11"), lambda s: s.remove(),
                                 lambda s: s.call("delete_tags", tags=["1"])])
def test_the_account_limit_covers_an_archived_account(monkeypatch, act):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
    site = on_archived()
    text, is_error = act(site)
    assert is_error and "BUXFER_WRITE_ACCOUNTS" in text and "77" in text and not site.posts, text


@pytest.mark.parametrize("account, old, new", [
    ("77", 'value="0"', 'value="5"'), ("77", 'realOption" value="11"', 'selected realOption" value="11"'),  # not the known form
    ("11", "selected ", ""),  # an account that is listed but not selected
    ("0", "realOption", "")])  # a blank without any choices
def test_a_budget_whose_account_cannot_be_told_is_not_deleted(account, old, new):
    site = Site(entry(month(0), account=account))
    site.change_page = lambda path, body: {**body, "html": body["html"].replace(old, new)} if (
        path == "/budget/edit" and "tagId" in body["html"]) else body
    text, is_error = site.remove()
    assert is_error and "can't be told" in text and not site.posts, text


def test_deleting_a_tag_does_not_get_around_the_account_limit(monkeypatch):
    """A tag's budget goes with it, so the same accounts must be allowed."""
    def answer(site, tags=("1",)):
        text, is_error = site.call("delete_tags", tags=list(tags))
        assert is_error and "Deleting a tag deletes its budget too" in text and not site.posts, text
        return text
    for limit in ("Sample Account", "11"):
        monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", limit)
        for bad in ({"account": "12"}, {"account": "0"}):  # past and future entries count too
            assert "BUXFER_WRITE_ACCOUNTS" in answer(Site(entry(month(-3), month(-2)), entry(month(3), **bad)))
        assert "BUXFER_WRITE_ACCOUNTS" in answer(Site(entry(month(0), account="12")), ("2", "1"))
        broken_wizard, listed = Site(), Site(others=[(1, 5)])
        broken_wizard.change_page = lambda path, body: Site.ERROR if path == "/budget/add" else body
        assert "don't agree" in answer(broken_wizard) and "don't agree" in answer(listed)
        for page in ("/budget/edit", "/apix/budgets"):
            site = Site(entry(month(0)))
            site.fail = broken(page, 0)
            assert site.call("delete_tags", tags=["1"])[1] and not site.posts
        for site in (Site(entry(month(0))), Site()):
            assert site.call("delete_tags", tags=["1"])[0].startswith("🗑️") and site.posts[0][0] == "/w/tag/delete"
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "all")
    site = Site(entry(month(0), account="12"))
    assert site.call("delete_tags", tags=["1"])[0].startswith("🗑️") and "/budget/edit" not in site.requests


def tagged_site(*tagged, repeats=()):
    """The tag Sample (1) is on a transaction in each of these lists of accounts, and on these repeats."""
    s = Site()
    s.tagged = {"1": tagged}
    s.repeats = [{"id": 5, "tags": [{"id": 1}], **r} for r in repeats]
    return s


@pytest.fixture(params=["Sample Account", "11"])
def only_11(request, monkeypatch):
    """Writes to account 11 only, set by its name or its id."""
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", request.param)


@pytest.mark.parametrize("tags", [["1"], ["2", "1"]])
@pytest.mark.parametrize("tagged, repeats", [
    ((["11"], ["12"]), ()), ((["11", "12"],), ()),  # the second is a transfer to the other account
    ((["99"],), ()),  # an account that Buxfer doesn't list
    ((), [{"accountId": 12}]), ((), [{"fromAccount": {"id": 11}, "toAccount": {"id": 12}}]),
    ((), [{}])])  # no account to be read
def test_deleting_a_tag_used_in_other_accounts_is_refused(only_11, tagged, repeats, tags):
    s = tagged_site(*tagged, repeats=repeats)
    text, is_error = s.call("delete_tags", tags=tags)
    assert is_error and "changes everything that has it" in text and not s.posts, text


def test_deleting_a_tag_looks_at_every_page_of_its_transactions(only_11):
    s = tagged_site(*[["11"]] * 14, ["11", "99"])  # the last one is on the second page
    assert "a transaction outside" in s.call("delete_tags", tags=["1"])[0] and not s.posts
    for n in (9, 10, 11, 39, 60, 61, 150):  # pages of 10, then of 50
        assert tagged_site(*[["11"]] * n).call("delete_tags", tags=["1"])[0].startswith("🗑️"), n


@pytest.mark.parametrize("used", ["12", "11"])
@pytest.mark.parametrize("path, answer", [
    ("/a/transactions", Site.ok('<tr class="transactionRow odd">1 to 1 of 1</tr>')), ("/apix/transactions", {}), ("/apix/reminders", {}),
    *(("/apix/reminders", {"items": [{"accountId": 12, "tags": t}]}) for t in (["Sample"], [1], {"id": 1}, [{"name": "Sample"}], None))])
def test_a_tag_whose_use_cannot_be_read_is_not_deleted(only_11, path, answer, used):
    s = tagged_site([used])
    s.change_page = lambda p, body: answer if p == path else body
    text, is_error = s.call("delete_tags", tags=["1"])
    assert is_error and "Nothing was deleted" in text and not s.posts


def test_a_tag_is_not_deleted_when_its_count_and_its_pages_differ(only_11):
    for wrong in (-1, 1):
        s = tagged_site(["11"], ["11"])
        s.miscounted = wrong
        assert "don't agree on how many" in s.call("delete_tags", tags=["1"])[0] and not s.posts
    s = tagged_site(*[["11"]] * 20)  # Buxfer gives the first page again
    first = [{"id": n, "account": {"id": 11}} for n in range(10)]
    pages = iter([first, first, []])
    s.change_page = lambda p, body: {"items": next(pages)} if p == "/apix/transactions" else body
    assert "don't agree on how many" in s.call("delete_tags", tags=["1"])[0] and not s.posts


@pytest.mark.parametrize("n, deleted", [(10, True), (11, False), (20, False)])
def test_a_tag_with_too_many_transactions_to_check_is_not_deleted(only_11, monkeypatch, n, deleted):
    monkeypatch.setattr(tools.tags, "USES_MAX", 10)
    s = tagged_site(*[["11"]] * n)
    text = s.call("delete_tags", tags=["1"])[0]
    assert ("🗑️" in text) if deleted else ("too many to check" in text and not s.posts), text


def test_a_tag_is_not_deleted_when_counting_its_transactions_fails(only_11):
    s = tagged_site(["11"])
    s.fail = broken("/a/transactions", 0)
    assert s.call("delete_tags", tags=["1"])[1] and not s.posts


def test_a_tag_used_only_in_an_allowed_account_is_deleted(only_11):
    s = tagged_site(["11"], ["11"], repeats=[{"accountId": 11}, {"accountId": 12, "tags": [{"id": 2}]}, {"tags": []}])
    text = s.call("delete_tags", tags=["1"])[0]
    assert text.startswith("🗑️") and "Not checked against BUXFER_WRITE_ACCOUNTS" in text


def test_a_limit_that_names_no_account_deletes_no_tag(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Nothing here")  # must not mean all of them
    for account in ("11", "99"):
        s = tagged_site([account])
        assert s.call("delete_tags", tags=["1"])[1] and not s.posts


def test_without_an_account_limit_a_tags_transactions_are_not_read():
    s = tagged_site(["12"], repeats=[{"accountId": 12}])
    text = s.call("delete_tags", tags=["1"])[0]
    assert text.startswith("🗑️") and "Not checked" not in text and "/a/transactions" not in s.requests


def test_a_rename_needs_every_account_that_has_the_tag(monkeypatch):
    """The same limit as for a delete, for the tag and the tags under it."""
    tags = [{"id": 1, "name": "Sample", "parentId": -1}, {"id": 2, "name": "Sample / Sub", "parentId": 1},
            {"id": 3, "name": "Other", "parentId": -1}]

    def rename(s, name="New"):
        return s.call("save_tag", tag_id="1", new_name=name)

    def site(*entries, tagged=None, repeats=()):
        s = Site(*entries, tags=tags)
        s.tagged, s.repeats = tagged or {}, list(repeats)
        return s
    for limit in ("Sample Account", "11"):
        monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", limit)
        for s in (site(tagged={"1": [["11"], ["12"]]}), site(tagged={"2": [["12"]]}), site(tagged={"2": [["11", "12"]]}),
                  site(repeats=[{"accountId": 12, "tags": [{"id": 2}]}]),
                  site(entry(month(0), account="12")), site(entry(month(0), account="0"))):
            text, is_error = rename(s)
            assert is_error and "BUXFER_WRITE_ACCOUNTS" in text and "Nothing was changed" in text.replace("nothing", "Nothing"), text
            assert "enaming a tag" in text and not s.posts, text
        s = site(entry(month(0)))  # only the tag under it has a budget in another account
        s.budgets["2"] = [{**entry(month(0), account="12"), "id": "850"}]
        text, is_error = rename(s)
        assert is_error and "BUXFER_WRITE_ACCOUNTS" in text and "Sample / Sub" in text and not s.posts, text
        for tool, args in (("save_tag", {"tag_id": "3", "new_name": "New"}), ("delete_tags", {"tags": ["3"]})):
            s = site(tagged={"3": [["11"]]})
            s.extra = {"toAccount": {"name": "Left out"}}  # one side can be read, the other can't
            text, is_error = s.call(tool, **args)
            assert is_error and "a transaction outside" in text and not s.posts, text
        s = site(tagged={"1": [["11"]]})
        s.miscounted = 1
        text, is_error = rename(s)
        assert is_error and "Nothing was changed: the check of where the tag is used failed" in text and not s.posts, text
        s = site(entry(month(0)), tagged={"1": [["11"]], "2": [["11"]], "3": [["12"]]}, repeats=[{"accountId": 12, "tags": [{"id": 3}]}])
        text, _ = rename(s)
        assert text.startswith("✅ Renamed") and "Not checked against BUXFER_WRITE_ACCOUNTS" in text, text
        assert [t["name"] for t in s.tags] == ["New", "New / Sub", "Other"]
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "all")
    s = site(tagged={"1": [["12"]]})
    text, _ = rename(s)
    assert text.startswith("✅") and "Not checked" not in text and "/a/transactions" not in s.requests


def test_deletes_off_and_budgets_off(monkeypatch):
    """Check 5."""
    monkeypatch.setenv("BUXFER_ALLOW_DELETE", "no")
    site = Site(entry(month(0)))
    for apply_to, date in (("whole_budget", ""), ("one_period", month(0)), ("this_and_future", month(0))):
        text, is_error = site.remove(apply_to, date)
        assert is_error and "BUXFER_ALLOW_DELETE" in text
    assert not site.requests and Site().save()[0].startswith("✅")
    monkeypatch.delenv("BUXFER_ALLOW_DELETE")
    monkeypatch.setenv("BUXFER_WRITES", "transactions, tags")
    for text, is_error in (site.save(), site.remove()):
        assert is_error and "BUXFER_WRITES" in text and not site.requests


def test_the_log_holds_no_values(log):
    """Check 10."""
    Site().save(amount=4321)
    line, = log()
    text = json.dumps(line)
    assert line["ids"] == ["1"] and line["action"] == "create" and "amount" in line["fields"]
    assert "4321" not in text and "Sample" not in text
