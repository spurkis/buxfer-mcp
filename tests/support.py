"""Helpers that several test files share. A fake Buxfer (`Site`) stays in the test file of the tools it's for."""
import asyncio
import contextlib
import datetime
import inspect
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from mcp.client import Client

from buxfer_mcp import apix, credentials, pacing, server, tools
from buxfer_mcp.app import WRITE

FORM = {f: "" for f in tools.transactions.FORM_FIELDS}  # Buxfer's form for one transaction, empty


def run(coro):
    return asyncio.run(coro)


# One call of every tool that gets as far as asking Buxfer. test_server.py checks that no tool is missing, so a new one
# can't escape the tests that run them all. Everything in Buxfer that they name has the id 7 or the name Sample
CALLS = {
    "sign_in": {}, "list_accounts": {}, "list_transactions": {}, "count_transactions": {}, "list_budgets": {}, "list_tags": {},
    "list_rules": {}, "list_repeats": {}, "check_sync": {}, "list_membership_payments": {},
    "download_membership_invoice": {"invoice_id": "7", "save_to": tempfile.gettempdir()},
    "download_transactions": {"month": "2025-01", "save_to": tempfile.gettempdir()},
    "sync_accounts": {},
    "save_transaction": {"transaction_id": "7", "memo": "x"}, "edit_transactions": {"transaction_ids": ["7"], "memo": "x"},
    "delete_transactions": {"transaction_ids": ["7"]},
    "split_transaction": {"transaction_id": "7", "pieces": [{"amount": 1}, {"amount": 3}]},
    "unsplit_transaction": {"transaction_id": "7"},
    "upload_statement": {"account_id": "7", "content": "x", "file_name": "a.ofx"},
    "save_tag": {"name": "New"}, "delete_tags": {"tags": ["Sample"]},
    "save_rule": {"filters": [{"field": "account", "value": "7"}], "actions": [{"action": "tag_add", "value": "Sample"}]},
    "delete_rules": {"rule_ids": ["7"]},
    "save_repeat": {"description": "New", "amount": 1, "period": "month", "start_date": "2999-01-01", "account_id": "7"},
    "delete_repeat": {"repeat_id": "7", "apply_to": "this_and_future"},
    "save_budget": {"tag": "Sample", "amount": 1, "period": "month", "account_id": "7"},
    "delete_budget": {"tag": "Sample", "apply_to": "whole_budget"},
}
WRITE_TOOLS = sorted(t.name for t in run(server.mcp.list_tools()) if t.annotations == WRITE)


@contextlib.contextmanager
def patched(*patches):
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        yield


def signed_in(cookie="s=1"):
    """A patch: Buxfer's website session. With an empty cookie there's none."""
    return patch.object(credentials, "get_session", return_value=cookie)


def answering(handle):
    """A patch: handle(request), which may be a coroutine function, answers every HTTP request. Each must come through
    the gate that spaces them out (pacing.py)."""
    async def send(_transport, request):
        if not pacing.gate._lock.locked():
            pytest.fail(f"Sent outside the gate: {request.method} {request.url.path}")  # no tool catches this
        response = handle(request)
        if inspect.isawaitable(response):
            response = await response
        response.request = request
        return response
    return patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send)


def call(name, args, patches=()):
    """Call a tool over MCP, as an app does: (text, is_error)."""
    async def go():
        async with Client(server.mcp) as client:
            r = await client.call_tool(name, args)
            return r.content[0].text, bool(r.is_error)
    with patched(*patches):
        return run(go())


def fake_ctx(supports=True, accept=True, confirm=True, during=None):
    """An app with a confirmation dialog, unless supports is off: (ctx, the questions it asked).
    during: a coroutine function that runs while the dialog is open."""
    asked = []

    async def elicit(message, schema):
        asked.append(message)
        if during:
            await during()
        if not accept:
            return SimpleNamespace(action="decline", data=None)
        return SimpleNamespace(action="accept", data=schema(confirm=confirm))
    session = SimpleNamespace(check_client_capability=lambda caps: supports)
    return SimpleNamespace(request_context=SimpleNamespace(session=session), elicit=elicit), asked


def txn(i, account=11, **extra):
    """A transaction as Buxfer's website gives it."""
    return {"id": i, "description": f"Txn {i}", "date": "2026-12-19", "transactionType": "expense",
            "status": "cleared", "totalAmount": 4, "amount": -4, "tagNames": [],
            "account": {"id": account, "name": "Sample Account"}, "isSplit": False, "canEdit": True, **extra}


def ahead(days):
    return (datetime.date.today() + datetime.timedelta(days=days)).isoformat()


def far_site(rows, saved_ids=(9,), lag=0):
    """The website for one create: rows are there already; saving adds one row per id in saved_ids. Keyword
    searches miss them for the first lag looks."""
    rows, posts, looks = list(rows), [], []

    async def fetch_transactions(params, limit, start=1):
        words = set(params.get("keywords", "").lower().split())
        if posts and words:
            looks.append(params)
        return [t for t in rows if params["startDate"] <= t["date"] <= params["endDate"]
                and (words & set(t["description"].lower().split()) and (t["id"] not in saved_ids or len(looks) > lag)
                     if words else t["date"] <= ahead(0))], False

    async def post_form(action, token, fields):
        posts.append(fields)
        day = datetime.datetime.strptime(fields["date"], "%d %b %Y").date().isoformat()
        rows.extend(txn(i, description=fields["description"], date=day) for i in saved_ids)
        return ""

    async def fetch_transaction(tid):
        return next(t for t in rows if t["id"] == tid)

    return posts, [signed_in(),
                   patch.object(apix, "fetch_transactions", fetch_transactions),
                   patch.object(apix, "fetch_transaction", fetch_transaction),
                   patch.object(apix, "get_form", AsyncMock(return_value=("tok", "/w/transaction/add", dict(FORM)))),
                   patch.object(apix, "post_form", post_form)]


def create(patches, days, description="Sample plan"):
    return call("save_transaction", {"description": description, "amount": "4", "account_id": "11", "date": ahead(days)},
                patches)
