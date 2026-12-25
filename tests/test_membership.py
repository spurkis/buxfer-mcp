"""Membership tools: the plan and payments, and an invoice saved as a file. All names and numbers are made up."""
import asyncio
import json
import os
import subprocess
import sys
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from buxfer_mcp import apix, credentials, files, listing, login, print_pdf
from buxfer_mcp.tools import membership

from test_hardening import call

HEADING = "".join(f"<th>{c}</th>" for c in ("Date", "Type", "Amount", "Plan", "Period", "Method", ""))
INVOICE = ('<html><head><title>Invoice</title></head><body><div class="invoiceInfoContainer"><div>INVOICE</div></div>'
           '<div class="memberInfoContainer">BILL TO<div>Sample Person</div><div>sample@example.com</div></div></body></html>')


def row(date="5 Jan 2026", kind="Payment", amount="10.00", plan="PRO", period="5 Jan 2026 - 5 Jan 2027",
        method="Credit Card", invoice="901", currency="ABC"):
    link = f'<a target="_blank" href="/membership/invoice?id={invoice}">Invoice</a>' if invoice else ""
    cells = [date, kind, '<div class="UIAmount amountType-none"><span class="currencyContainer position-prefix">'
             f'{currency}</span> {amount}</div>', plan, period, method, link]
    return "<tr>" + "".join(f'<td class="column{i}">{c}</td>' for i, c in enumerate(cells, 1)) + "</tr>"


def page(*rows, plan="PRO", renews="5 Jan 2027", method="Credit Card", heading=HEADING, table=True):
    listed = f'<table class="UIGrid UIItemList"><tr class="tableHeaderRow">{heading}</tr>{"".join(rows)}</table>'
    return (
        '<div class="pageSectionCard"><div class="bold">MEMBERSHIP</div>'
        '<div class="labelledInputContainer"><div class="inputLabel">PLAN</div><div class="UIResponsiveList"><div>'
        f'<div class="bigRMargin">{plan}</div><a href="/membership/payment?ref=x&amp;plan=y">Change</a>'
        '<a href="/membership/cancel/confirm">Cancel</a></div></div></div>'
        f'<div class="labelledInputContainer"><div class="inputLabel">RENEWS ON</div>{renews}</div>'
        f'<div class="labelledInputContainer"><div class="inputLabel">PAYMENT METHOD</div><div>{method}<br>'
        '<a href="/membership/payment/update">Update</a></div></div></div>'
        '<div class="pageSectionCard"><a href="/membership/gift/send">Send a gift</a></div>'
        '<div class="pageSectionCard">'
        + (f'<div class="UIMembershipPaymentList"><a href="/invoice/settings">Invoice settings</a>{listed}</div>' if table else "")
        + "</div>")


REFUND = row(date="1 Feb 2026", kind="Refund", amount="2.50", plan="", period="", invoice="")


def site(answer, sent=None):
    """Patches for a signed-in server whose Buxfer answers each request with answer(request)."""
    async def send(_transport, request):
        if sent is not None:
            sent.append(request)
        r = answer(request)
        r.request = request
        return r
    return [patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
            patch.object(credentials, "get_session", return_value="s=planted-cookie")]


def show(html, sent=None, **args):
    return call("list_membership_payments", args, site(lambda r: httpx.Response(200, json={"html": html}), sent))


def download(answer=None, sent=None, pdf=b"%PDF-1.4 x", **args):
    answer = answer or (lambda r: httpx.Response(200, html=INVOICE))
    return call("download_membership_invoice", {"invoice_id": "901", **args},
                site(answer, sent) + [patch.object(membership, "to_pdf", AsyncMock(return_value=pdf))])


# === list_membership_payments ===

