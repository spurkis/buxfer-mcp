"""upload_statement: statement upload into one account on the website."""
from unittest.mock import patch

import httpx
import pytest

from buxfer_mcp import apix, audit, pages, tools

from support import answering, patched, run, signed_in

pytestmark = pytest.mark.usefixtures("allow_writes")

OFX = "OFXHEADER:100\n<OFX><STMTTRN><DTPOSTED>20261219<TRNAMT>-3.00<FITID>1<NAME>Sample</STMTTRN></OFX>"
CSV = "Date,Description,Amount\n2026/12/19,Sample,-4.00\n"


def status_html(text):
    return (f'<div class="UIPageStatus success async" controller="UIPageStatusController" controllerData="[]" id="x1">{text}</div>'
            '<div class="other">Rest of the page</div>')


class Site:
    def __init__(self, added=1, csv=False, dialog_account="11"):
        self.total, self.added, self.csv, self.dialog_account = 5, added, csv, dialog_account
        self.uploads, self.posts = [], []

    async def fetch_total(self, params):
        assert params == {"accountId": "11"}
        return self.total

    async def fetch_items(self, path, params=None):
        return [{"id": 11, "name": "Sample Account"}, {"id": 12, "name": "Other Account"}]

    async def upload_file(self, name, data):
        self.uploads.append((name, data))
        return "up-1"

    async def get_form(self, path, params=None):
        assert path == "/upload"
        return "tok", "/w/upload", {"accountId": self.dialog_account, "": "", "uploadType": "auto", "taskId": "t",
                                    "shouldUsePreviousFieldMap": "on", "shouldImportTags": "on"}

    async def post_form_body(self, action, token, fields):
        self.posts.append(dict(fields))
        if self.csv and len(self.posts) == 1:
            html = ('<form action="/w/upload"><input name="uploadId" value="up-1"/><input name="shouldImportTags" value="on"/><div name="dateFormat" value="0" class="UIPopup UIDropdown"><input name="dateFormat" type="hidden" value="0"/>'
                    '<div class="dropdownOption realOption" value="YYYY/MM/DD"><div class="optionValue">YYYY/MM/DD</div></div>'
                    '<div class="dropdownOption realOption" value="MM/DD/YYYY"><div class="optionValue">MM/DD/YYYY</div></div></div>'
                    ''
                    '<input name="field-0" value="1"/><input name="field-1" value="2"/><input name="field-2" value="3"/></form>')
            return {"status": "OK", "html": html, "authToken": "tok2"}
        self.total += self.added
        # As Buxfer replies to an OFX upload (live 2026-12-25): mesg is empty, the result is in the page content
        return {"status": "OK", "mesg": "", "html": status_html("1 new transaction downloaded")}

    def call(self, **kwargs):
        with patched(signed_in(),
                     patch.object(apix, "fetch_total", self.fetch_total),
                     patch.object(apix, "fetch_items", self.fetch_items),
                     patch.object(pages.upload, "upload_file", self.upload_file),
                     patch.object(apix, "get_form", self.get_form),
                     patch.object(apix, "post_form_body", self.post_form_body)):
            return run(tools.upload.upload_statement(**kwargs))


def test_ofx_from_content_imports_and_counts():
    site = Site()
    out = site.call(account_id="11", content=OFX, file_name="s.ofx")
    assert site.uploads == [("s.ofx", OFX.encode())]
    [posted] = site.posts
    assert posted["accountId"] == "11" and posted["uploadId"] == "up-1" and posted["uploadType"] == "auto"
    assert "shouldCreateReminder" not in posted and "" not in posted
    assert "1 new transaction in the account (5 → 6)" in out and 'Buxfer says: "1 new transaction downloaded"' in out


def reply_with(**reply):
    site = Site()

    async def post_form_body(action, token, fields):
        return {"status": "OK", **reply}
    site.post_form_body = post_form_body
    return site.call(account_id="11", content=OFX, file_name="s.ofx")


def test_buxfers_message_is_taken_from_mesg_when_it_has_one():
    out = reply_with(mesg="From mesg", html=status_html("From the page"))
    assert 'Buxfer says: "From mesg"' in out and "From the page" not in out


S = '<div class="UIPageStatus success async">'


