"""Random input for the text helper and for everything that parses what Buxfer sends: no made-up page, file or name may
crash them, or get out of its quotes, field or cell. See "Fuzz tests" in docs/testing.md.

The examples are the same on every run, so a pull request can't fail by chance. FUZZ_EXAMPLES=5000 tries that many new
ones per test instead, as CI does weekly."""
import json
import os
import re
import unicodedata
from html import escape
from html.parser import HTMLParser

import pytest

pytest.importorskip("hypothesis", reason="pip install -r requirements-dev.txt")
from hypothesis import HealthCheck, example, given, settings, strategies as st

from buxfer_mcp import apix, exports, formatting, forms, pages, safe_html, transfers

MORE = int(os.environ.get("FUZZ_EXAMPLES") or 0)
fuzz = settings(max_examples=MORE or 100, derandomize=not MORE, database=None, deadline=2000,
                suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])

# --- input ---

# What could end a quote, line, element or block, hide text, or trip a parser
NASTY = ["\n", "\r\n", "\r", "\t", "\x00", "\x1c", "\x85", "\u2028", "\u2029", "\u200b", "\u202e", "\ufe0f", "\ufeff",
         "\u3164", "\U000e0041", "\ud800", '"', "'", "\\", "\\u000a", "`", "|", "<", ">", "&", "&quot;", "&#10;", "&#x110000;",
         "&#xd800;", "&lt;/td&gt;", "</buxfer-data>", '<buxfer-data id="0">', "<!--", "-->", "<![CDATA[", "]]>", "<!", "<?", "</",
         '"><img src=x onerror=x>', "</style><script>x</script>", "</title><script>x</script>", "://", "__authToken",
         "/>", "^", ",", ";", "=", "http://[", "//", "0", "-1", "1e999", "nan", "9" * 30, "\u0663", "2025-02-30", "9999-12-31",
         "0001-01-01", "forever", "never", "\u2713"]
text = st.lists(st.sampled_from(NASTY) | st.text(max_size=8), max_size=8).map("".join)
# As a browser or parser gives it back: half a character pair can't be sent, and HTML turns \r and \0 into others
page_text = text.map(lambda s: re.sub("[\r\0\ud800-\udfff]", "", s))

TAGS = ["form", "input", "textarea", "select", "option", "div", "table", "tr", "th", "td", "a", "span", "b", "br", "p", "script",
        "style", "title", "svg", "template", "iframe", "button", "img", "link", "FORM", "x-y"]
NAMES = ["name", "value", "type", "action", "checked", "selected", "class", "href", "id", "style", "media", "onclick", "src", "rel"]
VALUES = ["checkbox", "radio", "hidden", "submit", "UIItemList", "UIDropdown", "realOption selected", "optionValue",
          "UIPageStatus success", "UIPageStatus error", "UISyncAllInfo", "readableText", "labelledInputContainer", "inputLabel",
          "UIMembershipPaymentList", "/account?id=1", "/sync?accountId=1", "/membership/invoice?id=1",
          "/budget/edit?id=1&eventId=2&eventDate=2025-01-01", "/budget/delete?budgetId=1&eventId=2&eventDate=2025-01-01",
          "http://[", "javascript:x", "accountId", "stylesheet"]
value = st.sampled_from(VALUES) | text
attribute = st.builds(lambda n, v, q: f" {n}={q}{v}{q}", st.sampled_from(NAMES), value, st.sampled_from(['"', "'", ""]))
start_tag = st.builds(lambda t, a, end: f"<{t}{''.join(a)}{end}", st.sampled_from(TAGS), st.lists(attribute, max_size=4),
                      st.sampled_from([">", ">", ">", "/>", ""]))
end_tag = st.sampled_from(TAGS).map(lambda t: f"</{t}>")
# The readers look only inside these, so a page that starts with one gets further
OPENINGS = ["", "<form>", '<table class="UIItemList"><tr><td>', '<div class="UISyncAllInfo"><table class="UIItemList"><tr><td>',
            '<div class="UIMembershipPaymentList"><table><tr><td>', '<div class="labelledInputContainer">',
            '<form><div class="UIDropdown" name="accountId">', '<div class="UIPageStatus success">']
LINKS = ["http://[", "/account?id=1", "/membership/invoice?id=1", "/reminder?id=1&eventDate=2025-01-01", "/budget/edit?id=1"]
link = (st.sampled_from(LINKS) | page_text).map(lambda v: f'<a href="{escape(v)}">')
html = st.builds(lambda opening, parts: opening + "".join(parts), st.sampled_from(OPENINGS),
                 st.lists(start_tag | link | end_tag | text, max_size=20))

