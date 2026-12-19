"""Transaction writes on the website, the write policy, and the public-API fallback."""
import asyncio
import json
import os
import sys
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BUXFER_TOKEN", "test-token")

import buxfer_apix
import buxfer_server
import credentials
import write_policy
from conftest import write_config


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "config.json"
    return lambda **policy: write_config(path, **policy)


# === write policy ===

def test_policy_defaults_to_writes_off():
    with pytest.raises(write_policy.PolicyError, match="turned off"):
        write_policy.check({"1"})


def test_policy_allowlist(config):
    config(writes="on", write_accounts=["1", "2"])
    write_policy.check({"1", 2})
    with pytest.raises(write_policy.PolicyError, match="account 3 aren't allowed"):
        write_policy.check({"1", "3"})


def test_policy_all_accounts(config):
    config(writes="on", write_accounts=["all"])
    write_policy.check({"99", "unknown"})


def test_broken_config_means_writes_off(tmp_path):
    (tmp_path / "config.json").write_text("{not json")
    with pytest.raises(write_policy.PolicyError, match="couldn't be read"):
        write_policy.check({"1"})


def test_policy_cli(capsys):
    write_policy.main(["writes", "on"])
    write_policy.main(["allow", "11", "12"])
    write_policy.main(["disallow", "11"])
    assert write_policy.load()["write_accounts"] == ["12"] and write_policy.load()["writes"] == "on"
    write_policy.main(["show"])
    assert "Accounts that writes may change: 12" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        write_policy.main(["allow", "Everyday"])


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
    action, fields = buxfer_apix.parse_form(FORM_HTML)
    assert action == "/w/transaction/add"
    assert fields["description"] == "Old & desc" and fields["memo"] == "old memo"
    assert fields["isEvenSplit"] == "on" and "unticked" not in fields and "nope" not in fields


# === txSetTransaction on the website ===

def web_txn(i=7, **extra):
    return {"id": i, "description": "Old & desc", "date": "2026-12-19", "transactionType": "expense",
            "tagNames": ["Groceries"], "status": "cleared", "totalAmount": 4, "amount": -4,
            "account": {"id": 11, "name": "Sample Account"}, "memo": "old memo", "isSplit": False,
            "canEdit": True, **extra}


class FakeSite:
    """Stands in for buxfer_apix's website calls and records what was posted."""

    def __init__(self, before, after, form=FORM_HTML, listing=None):
        self.before, self.after, self.form, self.posted = before, after, form, None
        self.listing = listing or [[], []]

    def patches(self):
        _, fields = buxfer_apix.parse_form(self.form)

        async def get_form(path, params=None):
            return "tok", "/w/transaction/add", dict(fields)

        async def post_form(action, token, data):
            self.posted = data
            return ""

        fetch_tx = AsyncMock(side_effect=[self.before, self.after] if self.before else [self.after])
        listings = iter(self.listing)
        return [patch.object(credentials, "get_session", return_value="s=1"),
                patch.object(buxfer_apix, "get_form", get_form),
                patch.object(buxfer_apix, "post_form", post_form),
                patch.object(buxfer_apix, "fetch_transaction", fetch_tx),
                patch.object(buxfer_apix, "fetch_transactions", AsyncMock(side_effect=lambda *a, **k: (next(listings), False))),
                patch.object(buxfer_apix, "fetch_items", AsyncMock(return_value=[
                    {"id": 1, "name": "Groceries"}, {"id": 2, "name": "Home / Repairs"}]))]


def call(site, **kwargs):
    ps = site.patches()
    for p in ps:
        p.start()
    try:
        return run(buxfer_server.tx_set_transaction(**kwargs))
    finally:
        for p in reversed(ps):
            p.stop()


def test_edit_changes_only_given_fields_and_reads_back(config):
    config(writes="on", write_accounts=["11"])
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


def test_edit_reports_fields_that_did_not_save(config):
    config(writes="on", write_accounts=["11"])
    site = FakeSite(web_txn(), web_txn(memo="truncated"))
    out = call(site, transaction_id="7", memo="new memo")
    assert "⚠️ memo: asked for 'new memo', Buxfer has 'truncated'" in out


def test_edit_blocked_by_account_allowlist(config):
    config(writes="on", write_accounts=["12"])
    site = FakeSite(web_txn(), web_txn())
    out = call(site, transaction_id="7", memo="x")
    assert out.startswith("🔒") and "account 11" in out and site.posted is None


def test_moving_to_a_disallowed_account_is_blocked(config):
    config(writes="on", write_accounts=["11"])
    site = FakeSite(web_txn(), web_txn())
    out = call(site, transaction_id="7", account_id="99")
    assert "account 99" in out and site.posted is None