@pytest.mark.parametrize("html, said", [
    ('<div class="async success UIPageStatus">\n  Uploaded. <b>3</b> <span>new</span>.<br/><em>Done</em> &amp; dusted\n</div><p>after</p>',
     "Uploaded. 3 new. Done & dusted"),
    (f'<div class="x">{S}<strong>Done</strong></div>after</div>', "Done"),
    (f'{S}Token v2:48247e9efabcdef0123456789 here</div>', "Token <token> here"),
])
def test_only_the_status_text_is_taken(html, said):
    assert f'Buxfer says: "{said}"' in reply_with(mesg="", html=html)


@pytest.mark.parametrize("html", [
    None, "", 5, ["x"], {"a": "b"}, "<div>3 new transactions</div>", '<div class="UIPageStatus error">No</div>',
    f"{S}</div>", f"{S}never closed, so the rest of the page follows",
    f'{S}{"too long " * 50}</div>',
    # an unclosed status div inside another one
    f"<div>{S}Done<p>Other page text</p></div>",
    f"<div>{S}Done</section>Other page text</div>",
    # anything but a few inline tags
    f"{S}Done<textarea>ta</textarea></div>", f"{S}Done<template>tp</template></div>",
    f"{S}Done<button>Close</button></div>", f'{S}Done<a href="/x">Undo</a></div>',
    f"{S}Done<script>var t = 1;</script></div>", f"{S}<div>Inner</div> outer</div>",
    # addresses and tokens in another shape
    f"{S}See https://example.test/x</div>", f"{S}See /x?__authToken=abc123</div>",
    # another outcome as well as success
    '<div class="UIPageStatus success error">Done</div>',
    f'<div class="UIPageStatus error">No</div>{S}Done</div>', f'{S}Done</div><div class="UIPageStatus warning">But</div>',
])
def test_no_status_text_means_no_buxfer_says_line(html):
    out = reply_with(mesg="", html=html)
    assert out.startswith("⚠️") and "isn't confirmed" in out and "✅" not in out and "Buxfer says" not in out


def test_a_file_with_nothing_new_shows_buxfers_sentence():
    said = "Statement has been uploaded successfully. No new transactions downloaded."
    out = reply_with(mesg="", html=status_html(said))
    assert "0 new transactions" in out and f'Buxfer says: "{said}"' in out


@pytest.mark.parametrize("html", [5, ["x"]])
def test_an_odd_reply_to_the_csv_column_map_is_not_a_failure(html):
    """The rows are in by then, so an error would invite a second upload."""
    site = Site(csv=True)
    real = site.post_form_body

    async def post_form_body(action, token, fields):
        body = await real(action, token, fields)
        return body if len(site.posts) == 1 else {**body, "mesg": "", "html": html}
    site.post_form_body = post_form_body
    out = site.call(account_id="11", content=CSV, file_name="s.csv", csv_columns="date, memo, amount", date_format="YYYY/MM/DD")
    assert out.startswith("⚠️") and "isn't confirmed" in out and "(5 → 6)" in out and "Buxfer says" not in out


@pytest.mark.parametrize("added", [0, 1])
def test_the_count_says_future_rows_are_not_in_it(added):
    """Buxfer's count, without keywords, leaves out transactions dated after today."""
    out = Site(added=added).call(account_id="11", content=OFX, file_name="s.ofx")
    assert "MCP server's own count" in out and "dated after today" in out and "keywords" in out
    assert "can count them as new" in out


def test_ofx_from_a_file_by_account_name(tmp_path):
    f = tmp_path / "bank.qfx"
    f.write_text(OFX)
    site = Site()
    out = site.call(account_name="sample account", file_path=str(f), upload_type="qfx")
    assert site.uploads[0][0] == "bank.qfx" and site.posts[0]["uploadType"] == "ofx" and out.startswith("✅")


def test_csv_without_columns_returns_the_suggestion_and_imports_nothing():
    site = Site(csv=True)
    out = site.call(account_id="11", content=CSV, file_name="s.csv")
    assert len(site.posts) == 1 and site.total == 5
    assert "shouldUsePreviousFieldMap" not in site.posts[0]  # always ask for the map
    assert "upload_type" not in out and "Nothing was imported yet" in out and "column 1: date" in out and "date format: (not set)" in out


