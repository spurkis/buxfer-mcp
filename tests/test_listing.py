"""Long lists, counts, refused arguments and the note about future transactions (docs/ADR/0002, checks 10 to 18).

Buxfer is faked at the HTTP level, so these also see which requests are made."""
import asyncio
import datetime
import json
import re
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from buxfer_mcp import app, apix, credentials, formatting, listing, server, writes

from test_hardening import ahead, call, create, far_site

MEMO = "Long memo, with a \"quote\" and a line\nbreak. " * 20


def row(i, **extra):
    return {"id": i, "description": f"Txn {i}", "date": "2026-12-01", "transactionType": "expense", "tagNames": [],
            "status": "cleared", "totalAmount": 4, "account": {"id": 11, "name": "Sample"}, "memo": "",
            "isForecastTransaction": False, **extra}


class Site:
    """Buxfer with the given rows, on the website (10 a page) and the public API (100 a page)."""

    def __init__(self, rows=(), others=(), session="s=1", token="", total=3):
        self.rows, self.others, self.session, self.token, self.total = list(rows), list(others), session, token, total
        self.asked = []   # where each page of transactions started
        self.requests = []
        self.counted = True  # whether the public API gives its total

    async def handle(self, request):
        path, query = request.url.path, request.url.params
        self.requests.append((path, dict(query)))
        if not path.startswith("/api/") and self.session == "expired":
            return httpx.Response(302, request=request)
        # Without keywords, Buxfer leaves future rows out, whatever the dates
        rows = [r for r in self.rows if "keywords" in query or r.get("date", "") <= datetime.date.today().isoformat()]
        if path == "/apix/transactions":
            at = int(query["navStart"])
            assert at % 10 == 1
            self.asked.append(at)
            body = {"items": rows[at - 1:at + 9]}
        elif path == "/api/transactions":
            page = int(query.get("page", 1))
            self.asked.append(page)
            found = [{**r, "type": r["transactionType"], "amount": 4, "accountName": "Sample", "tags": ""}
                     for r in self.rows[(page - 1) * 100:page * 100]]
            body = {"response": {"status": "OK", **({"numTransactions": len(self.rows)} if self.counted else {}), "transactions": found}}
        elif path == "/a/transactions":
            body = {"status": "OK", "html": f"1 - 1 of {self.total or len(rows)}"}
        elif path == "/api/tags":
            body = {"response": {"status": "OK", "tags": self.others}}
        else:
            body = {"items": self.others, "numTotalItems": len(self.others)}
        return httpx.Response(200, json=body, request=request)

    def call(self, tool, **args):
        return call(tool, args, [patch.object(httpx.AsyncHTTPTransport, "handle_async_request", self.handle),
                                 patch.object(credentials, "get_session", return_value=self.session),
                                 patch.object(credentials, "get_token", return_value=self.token)])

    def follow(self, tool, **args):
        """Every answer, following start to the end."""
        start = 1
        while start:
            text, is_error = self.call(tool, start=start, **args)
            assert not is_error and len(text) <= listing.MAX_ANSWER
            yield text
            m = re.search(r'ask again with start=(\d+)|"next_start": (\d+)', text)
            assert not m or int(m[1] or m[2]) > start
            start = int(m[1] or m[2]) if m else 0


# --- checks 10 to 12: size and start ---

