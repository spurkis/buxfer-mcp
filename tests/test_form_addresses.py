"""Where the server sends a form: only to Buxfer's website, and to the address that belongs to the dialog."""
import asyncio
import re
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from buxfer_mcp import apix, credentials

pytestmark = pytest.mark.usefixtures("write_checked")

BULK = "/w/transaction/bulk/action"
NOT_BUXFER = ["", "w/tag/add", "//example.com/x", "/\\example.com/x", "https://example.com/x", "https://www.buxfer.com/w/tag/add",
              ".example.com/x", "@example.com/x", ":8443/x", "/x\n", None]


def run(coro, action="", reply=None):
    """The outcome of coro, or its error, and the requests sent. action: what every form in Buxfer's answers has."""
    sent = []

    async def send(transport, request):
        sent.append((request.method, str(request.url.copy_with(query=None))))
        html = f'<form action="{action}"><input name="id" value="1"></form>'
        return httpx.Response(200, json=reply or {"status": "OK", "authToken": "tok", "html": html}, request=request)
    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send), \
         patch.object(credentials, "get_session", return_value="made-up=1"):
        try:
            return asyncio.run(coro), sent
        except apix.BuxferError as e:
            return e, sent


@pytest.mark.parametrize("action", NOT_BUXFER)
@pytest.mark.parametrize("post", [apix.post_form, apix.post_form_body])
def test_a_form_is_only_sent_to_buxfer(action, post):
    error, sent = run(post(action, "tok", {"id": "1"}))
    assert isinstance(error, apix.BuxferError) and "nothing was sent" in str(error) and sent == []
    assert not isinstance(error, apix.UnsureError)  # it never left, so it can't have been saved
    assert "example.com" not in str(error)


def test_an_error_names_the_path_without_its_query():
    for reply in ("not data", ["not data"]):
        error, _ = run(apix.post_form("/w/tag/add?__authToken=made-up-value", "tok", {}), reply=reply)
        assert "/w/tag/add" in str(error) and "made-up-value" not in str(error) + str(error.rows)
    with patch.object(apix.pacing, "write", side_effect=httpx.ConnectError("x")):
        error, _ = run(apix.post_form("/w/tag/add?__authToken=made-up-value", "tok", {}))
    assert "/w/tag/add" in str(error) and "made-up-value" not in str(error)


def test_a_page_is_only_asked_from_buxfer():
    for path in NOT_BUXFER:
        error, sent = run(apix._site_request("GET", path))
        assert isinstance(error, apix.BuxferError) and sent == []


@pytest.mark.parametrize("path, expected", apix.FORM_ACTIONS.items())
def test_a_dialogs_form_must_post_to_its_own_address(path, expected):
    get = [("GET", apix.SITE + path)]
    for action in (expected, f"{expected}?__mode=async"):
        form, sent = run(apix.get_form(path), action)
        assert form == ("tok", action, {"id": "1"}) and sent == get
        assert run(apix.post_form(action, "tok", {}))[1] == [("POST", apix.SITE + expected)]
    for action in ("/w/tag/other", f"{expected}/all", *filter(None, NOT_BUXFER)):
        error, sent = run(apix.get_form(path), action)
        assert isinstance(error, apix.BuxferError) and sent == get, action


def test_the_bulk_dialog_must_post_to_its_own_address():
    assert run(apix.post_for_form(BULK, "tok", {}), BULK)[0] == ("tok", BULK, {"id": "1"})
    for action in ("/w/transaction/delete", *filter(None, NOT_BUXFER)):
        error, sent = run(apix.post_for_form(BULK, "tok", {}), action)
        assert isinstance(error, apix.BuxferError) and sent == [("POST", apix.SITE + BULK)], action


def test_every_form_a_tool_opens_has_a_known_address():
    """A new dialog must be added to FORM_ACTIONS, unless its caller checks the address itself."""
    source = "".join(p.read_text(encoding="utf-8") for p in Path(apix.__file__).parent.rglob("*.py"))
    opened = set(re.findall(r'get_form(?:_page)?\(\s*"([^"]+)"', source))
    assert opened - set(apix.FORM_ACTIONS) == {"/transaction/split", "/split/remove", "/upload", "/download", "/reminder/add",
                                               "/reminder/edit", "/reminder/delete", "/budget/delete"}
