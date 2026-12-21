"""Reads on the website session, with the public API as the fallback."""
import asyncio
import datetime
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


def run(coro):
    return asyncio.run(coro)


def signed_in(token="test-token"):
    """Patch a website session (and optionally a token) into credentials."""
    return [patch.object(credentials, "get_session", return_value="s=1"),
            patch.object(credentials, "get_token", return_value=token)]


class Ctx:
    def __init__(self, *patches):
        self.patches = [p for group in patches for p in (group if isinstance(group, list) else [group])]

    def __enter__(self):
        return [p.__enter__() for p in self.patches]

    def __exit__(self, *a):
        for p in reversed(self.patches):
            p.__exit__(*a)


ACCOUNTS = [
    {"id": 11, "name": "Everyday Chequing", "typeName": "Checking", "bank": {"name": "Some Bank"},
     "balance": 1234.5, "currency": None, "canSync": True, "lastSynced": "2026-12-18 10:00:00", "status": "active"},
    {"id": 12, "name": "UK Savings", "typeName": "Savings", "bank": {"name": "Other"},
     "balance": "50", "currency": "GBP", "canSync": False, "status": "active"},
]
TAGS = [
    {"id": 1, "name": "Home", "relativeName": "Home", "parentId": None},
    {"id": 2, "name": "Home / Repairs", "relativeName": "Repairs", "parentId": 1},
    {"id": 3, "name": "Cabin / Repairs", "relativeName": "Repairs", "parentId": 4},
]


def web_item(i, **extra):
    return {"id": i, "description": f"Txn {i}", "date": "2026-12-01", "transactionType": "expense",
            "tagNames": ["Home / Repairs"], "status": "cleared", "totalAmount": 4, "amount": -4,
            "account": {"id": 11, "name": "Everyday Chequing"}, "memo": "", "currency": None,
            "isSplit": False, "hasAttachment": False, "isForecastTransaction": False, **extra}


# === routing ===

def test_accounts_from_website_when_signed_in():
    public = AsyncMock(side_effect=AssertionError("public API used"))
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_items", AsyncMock(return_value=ACCOUNTS)),
             patch.object(buxfer_server, "make_buxfer_request", public)):
        out = run(buxfer_server.list_accounts())
    assert "Everyday Chequing (Some Bank)" in out
    assert "Balance: 1,234.50\n" in out and "Last Synced: 2026-12-18" in out
    assert "Balance: 50.00 GBP" in out
    assert "Total" not in out
    assert out.endswith("_Source: Buxfer website_")


def test_expired_session_falls_back_to_public_with_note():
    public = {"response": {"accounts": [{"id": 1, "name": "Checking", "bank": "Bank", "balance": 1}]}}
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_items", AsyncMock(side_effect=buxfer_apix.SessionError("expired"))),
             patch.object(buxfer_server, "make_buxfer_request", AsyncMock(return_value=public))):
        out = run(buxfer_server.list_accounts())
    assert out.startswith("ℹ️ The Buxfer website session has expired")
    assert "Checking (Bank)" in out
    assert out.endswith("_Source: Buxfer public API_")


def test_expired_session_without_token_asks_to_sign_in():
    with Ctx(signed_in(token=""), patch.object(buxfer_apix, "fetch_items", AsyncMock(side_effect=buxfer_apix.SessionError("Session expired. Ask Claude to sign in with sign_in."))) ):
        out = run(buxfer_server.list_tags())
    assert out.startswith("🔒") and "sign_in" in out


def test_no_session_no_token_asks_to_sign_in():
    with patch.object(credentials, "get_session", return_value=""), \
         patch.object(credentials, "get_token", return_value=""):
        out = run(buxfer_server.list_budgets())
    assert out.startswith("🔒") and "sign_in" in out


def test_no_session_uses_public_api():
    public = {"response": {"tags": [{"id": 9, "name": "Food", "parentId": -1}]}}
    with patch.object(credentials, "get_session", return_value=""), \
         patch.object(buxfer_server, "make_buxfer_request", AsyncMock(return_value=public)):
        out = run(buxfer_server.list_tags())
    assert "• Food" in out


