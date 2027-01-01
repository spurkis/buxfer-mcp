"""download_transactions, over a fake Buxfer that answers HTTP requests (docs/ADR/0007, checks 1 to 12). All names
and numbers are made up. Paths themselves are tested in test_files.py."""
import asyncio
import datetime
import gzip
import os
import re
import urllib.parse
from unittest.mock import patch

import httpx
import pytest

from buxfer_mcp import exports, files, pacing, pages

from support import answering, call, signed_in
from test_marking import HOSTILE, check_marked

HEAD = "ID,Date,Description,Currency,Amount,Type,Tags,Account,Status,Memo,IOU\n"
LINK = "https://www.buxfer.com/download/file?id=1&fileName=transactions.csv&fileLocation=%2Fplanted%2Fpath&contentType=x"
JAN = {"start_date": "2025-01-01", "end_date": "2025-01-31"}


# As Buxfer writes it: 11 headings, and 10 cells in a row, without the comma of the empty IOU
def row(tid=501, date="2025-01-15", text="Shop", amount="-12.34", account="Alpha", memo=" "):
    return f'{tid},{date},"{text}",ABC,"{amount}",Expense,Food,"{account}",Cleared,"{memo}"\n'


def ofx(*statements, end="</OFX>\n"):
    """statements: (account id, [(date, transaction id)])."""
    body = "".join(
        f"<STMTTRNRS>\n<STMTRS>\n<BANKACCTFROM>\n<ACCTID>{account}\n</BANKACCTFROM>\n<BANKTRANLIST>\n"
        + "".join(f"<STMTTRN>\n<DTPOSTED>{day}000000[-8:PST]\n<TRNAMT>-1.00\n<FITID>{day}{tid}\n<NAME>Shop\n</STMTTRN>\n"
                  for day, tid in rows) + "</BANKTRANLIST>\n</STMTRS>\n</STMTTRNRS>\n" for account, rows in statements)
    return f"OFXHEADER:100\nDATA:OFXSGML\n\n<OFX>\n{body}{end}"


def qif(*days):
    return "!Type:Bank\n" + "".join(f"D{d}\nT-1.00\nPShop\nMDinner\n^\n" for d in days)


class Buxfer:
    def __init__(self, file=HEAD + row(), **changes):
        self.file, self.total, self.sent, self.posts = file, 1, [], []
        self.accounts = [{"id": 11, "name": "Alpha"}, {"id": 12, "name": "Beta"}]
        self.formats, self.names = ("csv", "tsv", "ofx", "qif", "html"), ["accountId", "startDate", "endDate", "downloadType", "tags"]
        self.reply = {"status": "OK", "redirectUrl": LINK}
        self.answers = {}  # path -> a function of the request, in place of the usual answer
        self.__dict__.update(changes)

    def form(self):
        options = "".join(f'<option value="{f}">{f}</option>' for f in self.formats)
        inputs = "".join(f'<input type="hidden" name="{n}" value="99">' for n in self.names)
        return (f'<form action="/w/transactions/export">{inputs}<input name="display-startDate" value="1 Jan 2025">'
                f'<select name="format">{options}</select></form>')

    def answer(self, request):
        path = request.url.path
        if path in self.answers:
            return self.answers[path](request)
        if path == "/apix/accounts":
            return httpx.Response(200, json={"items": self.accounts})
        if path == "/download":
            return httpx.Response(200, json={"status": "OK", "authToken": "planted-token", "html": self.form()})
        if path == "/w/transactions/export":
            self.posts.append(dict(urllib.parse.parse_qsl(request.content.decode(), keep_blank_values=True)))
            return httpx.Response(200, json=self.reply)
        if path == "/download/file":
            data = self.file if isinstance(self.file, bytes) else self.file.encode()
            return httpx.Response(200, content=data, headers={"content-type": "application/csv"})
        assert path == "/a/transactions", path
        return httpx.Response(200, json={"status": "OK", "html": f"1 - 1 of {self.total}"})

    def patches(self):
        def handle(request):
            self.sent.append(request)
            return self.answer(request)
        return [answering(handle), signed_in("s=planted-cookie")]

    def download(self, **args):
        return call("download_transactions", {**({} if "month" in args else JAN), **args}, self.patches())


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Downloads").mkdir()
    return tmp_path / "Downloads"


@pytest.fixture(autouse=True)
def nothing_secret_logged(caplog):
    """Check 11, for every test here: Buxfer's link, the cookie and the form's token are never logged."""
    caplog.set_level("DEBUG")
    yield
    logged = " ".join(r.getMessage() + str(r.exc_info or "") for when in ("setup", "call") for r in caplog.get_records(when))
    assert "planted" not in logged and "fileLocation" not in logged


