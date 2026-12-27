"""Staging a statement file, and reading the result of its upload. See docs/website-api.md, "Uploading a statement"."""
import re
from html.parser import HTMLParser

import httpx

from .. import apix, credentials, forms, pacing
from ..formatting import Problem, quote

UPLOAD_ID_RE = re.compile(r"finishUpload\s*\((.*?)\)\s*;?", re.S)
# key/value pairs of the options object Buxfer passes to finishUpload({...})
UPLOAD_OPTION_RE = re.compile(r"[\"']?(\w+)[\"']?\s*:\s*(?:[\"']([^\"']*)[\"']|([\w.-]+))")


STATUS_MAX = 300  # a longer text in the status box isn't the short result we expect
STATUS_TAGS = {"b", "strong", "em", "span", "br"}  # the only tags allowed in that box


class _StatusParser(HTMLParser):
    """The text of the first <div class="UIPageStatus success ...">. `bad` when the reply also shows another outcome,
    or the div holds more than text: then it isn't the form seen live, and may take in other page content."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.inside, self.done, self.bad = [], False, False, False

    def handle_starttag(self, tag, attrs):
        classes = set((dict(attrs).get("class") or "").split()) if tag == "div" else set()
        status = "UIPageStatus" in classes
        if status and classes & {"error", "warning"}:
            self.bad = True
        if self.inside:
            if tag not in STATUS_TAGS:
                self.bad = True
            elif tag == "br":
                self.parts.append(" ")
        elif status and "success" in classes and not self.done:
            self.inside = True

    def handle_endtag(self, tag):
        if not self.inside:
            return
        if tag == "div":
            self.inside, self.done = False, True
        elif tag not in STATUS_TAGS:
            self.bad = True

    def handle_data(self, data):
        if self.inside:
            self.parts.append(data)


def status_message(html):
    """The result Buxfer shows in a reply's page content, such as after an upload; "" when it isn't found.
    Never raises: it's read after a write that Buxfer accepted."""
    if not isinstance(html, str):
        return ""
    p = _StatusParser()
    p.feed(html)
    text = " ".join("".join(p.parts).split())
    text = _redact(text, len(text))
    address = "://" in text or "authtoken" in text.lower()
    return text if p.done and not p.bad and not address and len(text) <= STATUS_MAX else ""


def _redact(text, limit=300):
    """Drop anything token-like before quoting Buxfer's reply in an error."""
    return re.sub(r"v\d(?::|%3[Aa])[0-9a-fA-F:%]{16,}", "<token>", text)[:limit]


async def upload_file(file_name, data):
    """Stage a file with Buxfer (POST /w/upload/file). Returns its uploadId. Imports nothing by itself."""
    apix.must_have_checked()
    cookie = credentials.get_session()
    if not cookie:
        raise apix.SessionError(apix.SIGN_IN_MESSAGE)
    prefix = "ui-upload"
    query = {"idPrefix": prefix, "allowMultiple": "false", "shouldAutoSubmit": "false", "inputName": "uploadId"}
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
            r = await pacing.read(lambda: client.get(f"{apix.SITE}/upload/file", params=query, headers=apix.site_headers(cookie)))
            if r.status_code in (301, 302, 303, 307, 308, 401, 403):
                raise apix.SessionError("Buxfer website session has expired. " + apix.SIGN_IN_MESSAGE)
            action, fields = forms.parse_form(r.text)
            if action != "/w/upload/file" or not fields.get("__authToken"):
                raise apix.BuxferError("Buxfer's upload form wasn't as expected; nothing was uploaded")
            fields = {k: v for k, v in fields.items() if k and k != "fileName[]"}
            fields.update({"idPrefix": fields.get("idPrefix") or prefix, "inputName": "uploadId",
                           "shouldAutoSubmit": "false", "allowMultiple": "false"})
            r = await pacing.write(lambda: client.post(
                f"{apix.SITE}/w/upload/file", data=fields,
                files={"fileName[]": (file_name, data, "application/octet-stream")},
                headers={k: v for k, v in apix.site_headers(cookie).items() if k != "x-requested-with"}),
                limit=pacing.UPLOAD_LIMIT)
    except pacing.BusyError as e:
        raise apix.BuxferError(f"{e} The file was at most staged; nothing was imported") from None
    except httpx.HTTPError as e:
        raise Problem(f"HTTP error ({type(e).__name__}) uploading to Buxfer") from None
    if r.status_code in (301, 302, 303, 307, 308, 401, 403):
        raise apix.SessionError("Buxfer website session has expired. " + apix.SIGN_IN_MESSAGE)
    m = UPLOAD_ID_RE.search(r.text)
    # e.g. finishUpload({"uploadId":1161856,"idPrefix":"ui-upload",...}): the id is a bare number
    options = {k: q or b for k, q, b in UPLOAD_OPTION_RE.findall(m.group(1))} if m else {}
    upload_id = options.get("uploadId")
    if not upload_id and m:
        # positional form, e.g. finishUpload('prefix', 'id')
        ids = [i for i in re.findall(r"[\"']([A-Za-z0-9_.:-]{4,})[\"']", m.group(1))
               if i not in (fields["idPrefix"], "uploadId")]
        upload_id = ids[-1] if ids else ""
    if not upload_id:
        raise apix.BuxferError(f"Buxfer didn't confirm the upload (HTTP {r.status_code}); nothing was imported",
                          [f"Buxfer's reply: {quote(_redact(r.text))}"])
    # The website then asks for the staged file's details (FileUploader.finishUpload); do the same
    info = {**{"idPrefix": fields["idPrefix"], "inputName": "uploadId"}, **options, "uploadId": upload_id}
    body = await apix.site_request("GET", "/upload/file/info", info)
    if body.get("status") != "OK" or forms.parse_form(f'<form action="x">{body.get("html") or ""}</form>')[1].get("uploadId") != upload_id:
        raise apix.BuxferError("Buxfer didn't accept the staged file; nothing was imported", says=body.get("mesg"))
    return upload_id
