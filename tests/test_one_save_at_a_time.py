"""Saves that overlap, and saves that skipped the write policy. See docs/design.md, "Safeguards for destructive actions"."""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from buxfer_mcp import apix, app, audit, credentials, pages, server, tools, write_policy, writes  # server registers the tools
from test_website_bulk_split import Site as Transactions, txn
from test_website_tags_rules import RA, RF, Site as Rules

SIGNED_IN = patch.object(credentials, "get_session", return_value="s=1")


@pytest.fixture(autouse=True)
def fresh_lock(allow_writes, monkeypatch):
    monkeypatch.setattr(writes, "SAVING", asyncio.Lock())  # it belongs to one test's event loop


def slow(site):
    """The fake website's patches, with a pause around each request, so that overlapping calls take turns at every step."""
    def paused(fn):
        async def call(*args, **kwargs):
            await asyncio.sleep(0)
            result = await fn(*args, **kwargs)
            await asyncio.sleep(0)
            return result
        return call
    found = [SIGNED_IN]
    for name in ("fetch_transaction", "fetch_items", "fetch_rules", "get_form", "get_form_page", "post_for_form", "post_form"):
        if hasattr(site, name):
            found.append(patch.object(apix, name, paused(getattr(site, name))))
    return found


def run(site, main):
    patches = slow(site)
    for p in patches:
        p.start()
    try:
        return asyncio.run(asyncio.wait_for(main(), 5))
    finally:
        for p in reversed(patches):
            p.stop()


def dialog(during=None, confirm=True):
    """An app with a confirmation dialog. during: coroutine function that runs while it's open."""
    asked = []

    async def elicit(message, schema):
        asked.append(message)
        if during:
            await during()
        return SimpleNamespace(action="accept", data=schema(confirm=confirm))
    session = SimpleNamespace(check_client_capability=lambda caps: True)
    return SimpleNamespace(request_context=SimpleNamespace(session=session), elicit=elicit), asked


# === Two saves at once ===

def test_two_saves_to_one_transaction_keep_both_changes():
    site = Transactions([txn(7)])

    async def both():
        return await asyncio.gather(tools.transactions.save_transaction(transaction_id="7", memo="from the first"),
                                    tools.bulk.edit_transactions(["7"], status="pending"))
    answers = run(site, both)
    assert all(a.startswith("✅") for a in answers), answers
    assert (site.txns["7"]["memo"], site.txns["7"]["status"]) == ("from the first", "pending")


def test_two_rules_created_at_once_are_told_apart():
    site = Rules()

    def rule(text):
        return tools.rules.save_rule([RF(field="description", value=text)], [RA(action="tag_add", value="Other")])

    async def both():
        return await asyncio.gather(rule("one"), rule("two"))
    answers = run(site, both)
    assert all(a.startswith("✅ Created") for a in answers), answers
    assert len(site.rules) == 4


# One call for each write tool, with arguments that get as far as Buxfer
CALLS = {
    "save_transaction": {"transaction_id": "7", "memo": "x"}, "delete_transactions": {"transaction_ids": ["7"]},
    "edit_transactions": {"transaction_ids": ["7"], "memo": "x"}, "unsplit_transaction": {"transaction_id": "7"},
    "split_transaction": {"transaction_id": "7", "pieces": [{"amount": 1}, {"amount": 2}]},
    "upload_statement": {"account_name": "Sample", "content": "x", "file_name": "a.ofx"},
    "save_tag": {"name": "Sample"}, "delete_tags": {"tags": ["Sample"]}, "delete_rules": {"rule_ids": ["1"]},
    "save_rule": {"filters": [{"field": "description", "value": "x"}], "actions": [{"action": "tag_add", "value": "Sample"}]},
    "save_repeat": {"repeat_id": "1", "apply_to": "this_and_future", "amount": 1},
    "delete_repeat": {"repeat_id": "1", "apply_to": "this_and_future"},
    "save_budget": {"tag": "Sample", "amount": 1, "period": "month"},
    "delete_budget": {"tag": "Sample", "apply_to": "whole_budget"}, "sync_accounts": {},
}


