"""Transaction writes on the website, the write policy, and the public-API fallback."""
import asyncio
import json
import os
import sys
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BUXFER_TOKEN", "test-token")

from buxfer_mcp import apix, server, credentials, write_policy, public_api, writes, tools


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def policy(monkeypatch):
    def set_policy(writes, accounts=None):
        monkeypatch.setenv("BUXFER_WRITES", writes)
        if accounts is not None:
            monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", accounts)
    return set_policy


# === write policy ===

def test_policy_defaults_to_writes_off():
    with pytest.raises(write_policy.PolicyError, match="writes are off"):
        write_policy.check({"1"})


def test_policy_needs_on(policy):
    policy("maybe", "all")
    with pytest.raises(write_policy.PolicyError, match="BUXFER_WRITES has 'maybe'"):
        write_policy.check({"1"})
    for value in ("off", "no", " False "):
        policy(value, "all")
        with pytest.raises(write_policy.PolicyError, match="writes are off"):
            write_policy.check({"1"})
    for value in ("on", "yes", " TRUE ", "all"):
        policy(value, "all")
        write_policy.check({"1"}, kind="rules")
    for value in ("no, transactions", "off, on", "yes, false"):  # says both: nothing is allowed
        policy(value, "all")
        assert not write_policy.writes_on()
        with pytest.raises(write_policy.PolicyError, match="both no and something else"):
            write_policy.check({"1"})


def test_policy_kinds(policy):
    policy("transactions, Tags", "all")
    write_policy.check({"1"})
    write_policy.check_tags(["Any"])
    with pytest.raises(write_policy.PolicyError, match="rules writes are off"):
        write_policy.check({"1"}, kind="rules")
    policy("all", "all")
    write_policy.check({"1"}, kind="budgets")


def test_policy_allowlist(policy):
    policy("On", " 1, 2 ,")
    write_policy.check({"1", 2})
    with pytest.raises(write_policy.PolicyError, match="account 3 aren't allowed"):
        write_policy.check({"1", "3"})


def test_policy_accounts_default_to_all(policy):
    policy("on")
    write_policy.check({"1", "unknown"})


def test_policy_names_and_patterns(policy):
    policy("on", "12, Everyday Chequing, loan *")
    assert write_policy.needs_names()
    write_policy.check({"12": None, "5": "everyday chequing", "6": "Loan Cabin", "7": "LOAN Home"})
    with pytest.raises(write_policy.PolicyError, match="account 8 aren't") as e:
        write_policy.check({"8": "Everyday Chequing 2"})
    assert e.value.rows == ['Account 8: "Everyday Chequing 2"']
    with pytest.raises(write_policy.PolicyError, match="account 9 aren't"):
        write_policy.check({"9": "Home Loan"})
    with pytest.raises(write_policy.PolicyError, match="account 10 aren't"):
        write_policy.check({"10": None})


def test_policy_pattern_is_not_a_regex(policy):
    policy("on", "a.c*")
    write_policy.check({"1": "A.C 1"})
    with pytest.raises(write_policy.PolicyError):
        write_policy.check({"2": "abc"})


def test_policy_ids_only_need_no_names(policy):
    policy("on", "11,12")
    assert not write_policy.needs_names()


@pytest.mark.parametrize("accounts", ["all", "*", "ALL"])
def test_policy_all_accounts(policy, accounts):
    policy("on", accounts)
    write_policy.check({"99", "unknown"})


# === forms ===

FORM_HTML = """<form action="/w/transaction/add" method="post">
<input type="hidden" name="transType" value="3"><input type="text" name="description" value="Old &amp; desc">
<input type="text" name="amount" value="4"><input type="hidden" name="accountId" value="11">
<input type="hidden" name="fromAccountId" value="11"><input type="hidden" name="toAccountId" value="">
<input type="checkbox" name="isEvenSplit" checked><input type="checkbox" name="unticked" value="x">
<input type="text" name="tagNames" value="Groceries"><input type="text" name="date" value="19 Dec">
<input type="hidden" name="periodUnit" value="never"><textarea name="memo">old memo</textarea>
<input type="text" name="url" value=""><input type="hidden" name="status" value="0">
<input type="hidden" name="parentTid" value="7"></form><form action="/other"><input name="nope"></form>"""


def test_parse_form():
    action, fields = apix.parse_form(FORM_HTML)
    assert action == "/w/transaction/add"
    assert fields["description"] == "Old & desc" and fields["memo"] == "old memo"
    assert fields["isEvenSplit"] == "on" and "unticked" not in fields and "nope" not in fields


# === save_transaction on the website ===

def web_txn(i=7, **extra):
    return {"id": i, "description": "Old & desc", "date": "2026-12-19", "transactionType": "expense",
            "tagNames": ["Groceries"], "status": "cleared", "totalAmount": 4, "amount": -4,
            "account": {"id": 11, "name": "Sample Account"}, "memo": "old memo", "isSplit": False,
            "canEdit": True, **extra}


