"""Buxfer's export of transactions to a file. See docs/website-api.md, "Downloading transactions"."""
import urllib.parse

import httpx

from .. import apix, credentials, forms, pacing
from ..formatting import Problem, explain
from ..version import USER_AGENT

EXPORT_MAX = 50 * 1024 * 1024
EXPORT_FIELDS = ("accountId", "startDate", "endDate", "format", "downloadType")
NOT_SAVED = "No file was saved."


async def _read_capped(stream, most):
    """(response, body) of a client.stream(). Stops once the body, decompressed, passes most bytes."""
    async with stream as r:
        data = bytearray()
        if r.status_code == 200:
            async for chunk in r.aiter_bytes():
                data += chunk
                if len(data) > most:
                    raise apix.BuxferError(f"The file is over {most // (1024 * 1024)} MB. {NOT_SAVED} Ask for a shorter period")
        r.body = bytes(data)
        return r


async def export_transactions(account_ids, start, end, kind):
    """The file Buxfer's Download dialog makes, as bytes. start and end: YYYY-MM-DD. The file's link can hold a path
    on Buxfer's server, so it goes in no answer, log or error."""
    accounts = ",".join(account_ids)
    wanted = {"accountId": accounts, "startDate": start, "endDate": end}
    token, action, fields, html = await apix.get_form_page("/download", wanted)
    formats = [value for value, _ in forms.parse_form_options(html).get("format", [])]
    if action != "/w/transactions/export" or any(f not in fields for f in EXPORT_FIELDS) or kind not in formats:
        raise apix.BuxferError(f"Buxfer's download form wasn't as expected, so the website may have changed. {NOT_SAVED}")
    # The form starts on a real account when it isn't given one, and might start on a tag
    fields = {k: v for k, v in fields.items() if k and k != "__authToken"}
    fields.update({**wanted, "format": kind, "downloadType": "transactions", "tags": "-1"})
    try:
        body = await apix.site_request("POST", action, data={**fields, "__authToken": token}, reads=True)
    except pacing.BusyError as e:
        raise apix.BuxferError(f"{e} {NOT_SAVED}") from None
    except apix.SessionError:
        raise
    except ValueError as e:
        text, rows = explain(e)
        raise apix.BuxferError(f"{text.rstrip('.')}. {NOT_SAVED} An export changes nothing in Buxfer, so it's safe to ask "
                          "again", rows) from None
    if body.get("status") != "OK":
        raise apix.BuxferError(f"Buxfer couldn't make the file. {NOT_SAVED}", says=body.get("mesg"))
    return await _fetch_export(body.get("redirectUrl"))


async def _fetch_export(link):
    try:
        url = httpx.URL(urllib.parse.urljoin(apix.SITE, link if isinstance(link, str) else ""))
        parts = urllib.parse.urlsplit(str(url))
        ours = (parts.scheme, parts.netloc, parts.path) == ("https", "www.buxfer.com", "/download/file")
    except (ValueError, httpx.InvalidURL):
        ours = False
    if not ours:  # the session goes nowhere else
        raise apix.BuxferError(f"Buxfer's link to the file wasn't as expected, so the website may have changed. {NOT_SAVED}")
    cookie = credentials.get_session()
    if not cookie:
        raise apix.SessionError(apix.SIGN_IN_MESSAGE)
    headers = {"cookie": cookie, "user-agent": USER_AGENT}
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            r = await pacing.read(lambda: _read_capped(client.stream("GET", url, headers=headers), EXPORT_MAX),
                                  limit=pacing.UPLOAD_LIMIT)
    except httpx.HTTPError as e:
        raise Problem(f"HTTP error ({type(e).__name__}) fetching the file from Buxfer. {NOT_SAVED}") from None
    except pacing.BusyError as e:
        raise apix.BuxferError(f"{e} {NOT_SAVED}") from None
    if r.status_code in (301, 302, 303, 307, 308, 401, 403):  # to the sign-in page, though its type says CSV
        raise apix.SessionError(f"Buxfer website session has expired. {NOT_SAVED} " + apix.SIGN_IN_MESSAGE)
    if r.status_code != 200:
        raise apix.BuxferError(f"Buxfer didn't return the file (HTTP {r.status_code}). {NOT_SAVED}")
    return r.body