def test_csv_with_columns_posts_the_map():
    site = Site(csv=True)
    out = site.call(account_id="11", content=CSV, file_name="s.csv", csv_columns="date, memo, amount", date_format="YYYY/MM/DD")
    assert len(site.posts) == 2
    m = site.posts[1]
    assert (m["field-0"], m["field-1"], m["field-2"]) == ("1", "9", "3") and m["uploadId"] == "up-1" and m["accountId"] == "11"
    assert m["dateFormat"] == "YYYY/MM/DD"
    assert out.startswith("✅") and "(5 → 6)" in out


def test_csv_with_the_wrong_number_of_columns_stops():
    site = Site(csv=True)
    out = site.call(account_id="11", content=CSV, file_name="s.csv", csv_columns="date,amount")
    assert "names 2 columns, but the file has 3" in out and len(site.posts) == 1


@pytest.mark.parametrize("kwargs, message", [
    ({"content": OFX, "file_name": "s.ofx"}, "Give account_id or account_name"),
    ({"account_id": "11", "content": OFX}, "Give file_name"),
    ({"account_id": "11"}, "Give file_path"),
    ({"account_id": "11", "file_path": "/nope/x.ofx"}, 'No file at "/nope/x.ofx"'),
    ({"account_id": "11", "content": OFX, "file_name": "s.ofx", "upload_type": "pdf"}, "upload_type must be"),
    ({"account_id": "11", "content": OFX, "file_name": "s.ofx", "csv_columns": "date"}, "only applies to CSV"),
    ({"account_id": "11", "content": CSV, "file_name": "s.csv", "csv_columns": "date,when"}, "unknown 'when'"),
])
def test_bad_input_uploads_nothing(kwargs, message):
    site = Site()
    out = site.call(**kwargs)
    assert message in out and site.uploads == [] and site.posts == []


def test_policy_checked_before_uploading(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "12")
    site = Site()
    out = site.call(account_id="11", content=OFX, file_name="s.ofx")
    assert out.startswith("🔒") and site.uploads == []


def test_dialog_for_another_account_stops():
    site = Site(dialog_account="99")
    out = site.call(account_id="11", content=OFX, file_name="s.ofx")
    assert "another account" in out and site.posts == []


def test_upload_id_parsing():
    assert pages.upload.UPLOAD_ID_RE.search("<script>parent.FileUploader.finishUpload('ui-upload', 'abc123');</script>")
    assert "<token>" in pages.upload._redact("x v2:48247e9efabcdef0123456789 y")


def test_upload_options_object_parsing():
    reply = ('<script>parent.FileUploader.finishUpload({"idPrefix":"ui-upload","inputName":"uploadId",'
             '"uploadId":"f-42","fileName":"s.ofx"});</script>')
    m = pages.upload.UPLOAD_ID_RE.search(reply)
    options = {k: q or b for k, q, b in pages.upload.UPLOAD_OPTION_RE.findall(m.group(1))}
    assert options["uploadId"] == "f-42" and options["fileName"] == "s.ofx"
    # Buxfer's real reply (2026-12): the id is a bare number
    real = ('window.top.FileUploader.finishUpload({"uploadId":1161856,"idPrefix":"ui-upload","inputName":"uploadId",'
            '"shouldAutoSubmit":false,"allowMultiple":false});')
    m = pages.upload.UPLOAD_ID_RE.search(real)
    options = {k: q or b for k, q, b in pages.upload.UPLOAD_OPTION_RE.findall(m.group(1))}
    assert options["uploadId"] == "1161856" and options["shouldAutoSubmit"] == "false"


def test_redact_url_encoded_token():
    assert "fcda" not in pages.upload._redact("/account?__authToken=v2%3Afcda568a183e76b0e8788068f147b476&x=1")


def test_csv_suggestion_lists_date_formats_and_refuses_an_unknown_one():
    site = Site(csv=True)
    out = site.call(account_id="11", content=CSV, file_name="s.csv")
    assert 'date format: (not set) (choices: "YYYY/MM/DD", "MM/DD/YYYY")' in out
    site = Site(csv=True)
    out = site.call(account_id="11", content=CSV, file_name="s.csv", csv_columns="date, memo, amount", date_format="DD.MM.YY")
    assert "isn't one of Buxfer's" in out and len(site.posts) == 1 and site.total == 5


def test_csv_without_a_date_format_stops_when_buxfer_has_none():
    site = Site(csv=True)
    out = site.call(account_id="11", content=CSV, file_name="s.csv", csv_columns="date, memo, amount")
    assert "give date_format" in out and len(site.posts) == 1 and site.total == 5


# === BUXFER_WRITE_ACCOUNTS and what a file names ===