def refused(site, folder, words, **args):
    text, is_error = site.download(**args)
    assert is_error and re.search(words, text), text
    assert list(folder.iterdir()) == []
    for secret in ("planted", "fileLocation"):
        assert secret not in text
    return text


# --- what is asked for ---

@pytest.mark.parametrize("args, words", [
    ({}, "start_date and end_date"), ({"start_date": "2025-01-01"}, "start_date and end_date"),
    ({"end_date": "2025-01-01"}, "start_date and end_date"), ({**JAN, "month": "jan 2025"}, "month"),
    ({"start_date": "2025-02-01", "end_date": "2025-01-01"}, "end_date"),
    ({"start_date": "2025-02-30", "end_date": "2025-03-01"}, "start_date"), ({"month": "x"}, "month"),
    ({**JAN, "format": "html"}, "`format`"), ({**JAN, "account": "1"}, "account"),
    ({**JAN, "account_id": ["11"], "account_name": "Alpha"}, "account_id"),
    ({**JAN, "save_to": "~/Downloads/a.sh"}, "csv"), ({**JAN, "save_to": "~/Downloads/a.ofx"}, "csv"),
    ({**JAN, "save_to": "Downloads"}, "full path"), ({**JAN, "save_to": "//server/share/x.csv"}, "network")])
def test_a_call_that_cannot_be_right_sends_nothing(folder, args, words):
    """Checks 1 and 4."""
    site = Buxfer()
    text, is_error = call("download_transactions", args, site.patches())
    assert is_error and words in text and site.sent == [] and list(folder.iterdir()) == []


def test_unknown_accounts_stop_it_before_the_form(folder):
    for args in ({"account_id": ["11", "77"]}, {"account_name": "Gamma"}):
        site = Buxfer()
        refused(site, folder, "No account", **args)
        assert [r.url.path for r in site.sent] == ["/apix/accounts"]


def test_the_form_is_filled_with_what_was_asked_for(folder):
    """Check 9: the form starts on another account, period and tag (99)."""
    site = Buxfer(HEAD + row() + row(502, account="Beta"))
    site.download(month="jan 2025", account_id=["11", "12"])
    post = site.posts[0]
    assert {k: post[k] for k in ("accountId", "startDate", "endDate", "format", "downloadType", "tags", "__authToken")} == {
        "accountId": "11,12", "startDate": "2025-01-01", "endDate": "2025-01-31", "format": "csv",
        "downloadType": "transactions", "tags": "-1", "__authToken": "planted-token"}
    site = Buxfer()
    site.download()
    assert site.posts[0]["accountId"] == "11,12"  # every account, by id: never left blank


@pytest.mark.parametrize("changes", [
    {"names": ["startDate", "endDate", "downloadType"]}, {"names": ["accountId", "endDate", "downloadType"]},
    {"formats": ("tsv", "ofx")}, {"formats": ()}])
def test_a_changed_form_stops_it_before_the_post(folder, changes):
    site = Buxfer(**changes)
    refused(site, folder, "wasn't as expected")
    assert site.posts == []


# --- the file ---

def test_saved_as_buxfer_sent_it(folder):
    """Checks 2, 3, 5 and 7."""
    data = (HEAD + row(text="Café")).encode()
    text, is_error = Buxfer(data).download(account_name="alpha")
    saved = folder / "buxfer-transactions-2025-01-01-to-2025-01-31.csv"
    assert not is_error and saved.read_bytes() == data and os.path.realpath(saved) in text
    assert "1 row," in text and "the same as Buxfer's own count" in text and '"Alpha"' in text and "formula" not in text
    assert "Café" not in text and "planted" not in text and "fileLocation" not in text
    if os.name != "nt":
        assert saved.stat().st_mode & 0o777 == 0o600
    assert " (2).csv" in Buxfer(data).download()[0]
    assert (folder / "mine.csv").name in Buxfer(data).download(save_to="~/Downloads/mine.csv")[0]
    assert len(list(folder.iterdir())) == 3


def test_a_row_may_have_an_iou(folder):
    text, is_error = Buxfer(HEAD + row() + row(502).replace("\n", ",Sam\n")).download()
    assert not is_error and "2 rows" in text


@pytest.mark.parametrize("head, line", [
    (HEAD, row().replace("\n", ",Sam,x\n")), (HEAD, row().replace(',Cleared," "', ",Cleared")),
    (HEAD.replace(",IOU", ",Other"), row())])
