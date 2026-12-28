"""Membership tools: the plan and payments, and an invoice saved as a file. All names and numbers are made up."""
import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import time
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from buxfer_mcp import credentials, files, listing, login, pacing, pages, print_pdf, safe_html
from buxfer_mcp.pages import assets
from buxfer_mcp.tools import membership

from support import answering, call, signed_in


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
    def handle(request):
        if sent is not None:
            sent.append(request)
        return answer(request)
    return [answering(handle), signed_in("s=planted-cookie")]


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
    for line in ('Plan: PRO', "Renews on: 2027-01-05", 'Payment method: Credit Card',
                 '901 | 2026-01-05 | Payment | 10.00 ABC | PRO | 2026-01-05 to 2027-01-05 | Credit Card',
                 '- | 2026-02-01 | Refund | 2.50 ABC | - | - | Credit Card'):
        assert line in text.splitlines(), text
    assert "(2 payments and refunds)" in text and "Source: Buxfer website" in text
    assert not any(w in text for w in ("Change", "Cancel", "Update", "gift", "settings"))
    assert [(r.method, r.url.path) for r in sent] == [("GET", "/settings")]


@pytest.mark.parametrize("text, shown", [
    ("PayPal sample@example.com", "PayPal"), ("PayPal (Sam Sample)", "PayPal"), ("Sam Sample VISA ****4242", "Visa"),
    ("Sam Sample", "other (not shown)"), ("", "-")])
def test_only_a_known_type_of_payment_method_is_shown(text, shown):
    answer, _ = show(page(row(method=text), method=text))
    assert f"Payment method: {shown}" in answer.splitlines() and f"| {shown}\n" in answer
    assert not any(w in answer for w in ("4242", "Sam", "example.com"))


def test_a_date_without_its_year_is_shown_as_it_came():
    text, _ = show(page(row(date="5 Jan"), renews="5 Jan"))
    assert 'Renews on: "5 Jan"' in text and '901 | "5 Jan" |' in text


def test_a_plan_without_payments():
    text, is_error = show(page(plan="FREE", renews="", method="", table=False))
    assert not is_error and "Plan: FREE" in text and "Renews on: not shown" in text
    assert "shows no payments table" in text and "0 payments" not in text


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
    assert [p.name for p in tmp_path.iterdir()] == ["Mine.html"]
    assert "Sample Person" in (tmp_path / "Mine.html").read_text("utf-8")


def test_html_can_be_asked_for(tmp_path):
    text, _ = download(save_to=str(tmp_path / "a.html"))
    assert "Sample Person" in (tmp_path / "a.html").read_text("utf-8") and "no browser" not in text


def test_a_saved_page_runs_and_loads_nothing_and_has_no_token(tmp_path):
    bad = ('<script>planted</script><form action="/planted"><input type="hidden" name="authToken" value="planted">'
           '<textarea>planted</textarea><p>Zo\u00eb &lt;b&gt;</p></form><div onclick="planted" class="a">x</div><!-- planted -->'
           '<a href="https://example.com/planted">Site</a><img src="https://example.com/planted.png">'
           '<link rel="stylesheet" href="/planted.css"><meta http-equiv="refresh" content="0;url=/planted">'
           '<object data="/planted">planted</object><style>.a{color:red}</style>')
    html = INVOICE.replace("</body>", bad + "</body>")
    download(lambda r: httpx.Response(200, html=html), save_to=str(tmp_path / "a.html"))
    saved = (tmp_path / "a.html").read_text("utf-8")
    assert "planted" not in saved and "<form" not in saved and "href" not in saved and "refresh" not in saved
    assert '<meta charset="utf-8">' in saved and "default-src 'none'" in saved
    assert "<p>Zo\u00eb &lt;b&gt;</p>" in saved and '<div class="a">x</div>' in saved and ".a{color:red}" in saved and "Site" in saved


@pytest.mark.parametrize("tag", ["button", "object", "select", "title", "style", "script", "textarea", "script/"])
def test_a_page_that_would_lose_text_is_not_saved(tag, tmp_path):
    html = INVOICE.replace("</body>", f"<{tag}>x<p>TOTAL</p></body>")
    text, is_error = download(lambda r: httpx.Response(200, html=html), save_to=str(tmp_path))
    assert is_error and "Nothing was saved" in text and not list(tmp_path.iterdir())


def test_styles_keep_their_media_and_dropped_tags_their_text():
    saved = safe_html.safe_page('<style media="print">.no{display:none}</style><style>.a{color:red}</style>'
                                '<script src="x"/>planted</script><svg/><p>TOTAL</p>', "T")
    assert '<style media="print">.no{display:none}</style><style>.a{color:red}</style></head>' in saved
    assert "planted" not in saved and "<body><p>TOTAL</p></body>" in saved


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
    httpx.Response(200, html=INVOICE + " " * pages.membership.INVOICE_MAX)])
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