class FakeSite:
    """Stands in for apix's website calls and records what was posted."""

    def __init__(self, before, after, form=FORM_HTML, listing=None):
        self.before, self.after, self.form, self.posted = before, after, form, None
        self.listing = listing or [[], []]

    def patches(self):
        _, fields = apix.parse_form(self.form)

        async def get_form(path, params=None):
            return "tok", "/w/transaction/add", dict(fields)

        async def post_form(action, token, data):
            self.posted = data
            return ""

        fetch_tx = AsyncMock(side_effect=[self.before, self.after] if self.before else [self.after])
        return [patch.object(credentials, "get_session", return_value="s=1"),
                patch.object(apix, "get_form", get_form),
                patch.object(apix, "post_form", post_form),
                patch.object(apix, "fetch_transaction", fetch_tx),
                patch.object(apix, "fetch_transactions", AsyncMock(side_effect=lambda *a, **k: (self.listing[1 if self.posted else 0], False))),
                patch.object(apix, "fetch_items", AsyncMock(return_value=[
                    {"id": 1, "name": "Groceries"}, {"id": 2, "name": "Home / Repairs"}]))]


def call(site, **kwargs):
    ps = site.patches()
    for p in ps:
        p.start()
    try:
        return run(tools.transactions.save_transaction(**kwargs))
    finally:
        for p in reversed(ps):
            p.stop()


def test_edit_changes_only_given_fields_and_reads_back(policy):
    policy("on", "11")
    site = FakeSite(web_txn(), web_txn(memo="new memo", status="reconciled"))
    out = call(site, transaction_id="7", memo="new memo", status="reconciled")
    p = site.posted
    assert p["memo"] == "new memo" and p["status"] == "2"
    assert p["description"] == "Old & desc" and p["amount"] == "4" and p["tagNames"] == "Groceries"
    assert p["date"] == "19 Dec 2026"  # full date, not the form's yearless one
    assert p["periodUnit"] == "never"
    assert out.startswith("✅ Transaction updated (website)")
    assert "Status: cleared → reconciled" in out and "⚠️" not in out
    assert out.endswith("_Source: Buxfer website_")


def test_editing_a_transaction_that_a_repeat_added_never_sends_a_repeat(policy):
    policy("on", "11")
    form = FORM_HTML.replace('name="periodUnit" value="never"', 'name="periodUnit" value="2"')
    site = FakeSite(web_txn(), web_txn(totalAmount=5, amount=-5), form=form)
    assert call(site, transaction_id="7", amount="5").startswith("✅ Transaction updated")
    assert site.posted["periodUnit"] == "never" and site.posted["parentTid"] == "7" and site.posted["amount"] == "5.00"


@pytest.mark.parametrize("after, shown", [("cleared", False), ("pending", True)])
def test_edit_shows_a_status_change_only_when_there_is_one(policy, after, shown):
    policy("on", "11")
    out = call(FakeSite(web_txn(), web_txn(totalAmount=5, amount=-5, status=after)), transaction_id="7", amount="5")
    assert ("→" in out) == shown and f"Status: {after}" in out.replace("cleared → ", "")
    assert ("Status: cleared → pending" in out) == shown


def test_edit_reports_fields_that_did_not_save(policy):
    policy("on", "11")
    site = FakeSite(web_txn(), web_txn(memo="truncated"))
    out = call(site, transaction_id="7", memo="new memo")
    assert '⚠️ memo: asked for "new memo", Buxfer has "truncated"' in out and "⚠️ Not saved as asked: memo" in out


def test_edit_blocked_by_account_allowlist(policy):
    policy("on", "12")
    site = FakeSite(web_txn(), web_txn())
    out = call(site, transaction_id="7", memo="x")
    assert out.startswith("🔒") and "account 11" in out and site.posted is None


def test_moving_to_a_disallowed_account_is_blocked(policy):
    policy("on", "11")
    site = FakeSite(web_txn(), web_txn())
    out = call(site, transaction_id="7", account_id="99")
    assert "account 99" in out and site.posted is None


def test_writes_off_by_default():
    site = FakeSite(web_txn(), web_txn())
    out = call(site, transaction_id="7", memo="x")
    assert "writes are off" in out and site.posted is None


def test_split_transaction_is_refused(policy):
    policy("on", "all")
    site = FakeSite(web_txn(isSplit=True), web_txn())
    out = call(site, transaction_id="7", memo="x")
    assert "split" in out and site.posted is None


def test_form_missing_fields_fails_closed(policy):
    policy("on", "all")
    site = FakeSite(web_txn(), web_txn(), form=FORM_HTML.replace('name="memo"', 'name="note"'))
    out = call(site, transaction_id="7", memo="x")
    assert "missing memo" in out and site.posted is None


def test_unknown_tag_is_refused(policy):
    policy("on", "all")
    site = FakeSite(web_txn(), web_txn())
    out = call(site, transaction_id="7", tags="Groceries, Nope")
    assert 'No tag named "Nope"' in out and site.posted is None