def test_writes_off_by_default():
    site = FakeSite(web_txn(), web_txn())
    out = call(site, transaction_id="7", memo="x")
    assert "turned off" in out and site.posted is None


def test_split_transaction_is_refused(config):
    config(writes="on", write_accounts=["all"])
    site = FakeSite(web_txn(isSplit=True), web_txn())
    out = call(site, transaction_id="7", memo="x")
    assert "split" in out and site.posted is None


def test_form_missing_fields_fails_closed(config):
    config(writes="on", write_accounts=["all"])
    site = FakeSite(web_txn(), web_txn(), form=FORM_HTML.replace('name="memo"', 'name="note"'))
    out = call(site, transaction_id="7", memo="x")
    assert "missing memo" in out and site.posted is None


def test_unknown_tag_is_refused(config):
    config(writes="on", write_accounts=["all"])
    site = FakeSite(web_txn(), web_txn())
    out = call(site, transaction_id="7", tags="Groceries, Nope")
    assert "No tag named 'Nope'" in out and site.posted is None


@pytest.mark.parametrize("kwargs, msg", [
    ({"amount": "-5"}, "more than 0"), ({"date": "1975-01-01"}, "1980"), ({"memo": "m" * 1001}, "1000"),
    ({"status": "done"}, "status must be"), ({"transaction_type": "loan"}, "transaction_type must be"),
])
def test_invalid_values_are_refused_before_writing(config, kwargs, msg):
    config(writes="on", write_accounts=["all"])
    site = FakeSite(web_txn(), web_txn())
    out = call(site, transaction_id="7", **kwargs)
    assert out.startswith("❌") and msg in out and site.posted is None


def test_create_finds_the_new_transaction(config):
    config(writes="on", write_accounts=["11"])
    new = web_txn(i=8, description="New thing", memo="m", tagNames=["Home / Repairs"], totalAmount=12.5)
    site = FakeSite(None, new, listing=[[web_txn()], [web_txn(), new]])
    with patch.object(buxfer_server, "read_url", AsyncMock(return_value="https://example.com/r")):
        out = call(site, description="New thing", amount="12.50", account_id="11", tags="home / repairs",
                   memo="m", url="https://example.com/r", date="2026-12-19")
    p = site.posted
    assert p["transType"] == "3" and p["fromAccountId"] == "11" and p["toAccountId"] == ""
    assert p["tagNames"] == "Home / Repairs" and p["amount"] == "12.50" and p["periodUnit"] == "never"
    assert out.startswith("✅ Transaction added (website)")
    assert "ID: 8" in out and "URL: https://example.com/r" in out and "⚠️" not in out


def test_create_income_puts_account_on_the_to_side(config):
    config(writes="on", write_accounts=["11"])
    new = web_txn(i=8, description="Rent", transactionType="income")
    site = FakeSite(None, new, listing=[[], [new]])
    with patch.object(buxfer_server, "read_url", AsyncMock(return_value="")):
        call(site, description="Rent", amount="4", account_id="11", transaction_type="income")
    assert site.posted["toAccountId"] == "11" and site.posted["fromAccountId"] == "" and site.posted["transType"] == "4"


def test_create_that_cannot_be_found_says_so(config):
    config(writes="on", write_accounts=["11"])
    site = FakeSite(None, web_txn(), listing=[[], []])
    out = call(site, description="Lost", amount="1", account_id="11")
    assert "couldn't be found" in out


def test_create_requires_fields(config):
    config(writes="on", write_accounts=["all"])
    site = FakeSite(None, web_txn())
    assert "Description is required" in call(site, amount="1", account_id="11")
    assert "account_id or account_name" in call(site, description="x", amount="1")


# === fallback and hints ===

def test_public_fallback_refuses_website_only_fields(config):
    config(writes="on", write_accounts=["all"])
    with patch.object(credentials, "get_session", return_value=""):
        out = run(buxfer_server.tx_set_transaction(transaction_id="7", memo="x"))
    assert out.startswith("🔒") and "memo" in out


def test_public_fallback_edit_needs_all_accounts(config):
    config(writes="on", write_accounts=["11"])
    with patch.object(credentials, "get_session", return_value=""):
        out = run(buxfer_server.tx_set_transaction(transaction_id="7", description="x"))
    assert out.startswith("🔒")


def test_write_tool_is_marked_destructive():
    tools = {t.name: t for t in run(buxfer_server.mcp.list_tools())}
    hints = tools["txSetTransaction"].annotations
    assert hints.destructive_hint and not hints.read_only_hint
