"""Tests for server. Run with: python -m pytest tests/ -v"""
import httpx
import pytest

from buxfer_mcp import apix, server, formatting, tools

from support import CALLS, WRITE_TOOLS, answering, call, run, signed_in, txn
from test_website_bulk_split import split_form

pytestmark = pytest.mark.usefixtures("allow_writes")


# === amounts ===

@pytest.mark.parametrize("amount, shown", [(1234.5, "1,234.50"), ("1234.5", "1,234.50"), ("N/A", '"N/A"'), (None, "N/A")])
def test_fmt_amount(amount, shown):
    assert formatting.fmt_amount(amount) == shown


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


# === no API token ===

@pytest.mark.parametrize("name", ["list_accounts", "list_transactions", "list_tags", "list_budgets"])
def test_a_read_without_a_session_asks_to_sign_in(monkeypatch, name):
    """The public API fallback is gone: a token in the config changes nothing, and no request is sent."""
    monkeypatch.setenv("BUXFER_TOKEN", "made-up-token")
    sent = []
    text, is_error = call(name, CALLS[name], [signed_in(""), answering(only_7(sent))])
    assert is_error and text.startswith("🔒") and not sent, text


def test_sign_in_says_an_old_token_can_go(monkeypatch):
    assert tools.sign_in.old_token_note() == ""
    monkeypatch.setenv("BUXFER_TOKEN", "made-up-token")
    note = tools.sign_in.old_token_note()
    assert "BUXFER_TOKEN" in note and "no longer" in note and "made-up-token" not in note


# === transfers ===

TRANSFER = {"id": 5, "description": "Test transfer", "amount": 100.0, "type": "transfer",
            "fromAccount": {"id": 1, "name": "Checking"}, "toAccount": {"id": 2, "name": "Savings"}}


def test_transfer_shows_both_accounts():
    out = formatting.format_transaction(TRANSFER)
    assert 'Account: "Checking" --> "Savings"' in out
    assert "Amount: 100.00" in out


def test_user_agent_has_version():
    from buxfer_mcp import version
    assert version.USER_AGENT.startswith(f"buxfer-mcp/{version.__version__} ")
    assert apix.USER_AGENT == version.USER_AGENT