def test_plan_and_payments():
    sent = []
    text, is_error = show(page(row(), REFUND), sent)
    assert not is_error
    for line in ('Plan: PRO', "Renews on: 2027-01-05", 'Payment method: "Credit Card"',
                 '901 | 2026-01-05 | Payment | 10.00 ABC | PRO | 2026-01-05 to 2027-01-05 | "Credit Card"',
                 '- | 2026-02-01 | Refund | 2.50 ABC | - | - | "Credit Card"'):
        assert line in text.splitlines(), text
    assert "(2 payments and refunds)" in text and "Source: Buxfer website" in text
    assert not any(w in text for w in ("Change", "Cancel", "Update", "gift", "settings"))
    assert [(r.method, r.url.path) for r in sent] == [("GET", "/settings")]


def test_only_the_type_of_a_payment_method_is_shown():
    text, _ = show(page(row(method="Visa ****4242"), method="PayPal sample@example.com"))
    assert 'Payment method: "PayPal"' in text and '| "Visa"' in text
    assert "4242" not in text and "example.com" not in text


def test_a_date_without_its_year_is_shown_as_it_came():
    text, _ = show(page(row(date="5 Jan"), renews="5 Jan"))
    assert 'Renews on: "5 Jan"' in text and '901 | "5 Jan" |' in text


def test_a_plan_without_payments():
    text, is_error = show(page(plan="FREE", renews="", method="", table=False))
    assert not is_error and "Plan: FREE" in text and "Renews on: not shown" in text and "(0 payments" in text


@pytest.mark.parametrize("html", [
    "", "<p>Sorry, an error was encountered</p>", page(row(), plan=""), page(row(), heading="<th>Date</th>"),
    page(row() + "<tr><td>1</td></tr>"), page(row(), table=False) + '<a href="/membership/invoice?id=1">Invoice</a>'])
def test_a_page_that_changed_is_an_error_not_an_empty_list(html):
    text, is_error = show(html)
    assert is_error and "may have changed" in text


def test_a_long_list_is_cut_and_goes_on():
    html = page(*[row(invoice=str(i)) for i in range(1, 6)])
    with patch.object(listing, "MAX_ANSWER", listing.RESERVED + 200):
        first, _ = show(html)
        assert "ask again with start=3" in first and "\n2 | " in first and "\n3 | " not in first
        assert "\n3 | " in show(html, start=3)[0]
    assert show(html, start=0)[1]


@pytest.mark.parametrize("name, args", [("list_membership_payments", {}), ("download_membership_invoice", {"invoice_id": "1"})])
def test_needs_the_website_session(name, args, tmp_path):
    args = {**args, "save_to": str(tmp_path)} if "invoice_id" in args else args
    text, is_error = call(name, args, [patch.object(credentials, "get_token", return_value="t")])
    assert is_error and text.startswith("🔒") and "sign_in" in text
    text, is_error = call(name, args, site(lambda r: httpx.Response(302, headers={"location": "/login"})))
    assert is_error and text.startswith("🔒") and "expired" in text


# === download_membership_invoice ===

def test_saves_a_pdf_and_says_only_where(tmp_path):
    sent = []
    text, is_error = download(sent=sent, save_to=str(tmp_path))
    saved = tmp_path / "buxfer-invoice-901.pdf"
    assert not is_error and saved.read_bytes() == b"%PDF-1.4 x"
    assert json.dumps(os.path.realpath(saved)) in text and "as PDF" in text
    assert "Sample Person" not in text and "example.com" not in text
    assert [(r.method, r.url.path, dict(r.url.params)) for r in sent] == [("GET", "/membership/invoice", {"id": "901"})]


def test_a_second_download_keeps_the_first(tmp_path):
    download(save_to=str(tmp_path))
    assert "buxfer-invoice-901 (2).pdf" in download(save_to=str(tmp_path), pdf=b"%PDF-2")[0]
    assert (tmp_path / "buxfer-invoice-901.pdf").read_bytes() == b"%PDF-1.4 x"


def test_without_a_browser_it_saves_the_web_page_and_says_so(tmp_path):
    text, is_error = download(save_to=str(tmp_path / "Mine.pdf"), pdf=None)
    assert not is_error and "no browser" in text and "as HTML" in text
    assert [p.name for p in tmp_path.iterdir()] == ["Mine.html"] and (tmp_path / "Mine.html").read_text() == INVOICE