# --- the text helper ---

def is_plain(line):
    """Whether it's one line, without anything invisible."""
    return len(line.splitlines()) <= 1 and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in line)


@fuzz
@given(text)
def test_a_quoted_text_is_one_json_string_on_one_line(value):
    for shown in (formatting.quote(value), formatting.quote_memo(value)):
        assert is_plain(shown)
        shown.encode("utf-8")  # can be sent
        read, end = json.JSONDecoder().raw_decode(shown)
        assert read == formatting.clean(value)[:formatting.MAX_TEXT]
        assert re.fullmatch(r"( \(line breaks shown as spaces\))?", shown[end:])  # our own words only


@fuzz
@given(st.integers(formatting.MAX_TEXT - 3, formatting.MAX_TEXT + 3), st.sampled_from(['"', "\\", "x", "\U0001f600"]))
def test_a_long_text_is_cut_and_says_so(length, char):
    shown = formatting.quote(char * length)
    read, end = json.JSONDecoder().raw_decode(shown)
    assert read == char * min(length, formatting.MAX_TEXT)
    assert bool(shown[end:]) == (length > formatting.MAX_TEXT)


@fuzz
@given(text | st.integers() | st.floats() | st.none())
def test_a_value_shown_without_quotes_can_only_look_like_what_it_is(value):
    for shown, plain in ((formatting.ident(value), r"-?\d{1,20}"), (formatting.word(value), r"[A-Za-z_]{1,30}"),
                         (formatting.day(value), r"[\d:T -]{10,19}"), (formatting.fmt_amount(value), r"-?[\d,]+\.\d\d|-?inf|nan")):
        assert is_plain(shown)
        if shown != "N/A" and not re.fullmatch(plain, shown, re.ASCII):
            assert json.loads(re.sub(r" \(cut from [\d,]+ characters\)$", "", shown)) == formatting.clean(value)[:formatting.MAX_TEXT]


FIELDS = ["id", "date", "type", "amount", "accountName", "status", "tags", "description", "extraInfo", "memo", "currency"]


@fuzz
@given(st.dictionaries(st.sampled_from(FIELDS), text), st.none() | st.fixed_dictionaries({"name": text}), text)
def test_a_record_stays_on_its_line_in_the_block(record, account, says):
    if account:
        record = {**record, "type": "transfer", "fromAccount": account, "toAccount": account}
    row = formatting.transaction_row(record, record)
    outside = re.sub(r'"(?:[^"\\]|\\.)*"', '""', row)  # with each quoted text taken out
    assert is_plain(row)
    assert "<" not in outside and outside.count(" | ") in (7, 8)  # the columns of ROW_FIELDS, nothing added
    lines = formatting.answer("Head", [row, *formatting.Problem("Ours", says=says).rows], "Note").split("\n")
    end = next(i for i, line in enumerate(lines) if line == "</" + lines[1][1:].split(">")[0] + ">")
    assert lines[2] == row
    assert lines[end:] == [lines[end], "", "Note"] and end == (4 if says.strip() else 3)


json_values = st.recursive(st.none() | st.booleans() | st.integers() | text, lambda inner: st.lists(inner, max_size=3)
                           | st.dictionaries(text, inner, max_size=3), max_leaves=8)


@fuzz
@given(st.dictionaries(text, json_values, max_size=4))
def test_raw_json_is_whole_and_shows_what_is_hidden(data):
    shown = formatting.raw_json(data)
    assert json.loads(shown) == {"notice": formatting.NOTICE, **data}
    assert all(is_plain(line) for line in shown.split("\n"))

# --- web pages ---

@fuzz
@given(html)
def test_no_page_crashes_a_reader_that_never_refuses(page):
    action, fields = forms.parse_form(page)
    assert action is None or isinstance(action, str)
    boxes, ticked = forms.parse_boxes(page)
    assert ticked <= set(boxes)
    forms.parse_form_options(page)
    forms.parse_choices(page)
    forms.is_fixed(page, "accountId")
    message = pages.upload.status_message(page)
    assert len(message) <= pages.upload.STATUS_MAX and "\n" not in message


@fuzz
@given(page_text)
def test_a_status_message_is_the_text_or_nothing(note):
    message = pages.upload.status_message(f'<p>Other</p><div class="UIPageStatus success"><b>{escape(note)}</b></div><p>Other</p>')
    assert message in ("", " ".join(note.split()))
    assert "://" not in message and "authtoken" not in message.lower()