# === the invoice's look ===

CDN = "https://dm19v66mgwhwp.cloudfront.net"
PNG = b"\x89PNG\r\n\x1a\nsample"
CSS = (""".pageBody .logo { background-image: url(/media/logo.png) } .pageBody { font-family: "Lato", Arial } /* url(/media/comment.png) */
@media only screen and (min-resolution: 1.3dppx) { .pageBody .logo { background-image: url("/media/logo@2x.png"); } }
.elsewhere { background: url(/media/elsewhere.png) } input[type=text] { background: url('/media/input.png') }""")
STYLED = ('<html><head><link rel="stylesheet" href="' + CDN + '/css-1/invoice.css"><link rel="icon" href="/media/icon.png"></head>'
          '<body class="pageBody" onload="x"><div class="invoiceInfoContainer">INVOICE</div><div class="logo"></div></body></html>')


def styled(css=CSS, image=lambda r: httpx.Response(200, content=PNG), page=STYLED):
    def answer(r):
        if r.url.path == "/membership/invoice":
            return httpx.Response(200, html=page)
        return httpx.Response(200, text=css) if r.url.path.endswith(".css") else image(r)
    return answer


def test_the_styles_logo_and_font_are_built_in(tmp_path):
    sent = []
    text, is_error = download(styled(), sent, save_to=str(tmp_path / "a.html"))
    saved = (tmp_path / "a.html").read_text("utf-8")
    assert not is_error and "couldn't be loaded" not in text
    assert [str(r.url) for r in sent[1:]] == [f"{CDN}/css-1/invoice.css", f"{CDN}/media/logo.png", f"{CDN}/media/logo@2x.png"]
    assert saved.count(assets.data_uri("image/png", PNG)) == 2 and saved.count("data:font/woff2;base64,") == 4
    assert '<body class="pageBody">' in saved and "/media/" not in saved and "https:" not in saved


def test_the_session_goes_only_to_buxfers_page(tmp_path):
    sent = []
    download(styled(page=STYLED + '<img src="/media/a.png">'), sent, save_to=str(tmp_path))
    assert "planted-cookie" in sent[0].headers["cookie"] and len(sent) == 5
    assert not any("cookie" in r.headers or "referer" in r.headers or "901" in str(r.url) for r in sent[1:])


@pytest.mark.parametrize("address", [
    "http://dm19v66mgwhwp.cloudfront.net/a.css", "https://example.com/a.css", "https://localhost/a.css", "//127.0.0.1/a.css",
    "https://dm19v66mgwhwp.cloudfront.net:8443/a.css", "https://x@dm19v66mgwhwp.cloudfront.net/a.css",
    "https://dm19v66mgwhwp.cloudfront.net.example.com/a.css", "file:///a.css", "https://[/a.css"])
def test_no_other_host_is_asked(address, tmp_path):
    sent = []
    text, is_error = download(styled(page=INVOICE + f'<link rel="stylesheet" href="{address}">'), sent, save_to=str(tmp_path))
    assert not is_error and len(sent) == 1
    assert "1 of the page's style or image files couldn't be loaded" in text and text.count("Not loaded:") == 1


def refuse(_request):
    raise httpx.ConnectError("planted")


@pytest.mark.parametrize("image", [
    lambda r: httpx.Response(404), lambda r: httpx.Response(302, headers={"location": "https://example.com/"}),
    lambda r: httpx.Response(200, html="<p>Sorry</p>"), lambda r: httpx.Response(200, content=b""), refuse,
    lambda r: httpx.Response(200, content=PNG + b"x" * assets.MAX_BYTES)])
def test_a_missing_logo_is_a_warning_and_the_invoice_is_saved(image, tmp_path):
    text, is_error = download(styled(image=image), save_to=str(tmp_path / "a.html"))
    saved = (tmp_path / "a.html").read_text("utf-8")
    assert not is_error and "2 of the page's style or image files couldn't be loaded" in text
    assert f'Not loaded: "{CDN[8:]}/media/logo.png"' in text and "planted" not in text
    assert "INVOICE" in saved and "background-image: none" in saved


@pytest.mark.parametrize("css, kept", [("<p>Sorry</p>", False), ("", False), ("@import 'more.css'; .logo { color: red }", True)])
def test_a_stylesheet_that_is_not_whole_is_a_warning(css, kept, tmp_path):
    text, is_error = download(styled(css), save_to=str(tmp_path / "a.html"))
    assert not is_error and "1 of the page's style or image files couldn't be loaded" in text
    assert ("color: red" in (tmp_path / "a.html").read_text("utf-8")) == kept


@pytest.mark.parametrize("status", [429, 503])
def test_a_busy_file_host_is_asked_once_and_does_not_pause_buxfer(status, tmp_path):
    sent = []
    busy = styled(image=lambda r: httpx.Response(status, headers={"retry-after": "600"}))
    text, is_error = download(busy, sent, save_to=str(tmp_path))
    assert not is_error and "couldn't be loaded" in text and len(sent) == 4
    assert pacing.gate._pause_until < 0 and not download(busy, save_to=str(tmp_path))[1]