def test_only_the_iou_may_be_left_out(folder, head, line):
    refused(Buxfer(head + line), folder, "cut short or has too many")


def test_ofx_and_qif(folder):
    text, is_error = Buxfer(ofx(("11", [("20250115", 501)]))).download(format="ofx", account_id=["11"])
    assert not is_error and "as OFX: 1 row," in text and (folder / "buxfer-transactions-2025-01-01-to-2025-01-31.ofx").exists()
    text, is_error = Buxfer(qif("2025-01-15")).download(format="qif", account_id=["11"])
    assert not is_error and "as QIF: 1 row," in text and "couldn't check that every row" in text


def test_qif_takes_one_account(folder):
    site = Buxfer(qif("2025-01-15"))
    refused(site, folder, "one account", format="qif")
    assert site.posts == []


@pytest.mark.parametrize("file, kind, words", [
    (HEAD + row() + row(account="Beta", tid=502), "csv", "account that wasn't asked for"),
    (HEAD + row(account=""), "csv", "account that wasn't asked for"),
    (HEAD + row(account="Beta") + row(account="Beta"), "csv", "account that wasn't asked for"),
    (HEAD + row(date="2025-02-01"), "csv", "outside the period"), (HEAD + row(date="15/01/2025"), "csv", "couldn't be read"),
    (HEAD + row()[:20], "csv", "complete CSV|cut short"), (HEAD + "501,2025-01-15\n", "csv", "cut short"),
    ("<html>Log in</html>", "csv", "CSV of transactions"), ("", "csv", "CSV of transactions"),
    (ofx(("11", [("20250115", 501)])), "csv", "CSV of transactions"),
    (HEAD + row(), "ofx", "OFX file"), ("<html></OFX>", "ofx", "OFX file"),
    (ofx(("11", [("20250115", 501)]), end=""), "ofx", "cut short"),
    (ofx(("11", [("20250115", 501)]), ("12", [("20250115", 502)])), "ofx", "account that wasn't asked for"),
    (ofx(("11", [("20250201", 501)])), "ofx", "outside the period"), (ofx(("11", [("x", 501)])), "ofx", "couldn't be read"),
    (HEAD + row(), "qif", "QIF file"), (qif("2025-02-01"), "qif", "outside the period"),
    (qif("2025-01-15")[:-2], "qif", "cut short"), ("!Type:Bank\nT-1.00\n^\n", "qif", "couldn't be read")])
def test_a_file_that_is_not_what_was_asked_for_is_not_saved(folder, file, kind, words):
    """Checks 6 and 9."""
    refused(Buxfer(file), folder, words, format=kind, account_id=["11"])


@pytest.mark.parametrize("file, kind", [
    (HEAD + row() + row(account="Beta", amount="12.34"), "csv"),
    (ofx(("11", [("20250115", 501), ("20250116", 503)]), ("12", [("20250115", 501)])), "ofx")])
def test_the_other_half_of_a_transfer_is_kept_and_counted(folder, file, kind):
    text, is_error = Buxfer(file).download(format=kind, account_id=["11"])
    assert not is_error and "1 of the rows are in accounts that weren't asked for" in text


@pytest.mark.parametrize("extra", [
    [row(account="Beta"), row(account="Beta")], [row(account="Beta"), row(account="Gamma")], [row(), row(account="Beta")]])
def test_a_transfer_has_two_halves(folder, extra):
    refused(Buxfer(HEAD + row() + "".join(extra)), folder, "account that wasn't asked for", account_id=["11"])


STATEMENT = ofx(("11", [("20250115", 501)]))
BALANCE = "<STMTRS>\n<BANKACCTFROM>\n<ACCTID>12\n</BANKACCTFROM>\n<LEDGERBAL>\n<BALAMT>9.00\n</LEDGERBAL>\n</STMTRS>\n"


@pytest.mark.parametrize("file, words", [
    (STATEMENT.replace("</OFX>", BALANCE + "</OFX>"), "names an account"),
    (STATEMENT.replace("</OFX>", BALANCE.replace("STMTRS", "INVSTMTRS") + "</OFX>"), "kind of statement"),
    (STATEMENT.replace("<STMTTRN>", "<STMTTRN>\n<DTPOSTED>20200101\n<FITID>1\n<STMTTRN>"), "inside another"),
    (STATEMENT.replace("</STMTTRN>\n", ""), "cut short")])
def test_an_ofx_file_with_anything_else_in_it(folder, file, words):
    refused(Buxfer(file), folder, words, format="ofx", account_id=["11"])


