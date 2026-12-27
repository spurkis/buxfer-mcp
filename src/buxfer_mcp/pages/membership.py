"""Buxfer's Membership page and invoices (read only). See docs/website-api.md, "Membership"."""
import re
import urllib.parse
from html.parser import HTMLParser

import httpx

from .. import apix, credentials, pacing
from ..formatting import Problem
from ..version import USER_AGENT

INVOICE_MAX = 2 * 1024 * 1024
INVOICE_RE = re.compile(r'class="[^"]*\binvoiceInfoContainer\b')  # an error or sign-in page doesn't have it
PAYMENT_COLUMNS = ("date", "type", "amount", "plan", "period", "method")


async def fetch_invoice(invoice_id):
    """One invoice, as the web page (text) that Buxfer serves. Raises BuxferError for anything else."""
    cookie = credentials.get_session()
    if not cookie:
        raise apix.SessionError(apix.SIGN_IN_MESSAGE)
    path = "/membership/invoice"
    headers = {"cookie": cookie, "user-agent": USER_AGENT, "accept": "text/html"}
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            r = await pacing.read(lambda: client.get(f"{apix.SITE}{path}", params={"id": invoice_id}, headers=headers))
    except httpx.HTTPError as e:
        raise Problem(f"HTTP error ({type(e).__name__}) calling Buxfer {path}") from None
    if r.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise apix.SessionError("Buxfer website session has expired. " + apix.SIGN_IN_MESSAGE)
    if "json" in r.headers.get("content-type", ""):
        try:
            body = r.json()
        except ValueError:
            body = None
        body = body if isinstance(body, dict) else {}
        err = body.get("error")
        raise apix.BuxferError("Buxfer didn't return the invoice",
                          says=body.get("mesg") or (err.get("message") if isinstance(err, dict) else err))
    if r.status_code >= 500:
        raise apix.BuxferError(f"Buxfer didn't return the invoice: {apix.SERVER_PROBLEM} (HTTP {r.status_code}). Try again later")
    if r.status_code != 200 or len(r.content) > INVOICE_MAX or not INVOICE_RE.search(r.text):
        raise apix.BuxferError(f"Buxfer didn't return an invoice (HTTP {r.status_code}). The id may be wrong, the session "
                          "may have expired, or the website may have changed")
    return r.text


class _MembershipParser(HTMLParser):
    """The labelled fields and the payments table of the Membership page. Links' text is left out: it's buttons
    such as Change and Cancel."""
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.fields = []  # [label, value]
        self.rows = []    # [{"cells": [text], "invoice": id}]; the first is the heading
        self.has_table = False
        self._open = []   # (tag, classes) of the elements around the text

    def _inside(self, name, tag=None):
        return any(name in classes and tag in (None, t) for t, classes in self._open)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag not in self.VOID:
            self._open.append((tag, classes))
        if "labelledInputContainer" in classes:
            self.fields.append(["", ""])
        if self._inside("UIMembershipPaymentList"):
            if tag == "table":
                self.has_table = True
            elif tag == "tr":
                self.rows.append({"cells": [], "invoice": ""})
            elif tag in ("td", "th") and self.rows:
                self.rows[-1]["cells"].append("")
            elif tag == "a" and self.rows:
                try:
                    link = urllib.parse.urlsplit(a.get("href") or "")
                except ValueError:
                    return
                if link.path == "/membership/invoice":
                    self.rows[-1]["invoice"] = urllib.parse.parse_qs(link.query).get("id", [""])[0]

    def handle_endtag(self, tag):
        for i in range(len(self._open) - 1, -1, -1):
            if self._open[i][0] == tag:
                del self._open[i:]
                return

    def handle_data(self, data):
        tags = [t for t, _ in self._open]
        text = " ".join(data.split())
        if not text or "a" in tags or "script" in tags or "style" in tags:
            return
        if self._inside("UIMembershipPaymentList"):
            if ("td" in tags or "th" in tags) and self.rows and self.rows[-1]["cells"]:
                cells = self.rows[-1]["cells"]
                cells[-1] = f"{cells[-1]} {text}".strip()
        elif self._inside("labelledInputContainer"):
            field, part = self.fields[-1], 0 if self._inside("inputLabel") else 1
            field[part] = f"{field[part]} {text}".strip()


async def fetch_membership():
    """The person's membership: ({label in lower case: value}, payments). A payment is a dict with the keys in
    PAYMENT_COLUMNS, as text, and invoice, the id in its link ("" without one). payments is None when the page has
    no payments table."""
    body = await apix.site_request("GET", "/settings", {"type": "membership"})
    html = body.get("html") if isinstance(body.get("html"), str) else ""
    p = _MembershipParser()
    p.feed(html)
    fields = {}
    for label, value in p.fields:
        fields.setdefault(label.lower(), value)
    if not fields.get("plan"):
        msg = str(body.get("mesg") or "").strip()
        if apix.asks_to_sign_in(msg):
            raise apix.SessionError("Buxfer refused the website session. " + apix.SIGN_IN_MESSAGE)
        raise apix.BuxferError("Buxfer's Membership page has no plan. The session may have expired, or the website may have "
                          "changed", says=msg)
    changed = apix.BuxferError("Buxfer's list of membership payments isn't as expected; the website may have changed")
    if not p.has_table:
        if "/membership/invoice" in html:
            raise changed
        return fields, None
    heading = [c.lower() for c in p.rows[0]["cells"]] if p.rows else []
    if any(heading.count(c) != 1 for c in PAYMENT_COLUMNS):
        raise changed
    payments = []
    for row in p.rows[1:]:
        if len(row["cells"]) != len(heading):
            raise changed
        payments.append({**{c: row["cells"][heading.index(c)] for c in PAYMENT_COLUMNS}, "invoice": row["invoice"]})
    return fields, payments