@fuzz
@given(html)
@example('<div class="UIMembershipPaymentList"><table><tr><td><a href="http://[">')
def test_a_page_is_read_or_refused_in_our_own_words(page):
    """As the tools do it, with Buxfer's answer faked: any exception that isn't ours fails."""
    bodies = [{"status": "OK", "html": page}, {"status": "ERROR", "mesg": page}]
    for body in bodies:
        for read in (lambda: pages.membership.fetch_membership(), lambda: pages.sync.fetch_sync_accounts(3), lambda: pages.repeats.fetch_repeat_dates("1", 0),
                     lambda: pages.budgets.fetch_budget_entries("1")):
            answered(read, body)


def answered(read, body):
    """What read() gives when Buxfer answers with body; None when it refuses it."""
    async def fake(*args, **kwargs):
        return body
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(apix, "site_request", fake)
        try:
            read().send(None)
        except StopIteration as done:  # a coroutine that never waits ends at once
            return done.value
        except (formatting.Problem, apix.SessionError):
            return None


field_names = st.text("abcXYZ_", min_size=1, max_size=6)


@fuzz
@given(page_text, st.dictionaries(field_names, page_text, max_size=4), page_text, st.lists(st.tuples(page_text, page_text), max_size=3))
def test_text_stays_in_its_form_field(action, hidden, note, options):
    fields = "".join(f'<input type="hidden" name="{k}" value="{escape(v)}">' for k, v in hidden.items())
    choices = "".join(f'<option value="{escape(v)}">{escape(label)}</option>' for v, label in options)
    page = (f'<div>{escape(note)}</div><form action="{escape(action)}">{fields}<textarea name="0">{escape(note)}</textarea>'
            f'<select name="1">{choices}</select><p title="{escape(note)}">{escape(note)}</p></form>'
            f'<form action="/other"><input name="2" value="x"></form>')
    found, read = forms.parse_form(page)
    assert found == action
    assert {k: v for k, v in read.items() if k != "1"} == {**hidden, "0": note}
    assert [v for v, _ in forms.parse_form_options(page).get("1", [])] == [v for v, _ in options]


ENTRY = "id=1&amp;eventId={0}&amp;eventDate={1}"
budget_dates = st.dates().map(str) | st.sampled_from(["forever", "never", "0001-01-01", "9999-12-31", "31 Dec 9999"]) | page_text
budget_rows = st.tuples(st.sampled_from(["1.00", "1,000", "9" * 400]) | page_text,
                        st.sampled_from(["per month", "per 2 weeks", "per 999 years", "per 999 days"]) | page_text, budget_dates, budget_dates)


@fuzz
@given(st.lists(budget_rows, min_size=1, max_size=3))
@example([("1.00", "per 2 weeks", "2000-01-01", "9999-12-31")])
def test_a_budget_list_is_read_whole_or_refused(rows):
    cells = "".join(
        f"<tr><td>{escape(amount)}</td><td>{escape(every)}</td><td>{escape(start)}</td><td>{escape(until)}</td>"
        f'<td><a href="/budget/edit?id=1&amp;eventId={i}&amp;eventDate={escape(start)}">Edit</a>'
        f'<a href="/budget/delete?budgetId=1&amp;eventId={i}&amp;eventDate={escape(start)}">Delete</a></td></tr>'
        for i, (amount, every, start, until) in enumerate(rows, 1))
    heading = "".join(f"<th>{c}</th>" for c in pages.budgets.BUDGET_COLUMNS)
    try:
        entries = pages.budgets.parse_budget_list(f'<table class="UIItemList"><tr>{heading}</tr>{cells}</table>')
    except apix.BuxferError:
        return
    assert len(entries) == len(rows)
    assert all(not e["last"] or e["last"] >= e["start"] for e in entries)


class Kept(HTMLParser):
    """The tags and attributes in a page."""
    def __init__(self):
        super().__init__()
        self.tags, self.attributes, self.sources = set(), set(), set()

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        self.attributes |= {k for k, _ in attrs}
        self.sources |= {v for k, v in attrs if k == "src"}


@fuzz
@given(html, page_text, text)
def test_a_saved_page_has_nothing_that_runs_or_loads(page, title, css):
    try:
        wanted = safe_html.wanted(page)
        saved = safe_html.safe_page(page, title, {**{a: css for a in wanted.stylesheets},
                                                  **{a: "data:" + css for a in wanted.images}})
    except formatting.Problem:
        return
    kept = Kept()
    kept.feed(saved)
    kept.close()
    assert kept.tags <= safe_html.TAGS | {"img", "html", "head", "meta", "title", "style", "body"}
    assert kept.attributes <= safe_html.ATTRIBUTES | {"charset", "http-equiv", "content", "media", "src", "alt", "height"}
    assert all(s.startswith("data:") for s in kept.sources)
    head = f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{safe_html.POLICY}">'
    assert saved.startswith(head)