QIF = "!Type:Bank\nD12/20/2026\nT-3.00\nPSample\nMmemo\nN12\nCX\n^\n"
BANK_OFX = ("OFXHEADER:100\n<OFX><BANKACCTFROM><BANKID>1<ACCTID>999<ACCTTYPE>CHECKING</BANKACCTFROM>"
            "<STMTTRN><TRNTYPE>DEBIT<TRNAMT>-3.00<FITID>1<NAME>Sample</STMTTRN></OFX>")


@pytest.mark.parametrize("name, text, kind", [
    ("s.ofx", OFX, "ofx"), ("s.qfx", BANK_OFX, "ofx"), ("s.ofx", BANK_OFX.replace("999", "11"), "ofx"),
    ("s.ofx", BANK_OFX.replace("<TRNTYPE>DEBIT", "<TRNTYPE>XFER"), "ofx"),
    ("s.qif", QIF, "qif"), ("s.qif", QIF.replace("PSample", "PSample\nLHome:Repairs"), "qif"),
    ("s.qif", QIF.replace("!Type:Bank", "!Type: Bank") + QIF + "\x1a", "qif"), ("s.ofx", "\ufeff\n<?xml version='1.0'?>" + BANK_OFX[14:], "ofx"),
    ("s.QIF", "\ufeff" + QIF.replace("\n", "\r\n"), "qif"), ("s.csv", CSV, "csv")])
def test_a_plain_file_is_uploaded_as_the_format_it_was_checked_as(monkeypatch, name, text, kind):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
    site = Site()
    out = site.call(account_id="11", content=text, file_name=name)
    assert out.startswith("✅") and site.posts[0]["uploadType"] == kind
    assert "shouldUsePreviousFieldMap" not in site.posts[0]


@pytest.mark.parametrize("name, text, kwargs, why", [
    ("s.qif", QIF.replace("PSample", "L[Other Account]"), {}, "square brackets"),
    ("s.qif", QIF.replace("PSample", " l [Other Account]"), {}, "square brackets"),
    ("s.qif", QIF.replace("PSample", "LHome/[Other Account]"), {}, "square brackets"),
    ("s.qif", QIF.replace("PSample", "L other account "), {}, "square brackets"),
    ("s.qif", QIF.replace("PSample", "S[Other Account]\n$-3.00"), {}, "may only have the lines"),
    ("s.qif", QIF.replace("\nPSample", "\rL[Other Account]"), {}, "square brackets"),
    ("s.qif", "!Account\nNOther Account\nTBank\n^\n" + QIF, {}, "must start with"),
    ("s.qif", QIF + "!Account\nNOther Account\n^\n" + QIF, {}, "may only have the lines"),
    ("s.qif", QIF.replace("Bank", "Invst"), {}, "must start with"),
    ("s.qif", "", {}, "Give file_path"),
    ("s.iif", "!TRNS\tACCNT\n", {}, "IIF files can name"),
    ("s.json", "[]", {}, "JSON files can name"),
    ("s.ofx", BANK_OFX, {"upload_type": "iif"}, "IIF files can name"),
    ("s.csv", QIF, {}, "look like a CSV"),
    ("s.csv", " " + OFX, {}, "look like a CSV"),
    ("s.csv", QIF, {"upload_type": "ofx"}, "look like an OFX"),
    ("s.ofx", BANK_OFX.replace("<NAME>", "<BANKACCTTO><ACCTID>5<ACCTTYPE>SAVINGS</BANKACCTTO><NAME>"), {}, "the other side of a transfer"),
    ("s.ofx", BANK_OFX.replace("<NAME>", "< ccacctto ></ccacctto><NAME>"), {}, "names another account"),
    ("s.ofx", BANK_OFX + BANK_OFX, {}, "more than one account"),
    ("s.ofx", BANK_OFX + "<!ENTITY x 'y'>", {}, "look like an OFX"),
    ("s.qif", QIF + "\0", {}, "plain text file"),
    ("s.csv", CSV.replace("Sample", "Sam\u2028ple"), {}, "plain text file"),
    ("s.ofx", BANK_OFX + "\x0b", {}, "plain text file"),
    ("s.qif", QIF.replace("PSample", "PSample\x85LOther Account"), {}, "plain text file"),
    ("s.qif", QIF.replace("PSample", "PSample\x0cLOther Account"), {}, "plain text file"),
    ("s.qif", QIF.replace("PSample", "^LOther Account"), {}, "line of its own"),
    ("s.qif", QIF.replace("PSample", "PSample^LOther Account"), {}, "line of its own"),
    ("s.qif", QIF.replace("Mmemo", "Mmemo [Other Account]"), {}, "square brackets"),
    ("s.csv", CSV + BANK_OFX, {}, "look like a CSV"),
    ("s.csv", "\ufeff\ufeff" + QIF, {}, "look like a CSV"),
    ("s.csv", QIF.split("\n", 1)[1], {}, "look like a CSV"),
    ("s.ofx", QIF + "<OFX></OFX>", {}, "look like an OFX"),
])
def test_a_file_that_may_reach_another_account_is_refused_when_accounts_are_limited(monkeypatch, name, text, kwargs, why):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
    site = Site()
    out = site.call(account_id="11", content=text, file_name=name, **kwargs)
    assert why in out and out.startswith(("🔒", "❌")) and site.uploads == [] and site.posts == []
    if text:
        assert out.startswith("🔒") and "Nothing was uploaded" in out
        monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "all")
        site.call(account_id="11", content=text, file_name=name, **kwargs)
        assert len(site.posts) == 1


