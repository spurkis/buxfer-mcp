"""Failures say what really went wrong, and the log says where without repeating anyone's text."""
import asyncio
import json
import logging
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from mcp.shared.exceptions import MCPError

import test_website_bulk_split as bulk
import test_website_deletes as deletes
from buxfer_mcp import apix, credentials, pages, public_api, server, tools, website, write_policy
from buxfer_mcp.app import ARGUMENTS, READ_ONLY, tool
from buxfer_mcp.formatting import Problem, place
from test_session import FakeKeyring
from test_write_limits import call_server

PRIVATE = "Private words from a payer"
TIMEOUT = Problem("HTTP error (ReadTimeout) calling Buxfer /apix/transaction")


ENTRY = ("buxfer-mcp", "web-session")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def buxfer(monkeypatch):
    """Answers every request with one response, through the real client."""
    def answer(status, body, content_type="application/json"):
        text = body if isinstance(body, str) else json.dumps(body)
        transport = httpx.MockTransport(lambda r: httpx.Response(status, text=text, headers={"content-type": content_type}))
        real = httpx.AsyncClient
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(**{"transport": transport, **kw}))
        monkeypatch.setattr(credentials, "get_session", lambda: "s=1")
    return answer


# === not found, or not reached ===

@pytest.mark.parametrize("status", [200, 400, 404])
def test_buxfers_own_error_is_a_refusal(buxfer, status):
    buxfer(status, {"error": {"message": "Sorry, an error was encountered."}})
    with pytest.raises(apix.RefusedError):
        run(apix.fetch_transaction("7"))


@pytest.mark.parametrize("status, body, kind", [
    (502, "<html>Bad gateway</html>", "text/html"), (500, {"error": {"message": "Oops"}}, "application/json"),
    (500, {"error": {"message": "Could not start session store"}}, "application/json"), (500, {"error": "login"}, "application/json"),
    (500, [], "application/json")])
def test_a_server_problem_is_no_refusal_and_no_expired_session(buxfer, status, body, kind):
    buxfer(status, body, kind)
    with pytest.raises(apix.BuxferError, match=f"HTTP {status}") as e:
        run(apix.fetch_transaction("7"))
    assert not isinstance(e.value, apix.RefusedError) and "expired" not in str(e.value)


def test_a_server_problem_on_a_page_does_not_blame_the_session(buxfer):
    buxfer(502, "<html>Bad gateway</html>", "text/html")
    with pytest.raises(apix.BuxferError, match="HTTP 502") as e:
        run(apix.get_form("/tag/add"))
    assert "expired" not in str(e.value) and "server had a problem" in str(e.value)


def test_a_server_problem_does_not_fall_back_to_the_public_api(buxfer):
    buxfer(502, "<html>Bad gateway</html>", "text/html")
    public = AsyncMock(return_value="public")
    with patch.object(credentials, "get_token", return_value="t"):
        text = run(website.website_or_public(lambda: apix.fetch_items("tags"), public))
    assert text.startswith("❌") and "HTTP 502" in text and not public.called


@pytest.mark.parametrize("ids", ["7", "7,8"])
def test_a_timeout_before_a_delete_or_edit_is_not_a_missing_record(allow_writes, ids):
    for module, tool, kwargs, word in (
            (deletes, tools.bulk.delete_transactions, {}, "deleted"),
            (bulk, tools.bulk.edit_transactions, {"memo": "m"}, "changed")):
        site = module.Site([module.txn(7), module.txn(8)])
        site.fetch_transaction = AsyncMock(side_effect=TIMEOUT)
        text = deletes.call(site, ids) if module is deletes else site.call(tool, ids, **kwargs)
        assert text.startswith(f"❌ Error: Nothing was {word}, because transaction 7 couldn't be read: HTTP error (ReadTimeout)")
        assert "not found" not in text and site.fetch_transaction.await_count == 1


def test_a_timeout_before_a_first_split_gives_the_timeout():
    with patch.object(apix, "fetch_transaction", AsyncMock(side_effect=TIMEOUT)), pytest.raises(Problem, match="ReadTimeout"):
        run(tools.splits.split_records({"tid": "7"}))


@pytest.mark.parametrize("read", [
    lambda: apix.fetch_total({}), lambda: pages.repeats.fetch_repeat_dates("7", 0)])