@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("session, token, page", [("s=1", "", 10), ("", "t", 100), ("expired", "t", 100)])
def test_a_long_list_is_cut_and_start_reaches_every_row_once(session, token, page, raw):
    """Checks 10 and 11."""
    site = Site([row(i, memo=MEMO, extraInfo=MEMO) for i in range(1, 501)], session=session, token=token)
    asked, ids = [], []
    for text in site.follow("list_transactions", limit="500", raw=raw):
        if raw:
            got = json.loads(text)  # one JSON object, also with the note about an expired session
            assert list(got)[0] == "notice" and ("has expired" in str(got["notes"])) is (session == "expired")
            shown = [t["id"] for t in got["transactions"]]
            assert got["returned"] == len(shown) and got["more"] is bool(got["next_start"])
        else:
            shown = [int(i) for i in re.findall(r"^(\d+) \| 2026", text, re.M)]
        # It stopped at the page that filled the answer: the one with the first row that didn't fit
        pages, asked = site.asked[len(asked):], list(site.asked)
        after = shown[-1]  # 0-based, the next one
        assert pages[-1] == (after // 10 * 10 + 1 if page == 10 else min(after // 100 + 1, 5))
        ids += shown
    assert ids == list(range(1, 501)) and len(set(asked)) > 1


@pytest.mark.parametrize("tool, item, token", [
    ("list_tags", lambda i: {"id": i, "name": f"Parent / {i} " + "x" * 90, "parentId": 1}, ""),
    ("list_tags", lambda i: {"id": i, "name": f"Parent / {i} " + "x" * 90, "parentId": 1}, "t"),
    ("list_rules", lambda i: {"id": i, "data": {"filters": [{"filter": "description", "matchType": "phrase", "value": "x" * 90}]}}, ""),
    ("list_repeats", lambda i: {"id": i, "description": "x" * 90, "amount": 1, "periodUnit": "month", "tags": []}, "")])
@pytest.mark.parametrize("search", ["", "XX"])
def test_the_other_lists_are_cut_too(tool, item, token, search):
    """Check 10."""
    site = Site(others=[item(i) for i in range(1, 1001)], session="" if token else "s=1", token=token)
    answers = list(site.follow(tool, search=search))
    ids = [int(i) for text in answers for i in re.findall(r"(?:ID: |Rule )(\d+)", text)]
    ids = [i for i in ids if i != 1] if tool == "list_tags" else ids[1:]  # 1 is also every tag's parent
    assert ids == list(range(2, 1001)) and len(answers) > 1


def test_start_counts_what_a_search_leaves_out():
    tags = [{"id": i, "name": f"{'Odd' if i % 2 else 'Even'} {i}"} for i in range(1, 11)]
    text, _ = Site(others=tags).call("list_tags", search="odd", start=6)
    assert re.findall(r"ID: (\d+)", text) == ["7", "9"] and '(5 of 10 matching "odd"), 2 shown' in text
    text, _ = Site(others=tags).call("list_tags", search="none")
    assert text.startswith('ℹ️ No tags found matching "none" (10 in total)')
    text, _ = Site(others=tags).call("list_tags", start=11)
    assert "No tags found from start=11 on (10 in total)" in text


def test_a_record_too_big_for_an_answer_is_still_shown():
    site = Site([row(1, memo="x" * 50_000), row(2)])
    text, _ = site.call("list_transactions", raw=True)
    got = json.loads(text)
    assert got["returned"] == 1 and len(got["transactions"][0]["memo"]) == 50_000 and got["next_start"] == 2


def test_start_within_a_website_page():
    """Check 12."""
    site = Site([row(i) for i in range(1, 101)])
    text, _ = site.call("list_transactions", start=36, limit="10")
    assert site.asked == [31, 41]
    assert re.findall(r"^(\d+) \| 2026", text, re.M) == [str(i) for i in range(36, 46)]
    assert "36 to 45; there may be more: ask again with start=46" in text


@pytest.mark.parametrize("session, token", [("s=1", ""), ("", "t")])
def test_the_end_of_the_list(session, token):
    site = Site([row(i) for i in range(1, 16)], session=session, token=token)
    text, _ = site.call("list_transactions")
    assert "1 to 15\n" in text and "ask again" not in text
    text, _ = site.call("list_transactions", start=16)
    assert text.startswith("ℹ️ No more transactions match from start=16 on")
    text, _ = site.call("list_transactions", limit="15")
    assert "ask again" not in text


def test_bad_start_and_limit_are_refused_and_a_large_limit_is_capped():
    site = Site([row(i) for i in range(1, 701)])
    for tool in ("list_transactions", "list_tags", "list_rules", "list_repeats"):
        text, is_error = site.call(tool, start=0)
        assert is_error and "start must be 1 or more" in text
    text, is_error = site.call("list_transactions", limit="many")
    assert is_error and "`limit`: Input should be a valid integer" in text and site.requests == []
    site.call("list_transactions", limit="100000")
    assert len(site.asked) <= 50


def test_a_start_from_the_website_may_not_fit_the_public_api():
    """The website's list has forecast rows, which the public API's (we assume) doesn't."""
    real = [row(i) for i in range(1, 141)]
    site = Site([row(1000 + i, isForecastTransaction=True) for i in range(20)] + real, token="t")
    text, _ = site.call("list_transactions")
    assert "1 to 50 (30 shown; 20 left out" in text and "start=51" in text
    site.rows, site.session = real, "expired"
    text, _ = site.call("list_transactions", start=51)  # 31 to 50 would be skipped
    assert "has expired" in text and "begin again at start=1" in text
    notes = json.loads(site.call("list_transactions", start=51, raw=True)[0])["notes"]
    assert "begin again at start=1" in str(notes)
    assert "begin again" not in site.call("list_transactions")[0]
    site.others = [{"id": i, "name": f"Tag {i}"} for i in range(1, 9)]
    assert "begin again at start=1" in site.call("list_tags", start=5)[0]


def test_a_public_page_without_a_total_does_not_end_the_list():
    site = Site([row(i) for i in range(1, 251)], session="", token="t")
    site.counted = False
    ids = [i for text in site.follow("list_transactions", limit="100") for i in re.findall(r"^(\d+) \| 2026", text, re.M)]
    assert ids == [str(i) for i in range(1, 251)]


@pytest.mark.parametrize("raw", [False, True])
def test_our_own_words_fit_in_the_limit_too(raw):
    """Small rows fill the room closely; every note is there."""
    rows = [{"id": i, "transactionType": "expense"} for i in range(1, 2001)]
    site = Site(rows, session="expired", token="t")
    text, _ = site.call("list_transactions", raw=raw, start=2, limit="500", start_date="2026-01-01", untagged=True)
    assert "begin again" in text and "dated after today" in text
    assert len(text) <= listing.MAX_ANSWER and (not raw or len(text) > listing.MAX_ANSWER - listing.RESERVED)


# --- a list cut for size says so ---

SIZE = "size limit"


@pytest.mark.parametrize("session, token", [("s=1", ""), ("", "t")])
def test_a_list_cut_for_size_says_why(session, token):
    site = Site([row(i, memo=MEMO) for i in range(1, 501)], session=session, token=token)
    answers = list(site.follow("list_transactions", limit="500"))
    assert all(SIZE in text for text in answers[:-1]) and SIZE not in answers[-1]
    got = [json.loads(text) for text in site.follow("list_transactions", limit="500", raw=True)]
    assert [g["cut_for_size"] for g in got] == [True] * (len(got) - 1) + [False]


def test_a_list_that_stopped_at_limit_does_not_blame_the_size():
    site = Site([row(i) for i in range(1, 101)])
    text, _ = site.call("list_transactions", limit="10")
    assert "there may be more: ask again with start=11" in text and SIZE not in text
    assert json.loads(site.call("list_transactions", limit="10", raw=True)[0])["cut_for_size"] is False


def test_a_cut_list_with_every_row_left_out_of_it_so_far_says_why():
    """Rows left out by the filter and a size cut in one answer."""
    rows = [row(i, memo=MEMO, transactionType="loan" if i % 2 else "expense") for i in range(1, 501)]
    text, _ = Site(rows).call("list_transactions", transaction_type="loan", limit="500")
    assert "left out" in text and SIZE in text


@pytest.mark.parametrize("search", ["", "XX"])
def test_the_other_lists_say_why_they_were_cut(search):
    site = Site(others=[{"id": i, "name": f"{i} " + "x" * 90} for i in range(1, 1001)])
    answers = list(site.follow("list_tags", search=search))
    assert all(SIZE in text for text in answers[:-1]) and SIZE not in answers[-1]


# --- check 13: rows left out ---

@pytest.mark.parametrize("session, token", [("s=1", ""), ("", "t")])
def test_none_found_yet_is_not_none_found(session, token):
    site = Site([row(i, transactionType="loan" if i == 60 else "expense") for i in range(1, 121)], session=session, token=token)
    text, _ = site.call("list_transactions", transaction_type="loan")
    assert "None of the 50 transactions checked (1 to 50) fit" in text and "up to 500" in text and "start=51" in text and "No transactions" not in text
    text, _ = site.call("list_transactions", transaction_type="loan", start=51)
    assert "51 to 100 (1 shown; 49 left out" in text and "there may be more: ask again with start=101" in text
    text, _ = site.call("list_transactions", transaction_type="loan", start=101)
    assert "No more transactions match" in text
    got = json.loads(site.call("list_transactions", transaction_type="loan", raw=True)[0])
    assert (got["transactions"], got["checked"], got["next_start"]) == ([], 50, 51)


# --- check 14: accounts on a line ---

A, B = {"id": 1, "name": "From here"}, {"id": 2, "name": "To there"}


@pytest.mark.parametrize("fields, shown", [
    ({"fromAccount": A}, '"Sample"'),
    ({"fromAccount": A, "account": None}, '"From here"'),
    ({"transactionType": "income", "toAccount": B, "account": None}, '"To there"'),
    ({"transactionType": "transfer", "fromAccount": A, "toAccount": B}, '"From here" --> "To there"'),
    ({"transactionType": "transfer", "fromAccount": A}, '"From here" --> Unknown'),
    ({"transactionType": "transfer", "toAccount": B}, 'Unknown --> "To there"'),
    ({"transactionType": "transfer", "fromAccount": {"id": 0, "name": ""}, "toAccount": B}, 'Unknown --> "To there"')])
def test_the_arrow_is_only_for_transfers(fields, shown):
    text, _ = Site([row(1, **fields)]).call("list_transactions")
    assert f"4.00 | {shown} | cleared | - |" in text


def test_a_whole_line():
    site = Site([row(1, currency="USD", tagNames=["Home / Repairs", "Sample"], memo="one\ntwo", isSplit=True, hasAttachment=True), row(2)])
    lines = site.call("list_transactions")[0].splitlines()
    assert lines[2] == formatting.ROW_FIELDS
    assert lines[3] == ('1 | 2026-12-01 | expense | -4.00 USD | "Sample" | cleared | "Home / Repairs, Sample" | "Txn 1" | '
                        'memo "one two" (line breaks shown as spaces), split, attachment')
    assert lines[4] == '2 | 2026-12-01 | expense | -4.00 | "Sample" | cleared | - | "Txn 2"'


# --- check 15: counting (the numbers themselves are in test_website_reads.py) ---

@pytest.mark.parametrize("session", ["", "expired"])
def test_counting_needs_the_website_and_never_uses_the_public_api(session):
    site = Site(session=session, token="t")
    text, is_error = site.call("count_transactions")
    assert is_error and text.startswith("🔒") and "sign_in" in text
    assert not [path for path, _ in site.requests if path.startswith("/api/")]


def test_counting_takes_the_same_filters_as_listing():
    listed = app.ARGUMENTS["list_transactions"][0]
    counted = app.ARGUMENTS["count_transactions"][0]
    assert set(counted) - set(listed) == {"by_account"}
    assert set(listed) - set(counted) == {"include_forecast", "limit", "start", "raw"}
    filters = dict(account_id="11", start_date="2026-01-01", end_date="2026-02-01", status="Cleared", transaction_type="income",
                   untagged=True, keywords="power bill", match_type="phrase", amount="5", amount_match=">")
    site = Site()
    site.call("list_transactions", **filters)
    site.call("count_transactions", **filters)
    (_, listing_query), (_, counting_query) = site.requests
    del listing_query["navStart"], counting_query["__mode"], counting_query["enableForecast"]
    assert listing_query == counting_query and len(counting_query) == 10
    text, is_error = site.call("list_transactions", account_id="11,12")
    assert is_error and "count_transactions" in text
    assert "| **All** | 3 | 3 | 3 | 9 |" in site.call("count_transactions", account_id="11,12")[0]


# --- check 16: arguments a tool doesn't take ---

@pytest.mark.parametrize("name, value, instead", [
    ("summary", True, "count_transactions"), ("by_account", True, "count_transactions"), ("details", True, "always have the memo"),
    ("page", "2", "`start`")])
def test_a_removed_argument_says_what_to_use(name, value, instead):
    site = Site([row(1)])
    text, is_error = site.call("list_transactions", **{name: value})
    assert is_error and text.startswith("❌") and f"`{name}`" in text and instead in text and site.requests == []


@pytest.mark.usefixtures("allow_writes")
@pytest.mark.parametrize("tool", sorted(app.ARGUMENTS))
def test_every_tool_refuses_a_made_up_argument(tool):
    site = Site(token="t")
    text, is_error = site.call(tool, made_up=1, **{"bad\nname": "secret"})
    assert is_error and text.startswith("❌") and 'made_up, "bad name"' in text and "nothing was done" in text
    assert "secret" not in text and site.requests == []


def test_the_arguments_we_accept_are_the_published_ones():
    tools = asyncio.run(server.mcp.list_tools())
    assert {t.name: list(t.input_schema.get("properties", {})) for t in tools} == {n: a for n, (a, _) in app.ARGUMENTS.items()}


# --- check 17: future transactions ---

class MidMonth(datetime.date):
    @classmethod
    def today(cls):
        return cls(2026, 12, 15)


@pytest.mark.parametrize("args, noted", [
    ({"start_date": "2026-12-01", "end_date": "2026-12-16"}, True), ({"start_date": "2026-12-01"}, True),
    ({"end_date": "2026-12-16"}, True), ({"month": "dec 2026"}, True), ({"month": "dec"}, True),
    ({"start_date": "2026-12-01", "end_date": "2026-12-15"}, False), ({"end_date": "2026-12-15"}, False),
    ({"month": "nov 2026"}, False), ({}, True), ({"status": "cleared"}, True), ({"keywords": "x"}, False), ({"start_date": "2026-12-01", "keywords": "x"}, False)])
def test_the_note_about_future_transactions(args, noted):
    with patch.object(datetime, "date", MidMonth):
        for rows in ([row(1)], []):
            site = Site(rows, total=len(rows))
            for text, _ in (site.call("list_transactions", **args), site.call("count_transactions", **args)):
                assert ("dated after today" in text) is noted
            got = json.loads(site.call("list_transactions", raw=True, **args)[0])
            assert ("dated after today" in str(got["notes"])) is noted
        if "keywords" not in args:
            text, _ = Site([row(1)], session="", token="t").call("list_transactions", **args)
            assert ("dated after today" in text) is noted


@pytest.mark.parametrize("dates", [{}, {"start_date": ahead(0), "end_date": ahead(7)}])
def test_a_future_transaction_is_missing_with_a_note_or_found_by_keyword(dates):
    site = Site([row(1, date=ahead(0)), row(2, date=ahead(1))], total=0)
    text, _ = site.call("list_transactions", **dates)
    assert '"Txn 1"' in text and '"Txn 2"' not in text and "dated after today" in text
    text, _ = site.call("count_transactions", **dates)
    assert "| **All** | 1 | 1 | 1 | 3 |" in text and "dated after today" in text
    text, _ = site.call("list_transactions", keywords="Txn", **dates)
    assert '"Txn 2"' in text and "dated after today" not in text


@pytest.mark.parametrize("tool", ["list_transactions", "count_transactions"])
def test_a_lone_star_is_refused_as_it_would_look_like_none_found(tool):
    site = Site([row(1)])
    for args in ({"keywords": "*", "match_type": "wildcard"}, {"keywords": " * * "}, {"keywords": " "}, {"keywords": " ", "match_type": "exact"}):
        text, is_error = site.call(tool, account_name="Sample", **args)
        assert is_error and "give a word from the description or memo" in text and site.requests == []
    for args in ({"keywords": "Txn*", "match_type": "wildcard"}, {"keywords": "***", "match_type": "exact"}):
        assert not site.call(tool, **args)[1]


# --- check 18: advice when a new transaction can't be found ---

@pytest.mark.usefixtures("allow_writes")
@pytest.mark.parametrize("how", ["not found", "no clear answer"])
@pytest.mark.parametrize("days, searchable, by_keyword", [(0, False, False), (-3, False, False), (0, True, True), (5, True, True)])
def test_advice_when_a_new_transaction_is_not_found(days, searchable, by_keyword, how):
    posts, patches = far_site([], saved_ids=())
    fetch = patches[1].new

    async def fetch_transactions(params, limit, start=1):
        if "keywords" in params and not searchable:
            raise ValueError("Buxfer /apix/transactions returned an error (HTTP 400)")
        return await fetch(params, limit, start)
    patches[1] = patch.object(apix, "fetch_transactions", fetch_transactions)
    if how == "no clear answer":
        patches[4] = patch.object(apix, "post_form", AsyncMock(side_effect=apix.UnsureError("no reply.")))
    text, _ = create(patches, days)
    assert ("Don't save it again" in text) if how == "not found" else ("may or may not have gone through" in text)
    assert ("keywords" in text) is by_keyword and f"end_date {ahead(days)}" in text


# --- a memo's line breaks ---

@pytest.mark.parametrize("memo, noted", [("one\ntwo", True), ("one\r\ntwo", True), ("one two", False), ("one\ttwo", False)])
def test_a_memo_says_when_its_line_breaks_are_shown_as_spaces(memo, noted):
    want = '"one two"' + (" (line breaks shown as spaces)" if noted else "")
    assert formatting.quote_memo(memo) == want
    assert formatting.format_detail({"memo": memo}) == f"\n  Memo: {want}"


def test_a_memo_that_reads_back_differently_shows_its_line_breaks():
    line = writes.compare({"memo": "one\ntwo"}, {"memo": "three\nfour"})["memo"]
    assert line == 'memo: asked for "one two" (line breaks shown as spaces), Buxfer has "three four" (line breaks shown as spaces)'