def test_the_balance_that_comes_with_a_transfers_other_half_is_mentioned(folder):
    file = ofx(("11", [("20250115", 501)]), ("12", [("20250115", 501)]))
    text, is_error = Buxfer(file).download(format="ofx", account_id=["11"])
    assert not is_error and "gives a balance" not in text
    file = file[::-1].replace("</STMTRS>"[::-1], "<BALAMT>9.00\n</STMTRS>"[::-1], 1)[::-1]
    assert "also gives a balance" in Buxfer(file).download(format="ofx", account_id=["11"])[0]


def test_an_account_inside_a_transaction_is_not_the_statements():
    text = ofx(("11", [("20250115", 501), ("20250116", 502)])).replace("<NAME>Shop", "<BANKACCTTO>\n<ACCTID>77\n</BANKACCTTO>", 1)
    assert exports.check_ofx(text.encode(), "2025-01-01", "2025-01-31", {"11"}) == exports.Contents(2, 2, accounts=frozenset({"11"}))


def test_two_accounts_with_one_name_cannot_be_told_apart(folder):
    site = Buxfer(accounts=[{"id": 11, "name": "Alpha"}, {"id": 12, "name": "Alpha"}])
    assert "Another account has the same name" in site.download(account_id=["11"])[0]


def test_an_account_without_rows_is_named(folder):
    text, _ = Buxfer().download(account_id=["11", "12"])
    assert 'Without transactions in the file: "Beta"' in text


@pytest.mark.parametrize("start, counted", [("=", 1), ("+", 1), ("-", 1), ("@", 1), ("\t", 1), ("\r", 1), ("\n", 1), ("x;=", 1), ("a=", 0)])
def test_cells_like_formulas_are_counted(folder, start, counted):
    """Check 7: signed amounts aren't."""
    text, is_error = Buxfer(HEAD + row(text=start + "1+1") + row(502, amount="+5") + row(503, amount="-1,234.50")).download()
    assert not is_error and ("⚠️ 1 cell in the file" in text) == bool(counted)


def test_counts_that_differ_and_a_count_that_fails(folder):
    """Check 8."""
    text, _ = Buxfer(total=5).download()
    assert "The file has 1 different transaction, but Buxfer counts 5" in text and "split" in text
    assert "Archived accounts" in text and "archived accounts aren't included" in text
    transfer = HEAD + row() + row(account="Beta")
    assert "the same as Buxfer's own count" in Buxfer(transfer).download(account_id=["11"])[0]
    assert "1 different transaction, but Buxfer counts 2" in Buxfer(transfer, total=2).download(account_id=["11"])[0]
    text, is_error = Buxfer(answers={"/a/transactions": lambda r: httpx.Response(302)}).download()
    assert not is_error and "couldn't be read" in text and "File: " in text


def test_every_account_download_counts_all_and_notes_archived_omission(folder):
    site = Buxfer(total=3)
    text, is_error = site.download()
    assert not is_error and "every listed account" in text
    assert "archived accounts aren't included" in text
    total_req = [r for r in site.sent if r.url.path == "/a/transactions"][0]
    assert "accountId" not in total_req.url.params
    assert "across all accounts (including archived ones)" in text

    site = Buxfer(total=1)
    text, is_error = site.download(account_id=["11"])
    assert not is_error and "archived accounts aren't included" not in text
    total_req = [r for r in site.sent if r.url.path == "/a/transactions"][0]
    assert total_req.url.params["accountId"] == "11"


def test_nothing_to_save(folder):
    text, is_error = Buxfer(HEAD, total=0).download()
    assert not is_error and "has no transactions" in text and "no file was saved" in text and list(folder.iterdir()) == []
    refused(Buxfer(HEAD, total=40), folder, "Buxfer counts 40")
    text, is_error = Buxfer(HEAD, answers={"/a/transactions": lambda r: httpx.Response(302)}).download()
    assert not is_error and "isn't certain" in text and list(folder.iterdir()) == []


def test_a_period_past_today_says_what_is_missing(folder):
    later = (datetime.date.today() + datetime.timedelta(days=40)).isoformat()
    assert "after today" in Buxfer().download(end_date=later)[0]
    assert "after today" not in Buxfer().download()[0]


# --- asking Buxfer ---

@pytest.mark.parametrize("link", [
    "http://www.buxfer.com/download/file?id=planted", "https://files.example/download/file?id=planted",
    "https://www.buxfer.com.example/download/file", "https://x@www.buxfer.com/download/file", "//files.example/download/file",
    "https://www.buxfer.com:444/download/file", "/transaction/delete?id=planted", "https://[planted", "/download/file?id=\x01planted",
    "", None, 7])