@pytest.mark.parametrize("encoding", ["utf-8", "latin-1"])
def test_a_category_is_compared_with_account_names_in_the_files_encoding(monkeypatch, tmp_path, encoding):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
    f = tmp_path / "s.qif"
    f.write_bytes(QIF.replace("PSample", "LÉpargne").encode(encoding))
    site = Site()

    async def fetch_items(path, params=None):
        return [{"id": 11, "name": "Sample Account"}, {"id": 12, "name": "Épargne"}]
    site.fetch_items = fetch_items
    out = site.call(account_id="11", file_path=str(f))
    assert out.startswith("🔒") and "square brackets" in out and site.uploads == []


def test_a_type_column_can_be_imported_when_accounts_are_limited(monkeypatch):
    """A row of type Transfer comes in without another account (live 2026-12-27)."""
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
    site = Site(csv=True)
    out = site.call(account_id="11", content=CSV, file_name="s.csv", csv_columns="date,type,amount", date_format="YYYY/MM/DD")
    assert out.startswith("✅") and site.posts[1]["field-1"] == "8"


@pytest.mark.parametrize("expired_at", ["GET", "POST"])
def test_a_session_that_expires_while_the_file_is_staged(write_checked, expired_at):
    """Both steps are requests of their own, which send the server to the sign-in page."""
    def handle(request):
        if request.method == expired_at:
            return httpx.Response(302, headers={"location": "/login"})
        return httpx.Response(200, text='<form action="/w/upload/file"><input name="__authToken" value="t"></form>')
    with signed_in(), answering(handle), pytest.raises(apix.SessionError, match="expired"):
        run(pages.upload.upload_file("a.ofx", b"x"))


@pytest.mark.parametrize("columns, row, warned", [
    ("date,type,amount", "2026/12/18,Transfer,-5.00\n", True), ("date,type,amount", "2026/12/18,Expense,-5.00\n", False),
    ("date,description,amount", "2026/12/18,Transfer,-5.00\n", False)])
def test_transfers_in_a_type_column_get_a_warning(columns, row, warned):
    """Buxfer saved a transfer out as one in, and said nothing (live 2026-12-27)."""
    out = Site(csv=True).call(account_id="11", content=CSV + row, file_name="s.csv", csv_columns=columns, date_format="YYYY/MM/DD")
    assert out.startswith("✅") and ("wrong direction" in out) == warned


# === Dates that can be read two ways: Buxfer asks for dateFormat alone (live 2026-12-28) ===

YEAR_FIRST, MONTH_FIRST = ("YYYY/MM/DD", "YYYY/DD/MM"), ("MM/DD/YYYY", "DD/MM/YYYY")
AMBIGUOUS_QIF = "!Type:Bank\nD10/07/2026\nT-3.00\nPSample\n^\n"


def date_question(choices, account="11", more=""):
    options = "".join(f'<div class="dropdownOption realOption" value="{c}"><div class="optionValue">{c}</div></div>' for c in choices)
    return ('<div class="UIUpload"><form action="/w/upload" method="POST"><div name="dateFormat" value="0" class="UIPopup UIDropdown">'
            f'<input name="dateFormat" type="hidden" value="0"/>{options}</div><input type="hidden" name="taskId" value="t2"/>'
            f'<input type="hidden" name="accountId" value="{account}"/><input type="hidden" name="uploadType" value="ofx"/>'
            f'<input type="hidden" name="uploadId" value="up-1"/><input type="hidden" name="shouldCreateReminder" value="on"/>{more}</form></div>')


