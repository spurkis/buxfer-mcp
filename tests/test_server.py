"""Tests for server. Run with: python -m pytest tests/ -v

Some of these tests come from upstream (brianliston/buxfer). The MIT License in LICENSE doesn't cover this file: see
"License" in README.md.
"""
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from buxfer_mcp import apix, server, credentials, formatting, public_api, tools

from support import CALLS, WRITE_TOOLS, answering, call, run, signed_in, txn
from test_website_bulk_split import split_form

pytestmark = pytest.mark.usefixtures("allow_writes", "api_token")


# === fmt_amount ===

@pytest.mark.parametrize("amount, shown", [(1234.5, "1,234.50"), ("1234.5", "1,234.50"), ("N/A", '"N/A"'), (None, "N/A")])
def test_fmt_amount(amount, shown):
    assert formatting.fmt_amount(amount) == shown


# === token never leaks via HTTP errors ===

def _mock_client_raising(exc):
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.get.side_effect = exc
    client.post.side_effect = exc
    return client


def test_http_status_error_scrubs_token():
    token = "secret-token-value"
    url = f"https://www.buxfer.com/api/accounts?token={token}"
    request = httpx.Request("GET", url)
    response = httpx.Response(401, request=request)
    exc = httpx.HTTPStatusError("Client error '401' for url " + url, request=request, response=response)

    with patch.object(credentials, "get_token", return_value=token), \
         patch("httpx.AsyncClient", return_value=_mock_client_raising(exc)):
        with pytest.raises(ValueError) as ei:
            run(public_api.make_buxfer_request("GET", "accounts"))
    assert token not in str(ei.value)
    assert "401" in str(ei.value)


def test_connect_error_scrubs_token():
    token = "secret-token-value"
    exc = httpx.ConnectError(f"failed to connect https://www.buxfer.com/api/accounts?token={token}")

    with patch.object(credentials, "get_token", return_value=token), \
         patch("httpx.AsyncClient", return_value=_mock_client_raising(exc)):
        with pytest.raises(ValueError) as ei:
            run(public_api.make_buxfer_request("GET", "accounts"))
    assert token not in str(ei.value)


def test_missing_token_raises():
    with patch.object(credentials, "get_token", return_value=""):
        with pytest.raises(ValueError):
            run(public_api.make_buxfer_request("GET", "accounts"))


@pytest.mark.parametrize("method", ["POST", "post", "PUT", "DELETE"])
def test_the_public_api_only_reads(method):
    with patch.object(credentials, "get_token", return_value="t"), patch("httpx.AsyncClient") as client:
        with pytest.raises(ValueError, match="only used to read"):
            run(public_api.make_buxfer_request(method, "transaction_add"))
    assert not client.called


# === tool names (snake_case verb + noun; see CLAUDE.md) ===

def test_tool_names():
    """A new tool goes in CALLS, where the tests that run every tool find it."""
    assert {t.name for t in run(server.mcp.list_tools())} == set(CALLS)


@pytest.mark.parametrize("name", WRITE_TOOLS)
def test_no_tool_writes_while_writes_are_off(monkeypatch, name):
    monkeypatch.delenv("BUXFER_WRITES")
    sent = []
    text, is_error = call(name, CALLS[name], [signed_in(), answering(only_7(sent))])
    assert is_error and text.startswith("🔒") and "writes are off" in text and "POST" not in sent, text


def only_7(sent, wrong_form=""):
    """A Buxfer where everything has the id 7. sent: gets the method of each request. wrong_form: the path of a form that
    is for another record."""
    halves = [("3:-", "5", "One", "", "71"), ("3:-", "5", "Two", "", "72")]

    def handle(request):
        path = request.url.path
        sent.append(request.method)
        if path.startswith("/apix/"):
            return httpx.Response(200, json={**txn(7, account=7), "items": [{"id": 7, "name": "Sample", "description": "Sample"}]})
        i = 8 if path == wrong_form else 7
        fields = "".join(f'<input name="{f}" value="{v}">' for f, v in {**split_form(i, halves), "id": i, "parentTid": i}.items())
        action = apix.FORM_ACTIONS.get(path, f"/w{path}")
        return httpx.Response(200, json={"status": "OK", "authToken": "t", "html": f'<form action="{action}">{fields}</form>'})
    return handle


@pytest.mark.parametrize("name, args, form", [
    ("save_transaction", {}, "/transaction/edit"), ("split_transaction", {}, "/transaction/split"),
    ("unsplit_transaction", {}, "/transaction/split"), ("unsplit_transaction", {}, "/split/remove"),
    ("save_tag", {"tag_id": "7", "new_name": "New"}, "/tag/edit"), ("delete_tags", {}, "/tag/delete"),
    ("save_rule", {"rule_id": "7"}, "/rule/edit"), ("delete_rules", {}, "/rule/delete")])
def test_a_form_for_another_record_is_not_sent(name, args, form):
    sent = []
    text, is_error = call(name, {**CALLS[name], **args}, [signed_in(), answering(only_7(sent, form))])
    assert is_error and ("is for a different" in text or "isn't for" in text) and "POST" not in sent, text