def test_reads_are_marked_read_only():
    tools = {t.name: t for t in run(buxfer_server.mcp.list_tools())}
    for name in ("list_accounts", "list_transactions", "list_budgets", "list_tags", "list_rules", "list_repeats"):
        assert tools[name].annotations and tools[name].annotations.read_only_hint, name
    assert not (tools["save_transaction"].annotations and tools["save_transaction"].annotations.read_only_hint)


# === tags, budgets, repeats ===

def test_tags_from_website():
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_items", AsyncMock(return_value=TAGS))):
        out = run(buxfer_server.list_tags())
    assert "(3 total)" in out
    assert "• Home / Repairs\n  ID: 2 | Parent ID: 1" in out
    assert "• Home\n  ID: 1\n" in out


def test_budgets_from_website():
    budget = {"id": 5, "name": "Repairs", "displayName": "Home / Repairs", "isOverlimit": True,
              "amounts": {"budgeted": {"amount": 500}, "activity": {"amount": 650.5}, "available": {"amount": -150.5}}}
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_budgets", AsyncMock(return_value=([budget], [])))):
        out = run(buxfer_server.list_budgets())
    assert "• Home / Repairs\n  Tag ID: 5" in out
    assert "Budgeted: 500.00 | Spent: 650.50 | Available: -150.50" in out
    assert "Over budget" in out


REPEATS = [
    {"id": 1, "description": "Loan interest", "type": "expense", "amount": 120, "periodUnit": "month",
     "periodSize": 1, "startDate": "2026-01-01", "stopDate": None, "nextExecution": "2027-01-01",
     "account": {"name": "Everyday Chequing"}, "tags": [{"name": "Cabin / Loan Interest"}]},
    {"id": 2, "description": "Insurance", "type": "expense", "amount": 90, "periodUnit": "week",
     "periodSize": 2, "startDate": "2026-01-05", "stopDate": "2027-01-05", "accountId": 11, "tags": []},
]


def test_repeats_list_and_search():
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_items", AsyncMock(return_value=REPEATS))):
        out = run(buxfer_server.list_repeats())
        found = run(buxfer_server.list_repeats(search="cabin"))
    assert "Repeats every month from 2026-01-01 | Next: 2027-01-01" in out
    assert "Repeats every 2 weeks from 2026-01-05 until 2027-01-05" in out
    assert "Account: 11" in out
    assert "(1 of 2)" in found and "Insurance" not in found


def test_repeats_without_session():
    with patch.object(credentials, "get_session", return_value=""):
        out = run(buxfer_server.list_repeats())
    assert out.startswith("🔒") and "sign_in" in out


# === transactions ===

def fake_transactions(items, more=False):
    return AsyncMock(return_value=(items, more))


def test_transactions_map_filters_to_website_params():
    fetch = fake_transactions([web_item(1)])
    lists = AsyncMock(side_effect=lambda path, params=None: {"accounts": ACCOUNTS, "tags": TAGS}[path])
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_transactions", fetch),
             patch.object(buxfer_apix, "fetch_items", lists)):
        run(buxfer_server.list_transactions(account_name="everyday chequing", tag_name="Home / Repairs",
                                          month="feb 2024", status="Reconciled", transaction_type="income",
                                          keywords="power bill", match_type="phrase", amount="100",
                                          amount_match=">="))
    params = fetch.call_args.args[0]
    assert params == {"accountId": 11, "tagId": 2, "startDate": "2024-02-01", "endDate": "2024-02-29",
                      "status": "reconciled", "transactionType": 4, "keywords": "power bill",
                      "keywords-matchType": "phrase", "amount": "100", "amount-matchType": "gte"}


def test_untagged_uses_tag_zero():
    fetch = fake_transactions([])
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_transactions", fetch)):
        out = run(buxfer_server.list_transactions(untagged=True))
    assert fetch.call_args.args[0] == {"tagId": 0}
    assert "No transactions found" in out


def test_ambiguous_tag_name_is_an_error():
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_items", AsyncMock(return_value=TAGS))):
        out = run(buxfer_server.list_transactions(tag_name="Repairs"))
    assert "More than one tag" in out