class DateSite(Site):
    """Asks for the date format, `times` times, before it imports. Its result comes with a search form, as Buxfer's does."""
    def __init__(self, choices=YEAR_FIRST, times=1, more="", **kwargs):
        super().__init__(**kwargs)
        self.choices, self.times, self.more, self.tokens = choices, times, more, []

    async def post_form_body(self, action, token, fields):
        assert action == "/w/upload"
        self.tokens.append(token)
        if len(self.posts) < self.times:
            self.posts.append(dict(fields))
            return {"status": "OK", "mesg": "", "html": date_question(self.choices, more=self.more), "authToken": "tok2"}
        body = await super().post_form_body(action, token, fields)
        return {**body, "html": body["html"] + '<form action="/transactions"><input name="startDate" value=""/></form>'}


@pytest.mark.parametrize("limited", [False, True])
@pytest.mark.parametrize("choices", [YEAR_FIRST, YEAR_FIRST[::-1]])
@pytest.mark.parametrize("name", ["s.ofx", "s.QFX"])
def test_an_ofx_file_with_ambiguous_dates_is_imported_as_year_month_day(monkeypatch, name, choices, limited):
    if limited:
        monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
    site = DateSite(choices)
    out = site.call(account_id="11", content=OFX, file_name=name)
    assert site.posts[1] == {"dateFormat": "YYYY/MM/DD", "taskId": "t2", "accountId": "11", "uploadType": "ofx", "uploadId": "up-1"}
    assert site.tokens == ["tok", "tok2"]
    assert out.startswith("✅") and "(5 → 6)" in out and "date_format" not in out
    assert "answered year, month, day" in out


def test_an_ambiguous_ofx_file_uploaded_again_adds_nothing():
    site = DateSite(added=0)
    out = site.call(account_id="11", content=OFX, file_name="s.ofx")
    assert len(site.posts) == 2 and out.startswith("✅") and "0 new transactions" in out and "Buxfer says" in out


def test_an_ofx_file_isnt_imported_when_year_month_day_isnt_a_choice():
    site = DateSite(MONTH_FIRST)
    out = site.call(account_id="11", content=OFX, file_name="s.ofx")
    assert out.startswith("❌") and "nothing was imported" in out and '"MM/DD/YYYY"' in out and len(site.posts) == 1
    assert "upload_type" in out


@pytest.mark.parametrize("name, kwargs", [("s.ofx", {}), ("s.qfx", {}), ("s.txt.ofx", {"upload_type": "ofx"})])
def test_a_date_format_for_an_ofx_file_is_refused(name, kwargs):
    site = Site()
    out = site.call(account_id="11", content=OFX, file_name=name, date_format="YYYY/DD/MM", **kwargs)
    assert out.startswith("❌") and "always year, month, day" in out and site.uploads == [] and site.posts == []


@pytest.mark.parametrize("name, choices", [("s.qif", MONTH_FIRST), ("s.iif", MONTH_FIRST), ("s.qif", YEAR_FIRST)])
def test_other_files_with_ambiguous_dates_ask_for_the_format(name, choices):
    site = DateSite(choices)
    out = site.call(account_id="11", content=AMBIGUOUS_QIF, file_name=name)
    assert out.startswith("ℹ️ Nothing was imported yet") and all(f'"{c}"' in out for c in choices)
    assert "ask the person" in out and len(site.posts) == 1 and site.total == 5


@pytest.mark.parametrize("wanted", MONTH_FIRST)
def test_the_date_format_given_is_sent(wanted):
    site = DateSite(MONTH_FIRST)
    out = site.call(account_id="11", content=AMBIGUOUS_QIF, file_name="s.qif", date_format=wanted.lower())
    assert site.posts[1]["dateFormat"] == wanted and out.startswith("✅") and "wasn't used" not in out


def test_a_date_format_that_isnt_a_choice_imports_nothing():
    site = DateSite(MONTH_FIRST)
    out = site.call(account_id="11", content=AMBIGUOUS_QIF, file_name="s.qif", date_format="YYYY/MM/DD")
    assert out.startswith("❌") and "isn't one of Buxfer's choices" in out and len(site.posts) == 1


