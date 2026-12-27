"""delete_transactions: checks before deleting, confirmation for bulk, and read-back."""
import asyncio
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BUXFER_TOKEN", "test-token")

from buxfer_mcp import apix, credentials, tools

pytestmark = pytest.mark.usefixtures("allow_writes")


def run(coro):
    return asyncio.run(coro)


def txn(i, account=11, **extra):
    return {"id": i, "description": f"Txn {i}", "date": "2026-12-19", "transactionType": "expense",
            "status": "cleared", "totalAmount": 4, "amount": -4, "tagNames": [],
            "account": {"id": account, "name": "Sample Account"}, "isSplit": False, "canEdit": True, **extra}


class Site:
    """Fake website: transactions by id; records deletes; deleted ones read back as deleted."""

    def __init__(self, txns, delete_form_id=None, still_there=False):
        self.txns = {str(t["id"]): t for t in txns}
        self.deleted, self.delete_form_id, self.still_there = [], delete_form_id, still_there

    async def fetch_transaction(self, tid):
        if tid not in self.txns:
            raise apix.RefusedError("Buxfer /apix/transaction returned an error (HTTP 200)")
        return self.txns[tid]

    async def get_form(self, path, params=None):
        tid = str(params["id"])
        if path == "/transaction/delete":
            return "tok", "/w/transaction/delete", {"id": self.delete_form_id or tid, "tid": self.delete_form_id or tid}
        if tid in self.deleted and not self.still_there:
            raise apix.BuxferError("Buxfer returned an error", says="This transaction can not be edited because it has been deleted.")
        return "tok", "/w/transaction/add", {"parentTid": tid}

    async def post_form(self, action, token, fields):
        assert action == "/w/transaction/delete" and token == "tok"
        self.deleted.append(fields["id"])
        return ""

    def patches(self):
        return [patch.object(credentials, "get_session", return_value="s=1"),
                patch.object(apix, "fetch_transaction", self.fetch_transaction),
                patch.object(apix, "get_form", self.get_form),
                patch.object(apix, "post_form", self.post_form)]


def call(site, ids, ctx=None):
    ps = site.patches()
    for p in ps:
        p.start()
    try:
        return run(tools.bulk.delete_transactions(ids, ctx))
    finally:
        for p in reversed(ps):
            p.stop()


def fake_ctx(supports=True, accept=True, confirm=True):
    asked = []

    async def elicit(message, schema):
        asked.append(message)
        if not accept:
            return SimpleNamespace(action="decline", data=None)
        return SimpleNamespace(action="accept", data=schema(confirm=confirm))

    session = SimpleNamespace(check_client_capability=lambda caps: supports)
    return SimpleNamespace(request_context=SimpleNamespace(session=session), elicit=elicit), asked


def test_single_delete_checks_and_reads_back():
    site = Site([txn(7)])
    out = call(site, "7")
    assert site.deleted == ["7"]
    assert out.startswith("🗑️ Deleted 1 transaction (Buxfer can restore them for 45 days)")
    assert '7: 2026-12-19 "Txn 7"' in out and out.endswith("_Source: Buxfer website_")


def test_bulk_delete_asks_in_the_app():
    site = Site([txn(7), txn(8)])
    ctx, asked = fake_ctx()
    out = call(site, "7, 8, 7", ctx)
    assert site.deleted == ["7", "8"] and "Deleted 2 transactions" in out
    assert len(asked) == 1 and "Delete these 2 Buxfer transactions?" in asked[0] and "Txn 8" in asked[0]


@pytest.mark.parametrize("accept, confirm", [(False, True), (True, False)])
def test_bulk_delete_not_confirmed(accept, confirm):
    site = Site([txn(7), txn(8)])
    ctx, _ = fake_ctx(accept=accept, confirm=confirm)
    out = call(site, "7,8", ctx)
    assert site.deleted == [] and "nothing was deleted" in out


def test_bulk_delete_without_elicitation_says_so():
    site = Site([txn(7), txn(8)])
    ctx, asked = fake_ctx(supports=False)
    out = call(site, "7,8", ctx)
    assert site.deleted == ["7", "8"] and asked == []
    assert out.startswith("ℹ️ This app can't show a confirmation dialog")


def test_nothing_deleted_if_any_id_is_missing_or_split():
    site = Site([txn(7), txn(8, isSplit=True), txn(9, canEdit=False)])
    out = call(site, "7,8,9,10")
    assert site.deleted == []
    assert out.startswith("❌ Nothing was deleted")
    assert "8: part of a split" in out and "9: part of a split" in out and "10: not found" in out


def test_a_deleted_transaction_says_so():
    """Buxfer still gives the record, and only its edit form says that it's deleted (live 2026-12-27)."""
    gone = dict(canEdit=False, canDelete=False, canSplit=True)
    site = Site([txn(7, **gone), txn(8, **gone), txn(9, canEdit=False, canDelete=False, canSplit=False)])
    site.deleted = ["7"]
    for tool in (tools.bulk.delete_transactions, tools.bulk.edit_transactions, tools.transactions.save_transaction):
        for tid, why in (("7", "already deleted"), ("8", "doesn't say why"), ("9", "part of a split")):
            out = call(site, tid) if tool is tools.bulk.delete_transactions else edit(site, tool, tid)
            assert out.startswith("❌") and why in out and site.deleted == ["7"]
            assert (why == "part of a split") == ("split" in out)


def edit(site, tool, tid):
    ps = site.patches()
    for p in ps:
        p.start()
    try:
        return run(tool(**{"transaction_ids" if "transactions" in tool.__name__ else "transaction_id": tid}, memo="x"))
    finally:
        for p in reversed(ps):
            p.stop()


def test_policy_checked_before_deleting(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = Site([txn(7), txn(8, account=12)])
    ctx, asked = fake_ctx()
    out = call(site, "7,8", ctx)
    assert site.deleted == [] and asked == [] and "account 12" in out and out.startswith("🔒")


def test_writes_off_refuses(monkeypatch):
    monkeypatch.delenv("BUXFER_WRITES")
    site = Site([txn(7)])
    assert "writes are off" in call(site, "7") and site.deleted == []


def test_wrong_delete_form_fails_closed():
    site = Site([txn(7), txn(8)], delete_form_id="99")
    ctx, _ = fake_ctx()
    out = call(site, "7,8", ctx)
    assert site.deleted == [] and "different transaction" in out and "1 more was not tried" in out


def test_read_back_catches_a_delete_that_did_not_happen():
    site = Site([txn(7)], still_there=True)
    out = call(site, "7")
    assert out.startswith("❌ Stopped after deleting 0 of 1") and "still shows it" in out and "Deleted" not in out


@pytest.mark.parametrize("ids, msg", [("", "at least one"), ("7,abc", "isn't a transaction id"),
                                      (",".join(str(i) for i in range(51)), "At most 50")])
def test_bad_ids(ids, msg):
    assert msg in run(tools.bulk.delete_transactions(ids))


def test_needs_the_website():
    with patch.object(credentials, "get_session", return_value=None):
        assert run(tools.bulk.delete_transactions("7")).startswith("🔒")