def test_a_please_log_in_reply_is_an_expired_session(buxfer, read):
    buxfer(200, {"status": "ERROR", "mesg": "Please log in to continue"})
    with pytest.raises(apix.SessionError):
        run(read())


def test_count_asks_to_sign_in(buxfer):
    buxfer(200, {"status": "ERROR", "mesg": "Please log in to continue"})
    text, is_error = call_server("count_transactions", {})
    assert is_error and text.startswith("🔒") and "sign_in" in text


@pytest.mark.parametrize("error, opens", [
    (apix.SessionError("x"), True), (apix.RefusedError("x"), True), (TIMEOUT, False), (KeyError(PRIVATE), False)])
def test_sign_in_opens_the_window_only_when_the_session_was_refused(error, opens):
    login = AsyncMock(return_value=(True, "Signed in"))
    with patch.object(credentials, "get_session", return_value="s=1"), \
         patch.object(apix, "session_user", AsyncMock(side_effect=error)), \
         patch.object(tools.sign_in, "run_login_script", login), \
         patch.object(tools.sign_in, "token_status", AsyncMock(return_value="")):
        text = run(tools.sign_in.sign_in())
    assert login.called is opens and text.startswith("✅ Signed in" if opens else "❌ Couldn't check the Buxfer session")


LOGIN_DOWN = {"status": "ERROR", "mesg": "login service down"}


@pytest.mark.parametrize("read", [
    lambda: apix.fetch_total({}), lambda: apix.get_form("/tag/add"), lambda: pages.repeats.fetch_repeat_dates("7", 0),
    lambda: pages.budgets.fetch_budget_entries("3"), lambda: pages.sync.fetch_sync_progress(), lambda: pages.membership.fetch_membership()])
def test_a_server_problem_that_names_the_login_is_no_expired_session(buxfer, read):
    buxfer(500, LOGIN_DOWN)
    with pytest.raises(apix.BuxferError, match="HTTP 500") as e:
        run(read())
    assert e.value.says == "login service down"


def test_a_sent_write_stays_unsure_after_a_server_problem(buxfer, write_checked):
    for body in (LOGIN_DOWN, "<html>Bad gateway</html>"):
        buxfer(500, body)
        with pytest.raises(apix.UnsureError):
            run(apix.post_form("/w/tag/add", "tok", {}))


def test_an_upload_recognises_an_expired_session(buxfer, write_checked):
    buxfer(302, "")
    with pytest.raises(apix.SessionError, match="expired"):
        run(pages.upload.upload_file("a.csv", b"x"))


def test_a_form_by_post_recognises_an_expired_session(buxfer, write_checked):
    buxfer(200, {"status": "ERROR", "mesg": "Please log in to continue"})
    with pytest.raises(apix.SessionError):
        run(apix.post_for_form("/w/transaction/bulk/action", "tok", {}))


def test_an_invoice_during_a_server_problem_blames_neither_id_nor_session(buxfer):
    buxfer(502, "<html>Bad gateway</html>", "text/html")
    with pytest.raises(apix.BuxferError, match="server had a problem") as e:
        run(pages.membership.fetch_invoice("1"))
    assert "id may be wrong" not in str(e.value)


@pytest.mark.parametrize("bad", ["s=1\n", "s=\u201c1\u201d", " s=1", "s=\x001", "s=\u00e9"])
def test_a_session_that_cannot_be_sent_opens_the_window(monkeypatch, bad):
    login = AsyncMock(return_value=(True, "Signed in"))
    for keyring, env in ((FakeKeyring({ENTRY: bad}), ""), (FakeKeyring(), bad)):
        monkeypatch.setattr(credentials, "keyring", keyring)
        monkeypatch.setattr(credentials, "get_token", lambda: "")
        monkeypatch.setattr(tools.sign_in, "run_login_script", login)
        login.reset_mock()
        monkeypatch.setattr(credentials, "_env_get", lambda name: env)
        assert credentials.get_session() == "" and run(tools.sign_in.sign_in()).startswith("✅ Signed in") and login.called


def test_a_good_session_in_the_config_is_used_when_the_saved_one_cannot_be_sent(monkeypatch):
    monkeypatch.setattr(credentials, "keyring", FakeKeyring({ENTRY: "s=1\n"}))
    monkeypatch.setenv("BUXFER_SESSION_COOKIE", "a=1; b=2")
    assert credentials.get_session() == "a=1; b=2" and credentials.session_source() == "config"