def test_a_date_format_that_buxfer_didnt_ask_for_gets_a_warning():
    out = Site().call(account_id="11", content=AMBIGUOUS_QIF, file_name="s.qif", date_format="MM/DD/YYYY")
    assert out.startswith("✅") and "date_format wasn't used" in out


@pytest.mark.parametrize("mesg", ["", "Statement staged"])
def test_a_question_the_server_doesnt_know_isnt_a_success(mesg):
    site = Site()

    async def post_form_body(action, token, fields):
        site.posts.append(dict(fields))
        return {"status": "OK", "mesg": mesg, "html": '<form action="/w/upload?x=secret"><input name="currency" value="1"/></form>'}
    site.post_form_body = post_form_body
    out = site.call(account_id="11", content=OFX, file_name="s.ofx")
    assert out.startswith("⚠️") and "isn't confirmed" in out and "✅" not in out
    assert '"currency"' in out and "secret" not in out and len(site.posts) == 1


def test_a_date_question_asked_again_isnt_a_success():
    site = DateSite(times=2)
    out = site.call(account_id="11", content=OFX, file_name="s.ofx")
    assert out.startswith("⚠️") and "another question" in out and len(site.posts) == 2 and site.total == 5


@pytest.mark.parametrize("html", ['<div class="UIPageStatus error">No</div>', '<form action="/w/other"><input name="a" value="1"/></form>', ""])
def test_text_in_mesg_alone_isnt_a_success(html):
    out = reply_with(mesg="The file could not be read", html=html)
    assert out.startswith("⚠️") and "isn't confirmed" in out and "✅" not in out
    assert 'Buxfer says: "The file could not be read"' in out and "are matched" not in out


def test_the_answer_keeps_the_format_that_was_checked(monkeypatch):
    """Buxfer's form could name another format, or turn a saved column map on."""
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
    more = '<input type="hidden" name="uploadType" value="auto"/><input name="shouldUsePreviousFieldMap" value="on"/>'
    site = DateSite(MONTH_FIRST, more=more)
    site.call(account_id="11", content=AMBIGUOUS_QIF, file_name="s.qif", date_format="MM/DD/YYYY")
    assert [p["uploadType"] for p in site.posts] == ["qif", "qif"] and "shouldUsePreviousFieldMap" not in site.posts[1]


def test_an_unconfirmed_import_that_cant_be_counted_isnt_called_accepted(log):
    site = DateSite(times=2)
    real = site.fetch_total

    async def fetch_total(params):
        if site.posts:
            raise apix.BuxferError("Buxfer didn't answer")
        return await real(params)
    site.fetch_total = fetch_total
    with audit.recording("upload_statement"):
        out = site.call(account_id="11", content=OFX, file_name="s.ofx")
    assert out.startswith("⚠️ The import of") and "isn't confirmed" in out and "couldn't be counted" in out
    assert "accepted" not in out and "didn't answer" in out and log()[0]["result"] == "check"


def test_the_reply_shown_is_the_one_in_doubt():
    site = DateSite(MONTH_FIRST)

    async def post_form_body(action, token, fields):
        site.posts.append(dict(fields))
        last = '<form action="/w/upload"><input name="currency" value="1"/></form>'
        return {"status": "OK", "html": last if len(site.posts) == 2 else date_question(MONTH_FIRST)}
    site.post_form_body = post_form_body
    out = site.call(account_id="11", content=CSV, file_name="s.csv", date_format="MM/DD/YYYY")
    assert out.startswith("⚠️") and '"currency"' in out and "taskId" not in out


@pytest.mark.parametrize("site, kwargs, results", [
    (DateSite(MONTH_FIRST), {}, []),
    (DateSite(MONTH_FIRST), {"date_format": "nope"}, []),
    (DateSite(MONTH_FIRST), {"date_format": "MM/DD/YYYY"}, ["ok"]),
    (DateSite(MONTH_FIRST, times=2), {"date_format": "MM/DD/YYYY"}, ["check"]),
])
def test_the_audit_log_has_only_uploads_that_buxfer_was_told_to_import(log, site, kwargs, results):
    with audit.recording("upload_statement"):
        site.call(account_id="11", content=AMBIGUOUS_QIF, file_name="s.qif", **kwargs)
    assert [line["result"] for line in log()] == results