def test_html_can_be_asked_for(tmp_path):
    text, _ = download(save_to=str(tmp_path / "a.html"))
    assert (tmp_path / "a.html").read_text() == INVOICE and "no browser" not in text


@pytest.mark.parametrize("args", [{"save_to": "relative"}, {"save_to": "//server/share"}, {"save_to": "/tmp/a.sh"},
                                  {"invoice_id": "1&x=2"}, {"invoice_id": "../1"}, {"invoice_id": ""}])
def test_a_bad_argument_sends_nothing(args, tmp_path):
    sent = []
    assert download(sent=sent, **{"save_to": str(tmp_path), **args})[1]
    assert not sent and not list(tmp_path.iterdir())


@pytest.mark.parametrize("reply", [
    httpx.Response(200, html="<p>Sorry, no such invoice</p>"), httpx.Response(404, html=INVOICE),
    httpx.Response(200, html='<form action="/login"><input type="password"></form>'), httpx.Response(200, html=""),
    httpx.Response(200, json={"status": "ERROR", "mesg": "No"}), httpx.Response(200, json=[]),
    httpx.Response(200, html=INVOICE + " " * apix.INVOICE_MAX)])
def test_anything_but_an_invoice_saves_nothing(reply, tmp_path):
    text, is_error = download(lambda r: reply, save_to=str(tmp_path))
    assert is_error and "didn't return" in text and not list(tmp_path.iterdir())


def test_it_is_logged_without_the_path(tmp_path, monkeypatch):
    log = tmp_path / "log"
    monkeypatch.setenv("BUXFER_AUDIT_LOG", str(log))
    download(save_to=str(tmp_path / "Private name.pdf"))
    with patch.object(files.os, "open", side_effect=PermissionError):
        assert download(save_to=str(tmp_path))[1]
    text = next(log.iterdir()).read_text()
    line = json.loads(text.splitlines()[0])
    assert (line["tool"], line["ids"], line["format"], line["result"]) == ("download_membership_invoice", ["901"], "pdf", "ok")
    assert "Private name" not in text


# === printing ===

def fake_script(tmp_path, body):
    script = tmp_path / "fake_print.py"
    script.write_text("import os, sys, time\n" + body)
    return patch.object(membership, "PRINT_SCRIPT", str(script))


def test_the_printer_gets_the_page_and_no_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("BUXFER_SESSION_COOKIE", "planted")
    body = "sys.stdout.write('%PDF-' + sys.stdin.read() + str([k for k in os.environ if k.startswith('BUXFER_')]))"
    with fake_script(tmp_path, body):
        assert asyncio.run(membership.to_pdf("page")) == b"%PDF-page[]"


@pytest.mark.parametrize("body", ["sys.exit(4)", "print('not a PDF')", "time.sleep(30)"])
def test_a_failed_print_is_an_error(tmp_path, body):
    with fake_script(tmp_path, body), patch.object(membership, "PRINT_TIMEOUT", 1), \
         pytest.raises(ValueError, match="Nothing was saved"):
        asyncio.run(membership.to_pdf("page"))


def test_no_browser_is_not_an_error(tmp_path):
    with fake_script(tmp_path, f"sys.exit({print_pdf.NO_BROWSER})"):
        assert asyncio.run(membership.to_pdf("page")) is None
    with patch.object(login, "launch", side_effect=RuntimeError):
        assert print_pdf.print_page(None, "page") is None


def test_the_page_is_printed_without_scripts_or_network():
    """With a real browser, where there is one."""
    html = '<p>Sample</p><img src="http://127.0.0.1:9/x.png"><script>while (true) {}</script>'
    r = subprocess.run([sys.executable, membership.PRINT_SCRIPT], input=html.encode(), capture_output=True, timeout=90)
    if r.returncode == print_pdf.NO_BROWSER:
        pytest.skip("no browser here")
    assert r.returncode == 0 and r.stdout.startswith(b"%PDF-") and not r.stderr