@pytest.mark.parametrize("stored, advice", [({ENTRY: "s=1"}, "clear=true"), ({}, "remove BUXFER_SESSION_COOKIE")])
def test_the_advice_fits_where_the_session_is(monkeypatch, stored, advice):
    monkeypatch.setattr(credentials, "keyring", FakeKeyring(stored))
    if not stored:
        monkeypatch.setenv("BUXFER_SESSION_COOKIE", "s=1")
    with patch.object(apix, "session_user", AsyncMock(side_effect=TIMEOUT)):
        text = run(tools.sign_in.sign_in())
    assert advice in text and ("clear=true" in text) is bool(stored)


# === the log ===

def test_a_protocol_error_goes_to_the_app_as_it_is():
    async def fail():
        raise MCPError(-32602, "asked for something else")
    tool("test_only", "Test only", READ_ONLY)(fail)
    try:
        with pytest.raises(MCPError):
            run(server.mcp.call_tool("test_only", {}))
    finally:
        server.mcp.remove_tool("test_only")
        ARGUMENTS.pop("test_only")


def raise_foreign(*a, **k):
    raise ValueError(PRIVATE)


@pytest.mark.parametrize("target, name, args", [
    ("fetch_rules", "list_rules", {}), ("fetch_items", "list_repeats", {}), ("fetch_items", "list_tags", {}),
    ("fetch_page", "list_transactions", {}), ("fetch_total", "count_transactions", {}),
    ("fetch_items", "save_tag", {"name": "Sample"})])
def test_unexpected_errors_are_logged_by_place_not_text(allow_writes, caplog, target, name, args):
    caplog.set_level(logging.DEBUG)
    with patch.object(credentials, "get_session", return_value="s=1"), patch.object(apix, target, raise_foreign):
        text, is_error = call_server(name, args)
    assert is_error and PRIVATE in text  # the person sees it, quoted
    assert PRIVATE not in caplog.text and "Unexpected ValueError at tools/" in caplog.text


def test_an_error_after_the_read_is_answered_and_logged_the_same_way(caplog):
    """The SDK would log its text with a traceback."""
    with patch.object(credentials, "get_session", return_value="s=1"), \
         patch.object(apix, "fetch_rules", AsyncMock(return_value=[])), \
         patch.object(tools.rules.listing, "whole", raise_foreign):
        text, is_error = call_server("list_rules", {})
    assert is_error and text.startswith("❌ Error: unexpected ValueError") and "<buxfer-data" in text
    assert PRIVATE not in caplog.text and "Unexpected ValueError at tools/rules.py:" in caplog.text


def test_public_api_errors_stay_out_of_the_log(caplog):
    caplog.set_level(logging.DEBUG)
    error = Problem("Buxfer's API returned an error", says=PRIVATE)
    for problem in (error, ValueError(PRIVATE)):
        with patch.object(credentials, "get_token", return_value="t"), \
             patch.object(public_api, "make_buxfer_request", AsyncMock(side_effect=problem)):
            for name in ("list_accounts", "list_tags", "list_transactions", "list_budgets"):
                assert call_server(name, {})[1]
    assert PRIVATE not in caplog.text


def test_a_crash_of_the_server_is_logged_by_place(caplog):
    with patch.object(server.mcp, "run", side_effect=ExceptionGroup(PRIVATE, [KeyError(PRIVATE)])), pytest.raises(SystemExit):
        server.main()
    assert "Server error: KeyError" in caplog.text and PRIVATE not in caplog.text


def test_place_is_the_last_line_of_our_own_code():
    try:
        apix.parse_day(None)
        apix.site_url("nowhere")
    except apix.BuxferError as e:
        assert place(e).startswith("BuxferError at apix.py:")
    assert place(KeyError("x")) == "KeyError"


# === emoji in tag names ===

@pytest.mark.parametrize("name", ["Trips \U0001f3d6 2026", "Sample / \U0001f600", "\U00020000"])
def test_a_tag_name_buxfer_would_cut_is_refused(name):
    with pytest.raises(Problem, match="4-byte"):
        tools.tags.tag_path(name)