@pytest.mark.parametrize("kwargs, msg", [
    ({"amount": "-5"}, "more than 0"), ({"date": "1975-01-01"}, "1980"), ({"memo": "m" * 1001}, "1000"),
    ({"status": "done"}, "status must be"), ({"transaction_type": "loan"}, "transaction_type must be"),
])
def test_invalid_values_are_refused_before_writing(policy, kwargs, msg):
    policy("on", "all")
    site = FakeSite(web_txn(), web_txn())
    out = call(site, transaction_id="7", **kwargs)
    assert out.startswith("❌") and msg in out and site.posted is None


def test_create_finds_the_new_transaction(policy):
    policy("on", "11")
    new = web_txn(i=8, description="New thing", memo="m", tagNames=["Home / Repairs"], totalAmount=12.5)
    site = FakeSite(None, new, listing=[[web_txn()], [web_txn(), new]])
    with patch.object(writes, "read_url", AsyncMock(return_value="https://example.com/r")):
        out = call(site, description="New thing", amount="12.50", account_id="11", tags="home / repairs",
                   memo="m", url="https://example.com/r", date="2026-12-19")
    p = site.posted
    assert p["transType"] == "3" and p["fromAccountId"] == "11" and p["toAccountId"] == ""
    assert p["tagNames"] == "Home / Repairs" and p["amount"] == "12.50" and p["periodUnit"] == "never"
    assert out.startswith("✅ Transaction added (website)")
    assert "ID: 8" in out and 'URL: "https://example.com/r"' in out and "⚠️" not in out


def test_create_income_puts_account_on_the_to_side(policy):
    policy("on", "11")
    new = web_txn(i=8, description="Rent", transactionType="income")
    site = FakeSite(None, new, listing=[[], [new]])
    with patch.object(writes, "read_url", AsyncMock(return_value="")):
        call(site, description="Rent", amount="4", account_id="11", transaction_type="income")
    assert site.posted["toAccountId"] == "11" and site.posted["fromAccountId"] == "" and site.posted["transType"] == "4"


def test_create_that_cannot_be_found_says_so(policy):
    policy("on", "11")
    site = FakeSite(None, web_txn(), listing=[[], []])
    out = call(site, description="Lost", amount="1", account_id="11")
    assert "couldn't be found" in out


def test_create_requires_fields(policy):
    policy("on", "all")
    site = FakeSite(None, web_txn())
    assert "Description is required" in call(site, amount="1", account_id="11")
    assert "account_id or account_name" in call(site, description="x", amount="1")


# === fallback and hints ===

def test_public_fallback_refuses_website_only_fields(policy):
    policy("on", "all")
    with patch.object(credentials, "get_session", return_value=""):
        out = run(tools.transactions.save_transaction(transaction_id="7", memo="x"))
    assert out.startswith("🔒") and "memo" in out


def test_public_fallback_edit_needs_all_accounts(policy):
    policy("on", "11")
    with patch.object(credentials, "get_session", return_value=""):
        out = run(tools.transactions.save_transaction(transaction_id="7", description="x"))
    assert out.startswith("🔒")


def test_write_tool_is_marked_destructive():
    tools = {t.name: t for t in run(server.mcp.list_tools())}
    hints = tools["save_transaction"].annotations
    assert hints.destructive_hint and not hints.read_only_hint


def test_policy_by_account_name_pattern(policy):
    """A name pattern is checked against the account names the website lists."""
    items = {"accounts": [{"id": 11, "name": "Loan Cabin"}, {"id": 12, "name": "Everyday"}],
             "tags": [{"id": 1, "name": "Groceries"}]}

    def run_with(pattern):
        policy("on", pattern)
        site = FakeSite(web_txn(), web_txn(memo="m"))
        ps = site.patches()[:-1] + [patch.object(
            apix, "fetch_items", AsyncMock(side_effect=lambda path, *a, **k: items[path]))]
        for p in ps:
            p.start()
        try:
            return site, run(tools.transactions.save_transaction(transaction_id="7", memo="m"))
        finally:
            for p in reversed(ps):
                p.stop()

    site, out = run_with("loan *")
    assert out.startswith("✅") and site.posted["memo"] == "m"
    site, out = run_with("Everyday")
    assert 'account 11 aren\'t allowed' in out and 'Account 11: "Loan Cabin"' in out and site.posted is None


def test_public_fallback_checks_account_name(policy):
    policy("on", "Loan *")
    with patch.object(public_api, "public_set_transaction", AsyncMock(return_value="✅ ok")), \
         patch.object(public_api, "make_buxfer_request", AsyncMock(return_value={"response": {"accounts": []}})):
        assert "✅ ok" in run(tools.transactions.save_transaction(description="d", amount="1", account_name="loan home"))
        out = run(tools.transactions.save_transaction(description="d", amount="1", account_name="Everyday"))
    assert '"Everyday" aren\'t allowed' in out