def test_unknown_account_name_is_an_error():
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_items", AsyncMock(return_value=ACCOUNTS))):
        out = run(buxfer_server.list_transactions(account_name="Nope"))
    assert "No account named 'Nope'" in out and "list_accounts" in out


def test_transactions_show_memo_and_hide_forecast():
    items = [web_item(1, memo="https://example.com/receipt", isSplit=True),
             web_item(2, description="Future repeat", isForecastTransaction=True)]
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_transactions", fake_transactions(items))):
        out = run(buxfer_server.list_transactions())
        with_forecast = run(buxfer_server.list_transactions(include_forecast=True))
    assert "• Txn 1 (2026-12-01)" in out
    assert "Amount: -4.00" in out and "Account: Everyday Chequing" in out and "Tags: Home / Repairs" in out
    assert "Memo: https://example.com/receipt" in out and "Flags: split" in out
    assert "Future repeat" not in out
    assert "Future repeat" in with_forecast


def test_transfer_from_website_shows_both_accounts():
    item = web_item(3, transactionType="transfer", totalAmount=10, amount=10,
                    fromAccount={"name": "Chequing"}, toAccount={"name": "Savings"})
    del item["account"]
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_transactions", fake_transactions([item]))):
        out = run(buxfer_server.list_transactions())
    assert "Account: Chequing --> Savings" in out and "Amount: 10.00" in out


def test_paging_and_more_hint():
    fetch = fake_transactions([web_item(i) for i in range(20)], more=True)
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_transactions", fetch)):
        out = run(buxfer_server.list_transactions(limit="15", page="3"))
    assert fetch.call_args.args[1] == 15
    assert fetch.call_args.kwargs["start"] == 41  # 15 rounds up to 2 website pages (20) a tool page
    assert "ask for page=4" in out


def test_limit_is_capped():
    fetch = fake_transactions([])
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_transactions", fetch)):
        run(buxfer_server.list_transactions(limit="100000"))
    assert fetch.call_args.args[1] == buxfer_server.MAX_LIMIT


def test_raw_returns_website_json():
    item = web_item(1, someNewField={"x": 1})
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_transactions", fake_transactions([item]))):
        out = json.loads(run(buxfer_server.list_transactions(raw=True)))
    assert out["transactions"] == [item] and out["more"] is False


def test_bad_match_type():
    with Ctx(signed_in()):
        out = run(buxfer_server.list_transactions(keywords="x", match_type="fuzzy"))
    assert out.startswith("❌") and "match_type" in out


def test_website_only_filters_without_session():
    with patch.object(credentials, "get_session", return_value=""):
        out = run(buxfer_server.list_transactions(keywords="power"))
    assert out.startswith("🔒") and "keywords" in out and "sign_in" in out


def test_month_range():
    today = datetime.date(2026, 12, 19)
    assert buxfer_server.month_range("jan 2024", today) == ("2024-01-01", "2024-01-31")
    assert buxfer_server.month_range("February", today) == ("2026-02-01", "2026-02-28")
    assert buxfer_server.month_range("2024-02", today) == ("2024-02-01", "2024-02-29")
    with pytest.raises(ValueError):
        buxfer_server.month_range("someday", today)


# === buxfer_apix.fetch_transactions ===

def test_fetch_transactions_pages_until_short_page():
    pages = {1: [{"id": i} for i in range(10)], 11: [{"id": i} for i in range(10, 13)]}
    calls = []

    async def fake_get(path, params):
        calls.append(params["navStart"])
        return {"items": pages.get(params["navStart"], [])}

    with patch.object(buxfer_apix, "apix_get", fake_get), patch.object(buxfer_apix, "PAGE_DELAY", 0):
        items, more = run(buxfer_apix.fetch_transactions({"accountId": 1}, 50))
    assert calls == [1, 11] and len(items) == 13 and more is False