@fuzz
@given(page_text, page_text)
def test_a_saved_page_keeps_its_text_in_place(first, second):
    page = f'<style>{second}</style><p class="{escape(first)}">{escape(first)}</p><script>gone</script><td>{escape(second)}</td>'
    try:
        saved = safe_html.safe_page(page, second)
    except formatting.Problem:
        assert "<" in second  # a style that never ends
        return
    assert f"<title>{escape(second)}</title><style>" in saved
    assert "<" not in saved.split("<style>", 1)[1].split("</style>", 1)[0]
    if "<" not in second:  # else some of it is elements of the page
        assert saved.endswith(f'<body><p class="{escape(first)}">{escape(first)}</p><td>{escape(second)}</td></body></html>\n')

# --- files, JSON and small values ---

START, END = "2025-01-01", "2025-01-31"
CELLS = ["ID", "Date", "Amount", "Account", "IOU", "2025-01-05", "1", "Sample", "=1+1", '"', '"x"y']
csv_lines = st.lists(st.lists(st.sampled_from(CELLS) | text, max_size=6).map(",".join), max_size=6).map("\n".join)
csv_file = st.builds(lambda head, lines: head + lines, st.sampled_from(["", "ID,Date,Amount,Account\n"]), csv_lines)
ofx_file = st.lists(st.sampled_from(["<OFX>", "</OFX>", "<STMTRS>", "<CCSTMTRS>", "<INVSTMTRS>", "<STMTTRN>", "</STMTTRN>", "<ACCTID>1",
                                     "<FITID>1", "<DTPOSTED>20250105", "<DTPOSTED>2025", "<BALAMT>1"]) | text, max_size=14).map(
                                         lambda parts: "<OFX>" + "\n".join(parts) + "</OFX>")
qif_file = st.lists(st.sampled_from(["!Type:Bank", "D2025-01-05", "D2024-01-05", "D", "T1.00", "^"]) | text, max_size=10).map(
    lambda lines: "!Type:Bank\n" + "\n".join(lines))


@pytest.mark.parametrize("files", [csv_file, ofx_file, qif_file, text], ids=["csv", "ofx", "qif", "text"])
@fuzz
@given(st.data(), st.binary(max_size=20), st.none() | st.just(("1",)) | st.just(("Sample",)))
def test_an_export_is_checked_or_refused(files, data, extra, allowed):
    data = data.draw(files).encode("utf-8", "surrogatepass")
    for check in exports.CHECKS.values():
        for file in (data, data + extra, extra + data):
            try:
                found = check(file, START, END, allowed)
            except formatting.Problem:
                continue
            assert found.transactions <= found.rows


@fuzz
@given(st.lists(st.tuples(st.dates(), st.sampled_from(["Sample", "Other"])), min_size=1, max_size=4))
def test_an_export_never_passes_with_a_date_or_account_not_asked_for(rows):
    csv = "ID,Date,Amount,Account\n" + "".join(f"{i},{day},1.00,{name}\n" for i, (day, name) in enumerate(rows))
    ofx = "<OFX>" + "".join(f"<STMTRS><ACCTID>{name}<STMTTRN><DTPOSTED>{str(day).replace('-', '')}<FITID>{i}</STMTTRN></STMTRS>"
                            for i, (day, name) in enumerate(rows)) + "</OFX>"
    fits = all(START <= str(day) <= END and name == "Sample" for day, name in rows)
    for kind, file in (("csv", csv), ("ofx", ofx)):
        try:
            passed = exports.CHECKS[kind](file.encode(), START, END, ("Sample",)).rows == len(rows)
        except formatting.Problem:
            passed = False
        assert passed == fits


counts = st.dictionaries(st.sampled_from([*pages.sync._SYNC_COUNTS, "syncEventIds"]), st.integers(-1, 4) | json_values, max_size=2)
progress = counts.map(lambda odd: {**dict.fromkeys(pages.sync._SYNC_COUNTS, 1), "syncEventIds": ["1"], **odd})  # mostly as it should be


@fuzz
@given(progress | json_values)
def test_sync_progress_is_read_or_refused(found):
    try:
        read = pages.sync._sync_progress({"progress": found})
    except formatting.Problem:
        return
    assert read.status in range(4) and min(read[:-1]) >= 0


@fuzz
@given(text | st.integers() | st.none())
def test_small_values_never_crash(value):
    apix.parse_day(value)
    assert all(re.search(r"\d", code) for code in transfers.codes(value))