def test_a_hanging_file_host_is_given_up_on(tmp_path):
    sent = []
    async def hang(_request):
        await asyncio.sleep(60)
    page = STYLED + "".join(f'<img src="{CDN}/{i}.png">' for i in range(5))
    start = time.monotonic()
    with patch.object(assets, "TOTAL_TIMEOUT", 0.5):
        text, is_error = download(styled(image=hang, page=page), sent, save_to=str(tmp_path))
    assert time.monotonic() - start < 10 and len(sent) <= 4
    assert not is_error and "7 of the page's style or image files" in text


@pytest.mark.parametrize("address", ["https://u:planted@example.com/t.gif?email=planted#planted", "data:planted", "planted:x"])
def test_only_a_missing_files_host_and_path_are_shown(address, tmp_path):
    text, _ = download(styled(page=INVOICE + f'<img src="{address}">'), save_to=str(tmp_path))
    assert "1 of the page's" in text and "Not loaded:" in text
    assert text.count("planted") == (1 if address == "planted:x" else 0)  # a scheme is only a word


@pytest.mark.parametrize("page, css", [
    (STYLED + "<style>.logo { background: url(/media/x.png) }</style>", ""),
    (STYLED + """<p style="background: url('/media/x.png')">a</p>""", ""),
    (STYLED, '.logo { background: image-set("/media/x.png" type("image/png") 1x) }'),
    (STYLED, 'DIV.logo { background: url("/media/x.png") }'), (STYLED, 'div { background: url("/media/x.png?a=(1) b") }')])
def test_an_image_in_an_unusual_place_is_a_warning_too(page, css, tmp_path):
    missing = lambda r: httpx.Response(404 if r.url.path == "/media/x.png" else 200, content=PNG)
    text, is_error = download(styled(CSS + css, missing, page), save_to=str(tmp_path))
    assert not is_error and "1 of the page's" in text and text.count("Not loaded:") == 1 and "/media/x.png" in text


def test_styles_that_the_page_does_not_use_are_no_warning(tmp_path):
    page = STYLED + '<style>.elsewhere { background: url(/media/x.png) }</style><p style="background: url(data:image/png,x)">a</p>'
    text, _ = download(styled(CSS + "@media (width <= 600px) { p { color: red } }", page=page), save_to=str(tmp_path))
    assert "couldn't be loaded" not in text


def test_an_image_that_did_not_load_leaves_its_words():
    assert "<body>a &lt;b&gt;</body>" in safe_html.safe_page('<img src="/x.png" alt="a &lt;b&gt;">', "T")


def test_only_so_many_files_are_fetched(tmp_path):
    sent = []
    page = STYLED + "".join(f'<img src="/media/{i}.png">' for i in range(20))
    text, _ = download(styled(page=page), sent, save_to=str(tmp_path))
    assert len(sent) == 1 + assets.MAX_FILES and text.count("Not loaded:") == membership.MAX_MISSING


def test_the_printed_invoice_has_its_font_and_logo(tmp_path):
    """With a real browser, where there is one."""
    pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
    css = CSS.replace(".logo {", ".logo { width: 48px; height: 48px;")
    text, is_error = call("download_membership_invoice", {"invoice_id": "901", "save_to": str(tmp_path)},
                          site(styled(css, lambda r: httpx.Response(200, content=pixel))))
    if "no browser" in text:
        pytest.skip("no browser here")
    pdf = (tmp_path / "buxfer-invoice-901.pdf").read_bytes()
    assert not is_error and b"+Lato-Regular" in pdf and b"/Subtype /Image" in pdf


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


@pytest.mark.parametrize("tag, prints", [
    ('<link rel="stylesheet" href="URL"><img src="URL"><iframe src="URL"></iframe>', True),
    ('<object data="URL"></object>', True), ('<embed src="URL">', True),
    ('<script>fetch("URL"); while (true) {}</script>', True),
    ('<meta http-equiv="refresh" content="0;url=URL">', False)])  # leaving the page may stop the printing
def test_printing_opens_no_connection(tag, prints):
    """With a real browser, where there is one. The page goes in as it is, without safe_html's cleaning."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(0.3)
        html = "<p>Sample</p>" + tag.replace("URL", f"http://127.0.0.1:{server.getsockname()[1]}/x")
        r = subprocess.run([sys.executable, membership.PRINT_SCRIPT], input=html.encode(), capture_output=True, timeout=90)
        if r.returncode == print_pdf.NO_BROWSER:
            pytest.skip("no browser here")
        if prints:
            assert r.returncode == 0 and r.stdout.startswith(b"%PDF-") and not r.stderr
        with pytest.raises(TimeoutError):  # a connection made earlier would be waiting
            server.accept()