def test_every_write_tool_waits_for_the_save_before_it():
    """Goes by the tools' own annotations, so a new write tool that isn't in CALLS, or that doesn't wait, fails here."""
    sent = []

    async def send(transport, request):
        sent.append(request.url.path)
        return httpx.Response(500, request=request)

    async def main():
        listed = {t.name for t in await app.mcp.list_tools() if t.annotations == app.WRITE}
        assert listed == set(CALLS)
        for name, arguments in CALLS.items():
            await writes.SAVING.acquire()
            call = asyncio.create_task(app.mcp.call_tool(name, arguments))
            await asyncio.sleep(0.01)
            assert not call.done() and not sent, f"{name} didn't wait"
            writes.SAVING.release()
            await call
            assert sent and not writes.SAVING.locked(), name
            sent.clear()
    with SIGNED_IN, patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
        asyncio.run(main())


# === While a dialog waits for the person ===

def test_a_waiting_dialog_holds_up_no_other_save():
    site = Transactions([txn(7), txn(8), txn(9)])
    others = []

    async def other():
        others.append(await tools.bulk.edit_transactions(["9"], memo="saved meanwhile"))
    ctx, asked = dialog(other)
    out = run(site, lambda: tools.bulk.edit_transactions(["7", "8"], description="New", ctx=ctx))
    assert others[0].startswith("✅") and site.txns["9"]["memo"] == "saved meanwhile"
    assert out.startswith("✅ Changed 2") and len(asked) == 1


@pytest.mark.parametrize("write", [
    lambda ctx: tools.bulk.delete_transactions(["7", "8"], ctx=ctx),
    lambda ctx: tools.bulk.edit_transactions(["7", "8"], memo="x", ctx=ctx)])
def test_what_the_person_said_yes_to_must_still_be_so(write):
    site = Transactions([txn(7), txn(8)])

    async def other():
        assert (await tools.bulk.edit_transactions(["8"], description="Another thing")).startswith("✅")
    out = run(site, lambda: write(dialog(other)[0]))
    assert out.startswith("❌") and "aren't as shown" in out and "Nothing was" in out
    assert len(site.posts) == 1  # only the other save