def test_a_link_to_anywhere_else_is_not_followed(folder, link):
    """Check 11."""
    site = Buxfer(reply={"status": "OK", "redirectUrl": link})
    refused(site, folder, "link to the file")
    assert site.sent[-1].url.path == "/w/transactions/export"


def test_a_relative_link_is_buxfers(folder):
    assert not Buxfer(reply={"status": "OK", "redirectUrl": "/download/file?id=1"}).download()[1]


def test_a_redirect_from_the_link_is_an_expired_session(folder):
    """Its content type still says CSV."""
    site = Buxfer(answers={"/download/file": lambda r: httpx.Response(
        302, headers={"location": "https://files.example/planted", "content-type": "application/csv"}, content=HEAD.encode())})
    assert refused(site, folder, "expired").startswith("🔒")
    assert site.sent[-1].url.path == "/download/file"


@pytest.mark.parametrize("status", [404, 500])
def test_an_error_page_for_the_file(folder, status):
    refused(Buxfer(answers={"/download/file": lambda r: httpx.Response(status, text=HEAD)}), folder, f"HTTP {status}")


@pytest.mark.parametrize("encode", [False, True])
def test_too_large_a_file_is_given_up_on(folder, encode, monkeypatch):
    """Check 6: counted once decompressed too."""
    monkeypatch.setattr(pages.export, "EXPORT_MAX", 1024 * 1024)
    data = (HEAD + row() * 30000).encode()
    headers = {"content-encoding": "gzip"} if encode else {}
    data = gzip.compress(data) if encode else data
    assert not encode or len(data) < 100_000
    refused(Buxfer(answers={"/download/file": lambda r: httpx.Response(200, content=data, headers=headers)}), folder, "over 1 MB")


def test_an_export_that_may_have_been_made_is_safe_to_ask_for_again(folder):
    """Check 10: the POST isn't sent again."""
    def lost(request):
        raise httpx.ReadTimeout("planted")
    for answer, words in ((lost, "safe to ask again"), (lambda r: httpx.Response(503, headers={"retry-after": "300"}), "HTTP 503")):
        site = Buxfer(answers={"/w/transactions/export": answer})
        text = refused(site, folder, words)
        assert "No file was saved" in text and "may or may not" not in text
        assert [r.method for r in site.sent].count("POST") == 1


def test_a_busy_answer_for_the_file(folder):
    site = Buxfer(answers={"/download/file": lambda r: httpx.Response(503, headers={"retry-after": "300"})})
    assert "No file was saved" in refused(site, folder, "HTTP 503")


def test_a_file_that_never_ends(folder, monkeypatch):
    """Check 10."""
    monkeypatch.setattr(pacing, "UPLOAD_LIMIT", 0.05)

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.01)
                yield b"x"
    refused(Buxfer(answers={"/download/file": lambda r: httpx.Response(200, stream=Endless())}), folder, "ReadTimeout")


def test_a_cancelled_save_leaves_no_file(folder):
    """Check 6."""
    class Cancelled:
        def __init__(self, fd, mode):
            self.f = REAL(fd, mode)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.f.close()

        def write(self, data):
            raise asyncio.CancelledError
    REAL = os.fdopen
    with patch.object(files.os, "fdopen", Cancelled), pytest.raises(asyncio.CancelledError):
        files.save(b"x", str(folder / "a.csv"))
    assert list(folder.iterdir()) == []


# --- answers and the log ---

def test_without_a_session():
    text, is_error = call("download_transactions", JAN)
    assert is_error and text.startswith("🔒") and "sign_in" in text


def test_text_from_buxfer_is_marked(folder):
    """Check 12."""
    hostile = [{"id": 11, "name": HOSTILE}, {"id": 12, "name": HOSTILE}]
    cell = HOSTILE.replace('"', '""')
    text, is_error = Buxfer(HEAD + row(account=cell, text=cell), accounts=hostile).download(account_id=["11"])
    assert not is_error, text
    check_marked(text)
    text, is_error = Buxfer(reply={"status": "ERROR", "mesg": HOSTILE}).download()
    assert is_error
    check_marked(text)


def test_the_log_has_ids_and_format_only(folder, log):  # noqa: F811
    """Check 12."""
    Buxfer().download(account_id=["11"])
    Buxfer().download()
    Buxfer("").download()
    first, second = log()
    assert set(first) == {"time", "tool", "format", "ids", "fields", "result"}
    assert (first["tool"], first["ids"], first["format"], first["fields"], first["result"]) == ("download_transactions", ["11"], "csv", [], "ok")
    assert second["ids"] == ["all"]