def test_fetch_transactions_stops_at_limit():
    calls = []

    async def fake_get(path, params):
        calls.append(params["navStart"])
        return {"items": [{"id": params["navStart"] + i} for i in range(10)]}

    with patch.object(buxfer_apix, "apix_get", fake_get), patch.object(buxfer_apix, "PAGE_DELAY", 0):
        items, more = run(buxfer_apix.fetch_transactions({}, 25, start=21))
    assert calls == [21, 31, 41] and len(items) == 25 and more is True


# === summary ===

def fake_totals(counts):
    """fetch_total stand-in: counts keyed by (accountId or None, status)."""
    calls = []

    async def total(params):
        calls.append(params)
        return counts.get((params.get("accountId"), params["status"]), 0)
    return total, calls


def test_summary_uses_list_totals():
    total, calls = fake_totals({(None, "pending"): 1, (None, "cleared"): 1772})
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_total", total), patch.object(buxfer_apix, "PAGE_DELAY", 0)):
        out = run(buxfer_server.list_transactions(summary=True, month="feb 2024"))
    assert [c["status"] for c in calls] == ["pending", "cleared", "reconciled"]
    assert calls[0]["startDate"] == "2024-02-01"
    assert "| **All** | 1 | 1,772 | 0 | 1,773 |" in out and "by_account=true" in out


def test_summary_by_account_skips_empty_statuses():
    total, calls = fake_totals({(None, "cleared"): 3, ("11", "cleared"): 2, ("12", "cleared"): 1})
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_total", total), patch.object(buxfer_apix, "PAGE_DELAY", 0),
             patch.object(buxfer_apix, "fetch_items", AsyncMock(return_value=ACCOUNTS))):
        out = run(buxfer_server.list_transactions(summary=True, by_account=True, status="Cleared"))
    assert [c.get("accountId") for c in calls] == [None] + [str(a["id"]) for a in ACCOUNTS]
    assert "| Everyday Chequing | 2 | 2 |" in out and "| **All** | 3 | 3 |" in out


def test_summary_by_account_splits_an_account_list():
    total, calls = fake_totals({("11, 12", "cleared"): 3, ("11", "cleared"): 2, ("12", "cleared"): 1})
    with Ctx(signed_in(), patch.object(buxfer_apix, "fetch_total", total), patch.object(buxfer_apix, "PAGE_DELAY", 0),
             patch.object(buxfer_apix, "fetch_items", AsyncMock(return_value=ACCOUNTS))):
        out = run(buxfer_server.list_transactions(summary=True, by_account=True, account_id="11, 12", status="cleared"))
    assert [c["accountId"] for c in calls] == ["11, 12", "11", "12"]
    assert "| Everyday Chequing | 2 | 2 |" in out and "| **All** | 3 | 3 |" in out


def test_summary_refuses_types_it_cannot_filter():
    with Ctx(signed_in()):
        out = run(buxfer_server.list_transactions(summary=True, transaction_type="loan"))
    assert "summary can't filter by type 'loan'" in out


def test_summary_needs_the_website():
    with Ctx(patch.object(credentials, "get_session", return_value=None),
             patch.object(credentials, "get_token", return_value="t")):
        out = run(buxfer_server.list_transactions(summary=True))
    assert "summary need Buxfer's website" in out


@pytest.mark.parametrize("html, want", [
    ('<span class="infoTextContainer">1 - 100 of 4,929</span><tr class="transactionRow">', 4929),
    ('<span>11 - 19 of 19</span>', 19),
    ('<div>No transactions</div>', 0),
])
def test_fetch_total_reads_the_pager(html, want):
    with patch.object(buxfer_apix, "_site_request", AsyncMock(return_value={"status": "OK", "html": html})) as req:
        assert run(buxfer_apix.fetch_total({"status": "cleared"})) == want
    assert req.call_args.args[:2] == ("GET", "/a/transactions")
    assert req.call_args.args[2] == {"status": "cleared", "enableForecast": "false"}


def test_fetch_total_fails_closed_without_a_pager():
    with patch.object(buxfer_apix, "_site_request", AsyncMock(return_value={"status": "OK", "html": '<tr class="transactionRow">'})):
        with pytest.raises(buxfer_apix.BuxferError, match="no total"):
            run(buxfer_apix.fetch_total({}))