@pytest.mark.parametrize("name", ["Épicerie", "食費 / 外食", "Caf\u0065\u0301"])
def test_other_letters_are_fine_in_a_tag_name(name):
    assert tools.tags.tag_path(name) == name


# === settings ===

@pytest.mark.parametrize("name, meant", [
    ("BUXFER_ALOW_DELETE", "BUXFER_ALLOW_DELETE"), ("BUXFER_WRTE_TAGS", "BUXFER_WRITE_TAGS"),
    ("BUXFERWRITE_ACCOUNTS", "BUXFER_WRITE_ACCOUNTS"), ("buxfer_wirtes", "BUXFER_WRITES"),
    ("BUXFER-ALLOW-RECONCILE", "BUXFER_ALLOW_RECONCILE")])
def test_a_nearly_right_write_setting_stops_every_tool(monkeypatch, name, meant):
    monkeypatch.setenv(name, "a private value")
    text, is_error = call_server("list_accounts", {})
    assert is_error and f"did you mean {meant}?" in text and "leaving out an account" in text and "private value" not in text


@pytest.mark.parametrize("name, meant", [
    ("BUXFER_AUDITLOG", "BUXFER_AUDIT_LOG"), ("BUXFER_BULK_MAX_WITHOUT_DIALOGS", "BUXFER_BULK_MAX_WITHOUT_DIALOG"),
    ("BUXFER_TOKN", "BUXFER_TOKEN")])
def test_a_nearly_right_other_setting_too(monkeypatch, name, meant):
    monkeypatch.setenv(name, "x")
    problem = write_policy.settings_problem()
    assert f"did you mean {meant}?" in problem and "leaving out" not in problem


def test_known_and_unrelated_names_are_fine(monkeypatch):
    for name in write_policy.KNOWN:
        monkeypatch.setenv(name, "yes" if name in write_policy.SWITCHES else "x")
    for name in ("BUXFER_HOME", "BUFFER_WRITES", "MY_BUXFER_TOKEN"):
        monkeypatch.setenv(name, "x")
    assert write_policy.settings_problem() == ""


@pytest.mark.parametrize("name", write_policy.LIMITS)
@pytest.mark.parametrize("value", ["Savings, all", "*, Savings", "Savings,ALL,", "Savings, **"])
def test_all_beside_other_entries_stops_every_tool(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    text, is_error = call_server("list_accounts", {})
    assert is_error and f"{name} has `all` or `*` beside other entries" in text and "Savings" not in text
    assert write_policy._entries(name) is not None


@pytest.mark.parametrize("value", ["all", " * ", "all, *", "**", "Savings *, 12"])
def test_all_by_itself_and_patterns_are_fine(monkeypatch, value):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", value)
    assert write_policy.settings_problem() == ""
    assert write_policy.all_accounts_allowed() is (value != "Savings *, 12")


# === signing out ===


class Stuck(FakeKeyring):
    def delete_password(self, service, entry):
        raise RuntimeError("access denied")


class Locked(FakeKeyring):
    def get_password(self, service, entry):
        raise RuntimeError("locked")


@pytest.mark.parametrize("keyring, start, words", [
    (FakeKeyring({ENTRY: "s=secret"}), "✅", "session removed"), (FakeKeyring(), "ℹ️", "There was no"),
    (None, "ℹ️", "There was no"), (Stuck({ENTRY: "s=secret"}), "❌", "couldn't be removed"),
    (Locked({ENTRY: "s=secret"}), "❌", "couldn't be removed")])
def test_sign_out_says_what_happened(monkeypatch, keyring, start, words):
    monkeypatch.setattr(credentials, "keyring", keyring)
    text = run(tools.sign_in.sign_in(clear=True))
    assert text.startswith(start) and words in text and "secret" not in text


@pytest.mark.parametrize("stored", [{ENTRY: "s=1"}, {}])
def test_sign_out_says_when_the_config_still_has_a_session(monkeypatch, stored):
    monkeypatch.setattr(credentials, "keyring", FakeKeyring(stored))
    monkeypatch.setenv("BUXFER_SESSION_COOKIE", "s=secret")
    text = run(tools.sign_in.sign_in(clear=True))
    assert text.startswith("⚠️") and "still signed in" in text and "BUXFER_SESSION_COOKIE" in text and "secret" not in text