def test_the_limits_are_checked_again_after_a_dialog_with_another_save(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = Transactions([txn(7), txn(8)])

    async def other():
        assert (await tools.bulk.edit_transactions(["7"], memo="x")).startswith("✅")
        site.txns["8"]["account"] = {"id": 12, "name": "Sample Account"}  # looks the same in the dialog
    out = run(site, lambda: tools.bulk.delete_transactions(["7", "8"], ctx=dialog(other)[0]))
    assert out.startswith("🔒") and len(site.posts) == 1


@pytest.mark.parametrize("delete, other", [
    (lambda ctx: tools.rules.delete_rules(["500", "501"], ctx=ctx), lambda: tools.rules.delete_rules(["501"])),
    (lambda ctx: tools.tags.delete_tags(["2", "3"], ctx=ctx), lambda: tools.tags.delete_tags(["3"]))])
def test_rules_and_tags_are_looked_up_again_too(delete, other):
    site = Rules()

    async def during():
        assert (await other()).startswith("🗑️")
    out = run(site, lambda: delete(dialog(during)[0]))
    assert out.startswith("❌") and len(site.posts) == 1


def test_without_another_save_nothing_is_read_twice():
    site = Transactions([txn(7), txn(8)])
    reads, fetch = [], site.fetch_transaction

    async def counted(tid):
        reads.append(tid)
        return await fetch(tid)
    site.fetch_transaction = counted
    assert run(site, lambda: tools.bulk.edit_transactions(["7", "8"], memo="x", ctx=dialog()[0])).startswith("✅")
    assert reads == ["7", "8", "7", "8"]  # before, and the read-back


def test_a_no_answers_at_once_while_another_save_runs():
    site = Transactions([txn(7), txn(8)])

    async def main():
        held = []

        async def other_starts():
            await writes.SAVING.acquire()
            held.append(True)
        out = await tools.bulk.delete_transactions(["7", "8"], ctx=dialog(other_starts, confirm=False)[0])
        assert held and writes.SAVING.locked()  # still the other's
        return out
    assert "Not confirmed" in run(site, main) and site.posts == []


@pytest.mark.parametrize("dialog_first", [False, True])
def test_a_call_cancelled_while_it_waits_leaves_the_lock_to_its_holder(dialog_first):
    site = Transactions([txn(7), txn(8)])

    async def main():
        async def other_starts():
            await writes.SAVING.acquire()
        if not dialog_first:
            await other_starts()
        call = asyncio.create_task(tools.bulk.delete_transactions(["7", "8"], ctx=dialog(other_starts)[0]))
        await asyncio.sleep(0.05)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert writes.SAVING.locked()
        writes.SAVING.release()
        return await tools.bulk.edit_transactions(["7"], memo="after")
    assert run(site, main).startswith("✅")


@pytest.mark.parametrize("dialog_first", [False, True])
def test_a_save_that_waits_too_long_gives_up_and_never_runs(dialog_first, monkeypatch):
    monkeypatch.setattr(writes, "MAX_QUEUE", 0.01)
    site = Transactions([txn(7), txn(8)])

    async def main():
        async def other_starts():
            await writes.SAVING.acquire()
        if not dialog_first:
            await other_starts()
        out = await tools.bulk.delete_transactions(["7", "8"], ctx=dialog(other_starts)[0])
        assert writes.SAVING.locked()  # still the other's
        writes.SAVING.release()
        await asyncio.sleep(0.02)
        assert site.posts == [] and not writes.SAVING.locked()
        return out
    out = run(site, main)
    assert out.startswith("❌") and "nothing was saved" in out


# === A write without a check of the write policy ===

SENDS = {
    "form": lambda: apix.post_form("/w/transaction/add", "t", {}),
    "form, whole answer": lambda: apix.post_form_body("/w/upload", "t", {}),
    "bulk action": lambda: apix.post_for_form("/w/transaction/bulk/action", "t", {}),
    "file": lambda: pages.upload.upload_file("a.ofx", b"x"),
    "sync": lambda: pages.sync.start_sync("t"),
    "sync, second step": lambda: pages.sync.continue_sync("t"),
}


def forgetful(monkeypatch, work):
    """A tool that is made of work alone, and what reaches Buxfer."""
    sent = []

    async def send(transport, request):
        sent.append(request.method)
        return httpx.Response(200, json={"status": "OK", "html": "", "authToken": "t"}, request=request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.setattr(app.mcp, "tool", lambda **_: lambda call: calls.append(call))
    calls = []

    async def forgets() -> str:
        async def go():
            audit.write(["7"])
            await work()
            return "sent"
        return await writes.save(go, "testing")
    app.tool(name="forgets", title="", annotations=app.WRITE)(forgets)
    app.ARGUMENTS.pop("forgets")
    return calls[0], sent


@pytest.mark.parametrize("how", SENDS)
@pytest.mark.parametrize("setting", ["off", "on"])
def test_a_tool_that_forgot_the_check_sends_nothing(monkeypatch, how, setting):
    monkeypatch.setenv("BUXFER_WRITES", setting)
    call, sent = forgetful(monkeypatch, SENDS[how])
    results = []
    monkeypatch.setattr(audit, "_save", lambda entry: results.append(entry.result) or True)
    with SIGNED_IN:
        answer = asyncio.run(call())
    assert answer.is_error and answer.content[0].text.startswith("🔒") and "nothing was sent" in answer.content[0].text
    assert sent == [] and results == ["not sent"]


def test_a_check_counts_for_its_own_call_only(monkeypatch):
    check = [True]

    async def work():
        if check:
            write_policy.check_on(check.pop() and "transactions")
        await apix.post_form("/w/transaction/add", "t", {})
    call, sent = forgetful(monkeypatch, work)

    async def twice():
        return await call(), await call()
    with SIGNED_IN:
        first, second = asyncio.run(twice())
    assert "sent" in first and second.is_error and sent == ["POST"]


def test_a_check_that_refuses_is_no_check(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITES", "tags")

    async def work():
        with pytest.raises(write_policy.PolicyError):
            write_policy.check_on("transactions")
        await apix.post_form("/w/transaction/add", "t", {})
    call, sent = forgetful(monkeypatch, work)
    with SIGNED_IN:
        assert asyncio.run(call()).is_error and sent == []