@pytest.mark.parametrize("name, args", [("delete_tags", "tags"), ("delete_rules", "rule_ids")])
def test_a_delete_takes_at_most_fifty(name, args):
    sent = []
    for n, refused in ((50, False), (51, True)):
        text, is_error = call(name, {args: [str(i) for i in range(1, n + 1)]}, [signed_in(), answering(only_7(sent))])
        assert is_error and ("At most 50" in text) == refused == (not sent), text
        sent.clear()


def test_every_tool_has_hints():
    """Reads say readOnlyHint; Buxfer writes say destructiveHint, so the app asks before each one."""
    for t in run(server.mcp.list_tools()):
        a = t.annotations
        assert a is not None, t.name
        if t.name in ("save_transaction", "delete_transactions", "edit_transactions", "split_transaction", "unsplit_transaction", "upload_statement",
                      "save_tag", "delete_tags", "save_rule", "delete_rules", "save_repeat", "delete_repeat", "save_budget", "delete_budget", "sync_accounts"):
            assert a.read_only_hint is False and a.destructive_hint is True, t.name
        elif t.name in ("sign_in", "download_membership_invoice", "download_transactions"):
            assert a.read_only_hint is False and a.destructive_hint is False
        else:
            assert a.read_only_hint is True, t.name
        assert t.title, t.name


def test_server_identifies_itself():
    m = server.mcp
    assert m.title == "Buxfer" and m.website_url.endswith("/buxfer-mcp") and m.version
    assert [i.mime_type for i in m.icons] == ["image/svg+xml", "image/png"]
    assert all(i.src.startswith(f"data:{i.mime_type};base64,") for i in m.icons)


# === list_accounts ===

def test_tx_accounts_string_balance():
    mock_result = {"response": {"accounts": [
        {"id": 1, "name": "Checking", "bank": "Bank", "balance": "100.25"},
        {"id": 2, "name": "Savings", "bank": "Bank", "balance": 50},
    ]}}
    with patch.object(public_api, "make_buxfer_request", AsyncMock(return_value=mock_result)):
        out = run(tools.accounts.list_accounts())
    assert "Balance: 100.25" in out
    assert "$" not in out
    assert "Total" not in out  # balances may be in different currencies


# === list_transactions ===

def test_tx_transactions_single_page():
    mock_result = {"response": {"numTransactions": 1, "transactions": [
        {"id": 1, "description": "Coffee", "amount": 4.5, "type": "expense",
         "date": "2026-06-10", "accountName": "Cash"},
    ]}}
    with patch.object(public_api, "make_buxfer_request", AsyncMock(return_value=mock_result)):
        out = run(tools.transactions.list_transactions())
    assert '1 | 2026-06-10 | expense | -4.50 | "Cash" | N/A | - | "Coffee"\n' in out


def test_tx_transactions_untagged_filter():
    mock_result = {"response": {"numTransactions": 2, "transactions": [
        {"id": 1, "description": "Tagged", "amount": 1, "type": "expense", "tags": "food"},
        {"id": 2, "description": "Untagged", "amount": 2, "type": "expense", "tags": ""},
    ]}}
    with patch.object(public_api, "make_buxfer_request", AsyncMock(return_value=mock_result)):
        out = run(tools.transactions.list_transactions(untagged=True))
    assert '"Untagged"' in out
    assert '"Tagged"' not in out  # only the untagged txn rendered


def test_tx_transactions_type_filter_paginates():
    """Filtering by type here still goes on to the next page, as far as limit reaches."""
    call_count = {"n": 0}

    async def fake_request(method, endpoint, params=None, data=None):
        call_count["n"] += 1
        page = params.get("page", 1)
        return {"response": {"numTransactions": 150, "transactions": [
            {"id": page, "description": f"Page{page}", "amount": 1, "type": "expense"},
        ]}}

    with patch.object(public_api, "make_buxfer_request", fake_request):
        out = run(tools.transactions.list_transactions(transaction_type="expense", limit=500))
    assert call_count["n"] == 2  # 150 txns -> 2 pages
    assert "Page1" in out and "Page2" in out


def test_tx_transactions_raw_keeps_every_field():
    """raw=True passes through fields the text formatter does not know about."""
    txn = {"id": 1, "description": "Test transfer", "amount": 100.0, "type": "transfer",
           "someUnknownField": {"id": 9, "name": "Elsewhere"}}
    mock_result = {"response": {"numTransactions": 1, "transactions": [txn]}}
    with patch.object(public_api, "make_buxfer_request", AsyncMock(return_value=mock_result)):
        single = json.loads(run(tools.transactions.list_transactions(raw=True)))
        filtered = json.loads(run(tools.transactions.list_transactions(transaction_type="transfer", raw=True)))
    assert single["transactions"] == [txn]
    assert filtered["transactions"] == [txn]


# === transfers ===

TRANSFER = {"id": 5, "description": "Test transfer", "amount": 100.0, "type": "transfer",
            "fromAccount": {"id": 1, "name": "Checking"}, "toAccount": {"id": 2, "name": "Savings"}}


def test_transfer_shows_both_accounts():
    out = public_api.format_transaction(TRANSFER)
    assert 'Account: "Checking" --> "Savings"' in out
    assert "Amount: 100.00" in out


def test_user_agent_has_version():
    from buxfer_mcp import version
    assert version.USER_AGENT.startswith(f"buxfer-mcp/{version.__version__} ")
    assert apix.USER_AGENT == version.USER_AGENT
