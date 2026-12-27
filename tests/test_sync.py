"""sync_accounts and check_sync against a fake Buxfer (docs/ADR/0006-sync-accounts.md, checks 1 to 9). The fake answers
as Buxfer was seen to on 2026-12-25, when one real sync was run."""
import asyncio
import json
import urllib.parse
from html import escape
from unittest.mock import patch

import httpx
import pytest
from mcp.client import Client

from buxfer_mcp import audit, credentials, pacing, server, writes
from buxfer_mcp.tools import sync

START, CONTINUE = "/w/sync/all/start", "/w/sync/all/continue"


def account(i, **extra):
    return {"id": i, "name": f"Sample {i}", "canSync": True, "lastSynced": "2026-12-20 10:00:00", "status": "active", **extra}


class Site:
    """accounts: /apix/accounts. replies: {path: a reply, an exception or a function} in place of the usual one.
    lists: {syncStatus: [([(account id, name)], error)]}."""

    def __init__(self, *accounts):
        self.accounts = list(accounts) or [account(11), account(12), account(13, canSync=False, lastSynced=None)]
        self.progress = {"status": 2, "shouldAutoStart": False, "shouldDisplayProgress": True, "numSyncableAccounts": 2,
                         "numSyncingAccounts": 0, "numSyncedAccounts": 2, "numFailedAccounts": 0, "numChallengeErrors": 0,
                         "numTransactions": 3, "syncEventIds": [1, 2]}
        self.lists, self.replies, self.requests, self.posts = {}, {}, [], []
        self.delay = 0

    def run_sync(self, **extra):
        self.progress = {**self.progress, "status": 1, "numSyncingAccounts": 2, "numSyncedAccounts": 0,
                         "numTransactions": 0, "syncEventIds": [3, 4], **extra}

    def dialog(self, rows):
        body = "".join(
            "<tr><td>" + ", ".join(f'<a class="hyperlink" href="/account?id={i}">{escape(n)}</a>' for i, n in links)
            + f'</td><td><div class="readableText">{escape(error)}</div><a href="/sync?accountId={links[0][0] if links else 0}">Sync</a></td></tr>'
            for links, error in rows)
        return ('<div class="UISyncAllInfo"><table class="UILinkSelector"><tr><td><a href="/x">Failed (9)</a></td></tr></table>'
                f'<table class="UIItemList"><tr><th>Accounts</th><th>Error</th></tr>{body}</table></div>')

    async def handle(self, request):
        path, query = request.url.path, dict(request.url.params)
        self.requests.append(path)
        await asyncio.sleep(self.delay)
        if request.method == "POST":
            form = dict(urllib.parse.parse_qsl((await request.aread()).decode()))
            assert form == {"__authToken": "tok"} and query["__mode"] == "async"
            self.posts.append(path)
        reply = self.replies.get(path)
        reply = reply() if callable(reply) else reply
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, httpx.Response):
            reply.request = request
            return reply
        if reply is None:
            if path == "/apix/accounts":
                reply = {"items": self.accounts}
            elif path == "/tag/add":
                reply = {"status": "OK", "authToken": "tok", "html": '<form action="/w/tag/add"><input name="name"></form>'}
            elif path == "/sync/all/progress":
                reply = {"status": "OK", "mesg": "", "progress": self.progress}
            elif path == "/sync/all/info":
                reply = {"status": "OK", "html": self.dialog(self.lists.get(int(query["syncStatus"]), []))}
            elif path == START:
                self.run_sync()
                reply = {"status": "OK", "progress": self.progress}
            elif path == CONTINUE:
                reply = {"status": "OK", "progress": self.progress}
            else:
                raise AssertionError(path)
        return httpx.Response(200, json=reply, request=request)

    def calls(self, *names):
        """Call these tools at the same moment, as an app does: [(text, is_error)]."""
        site = self

        async def send(transport, request):
            return await site.handle(request)

        async def go():
            async with Client(server.mcp) as client:
                return await asyncio.gather(*(client.call_tool(n, {}) for n in names))
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send), \
             patch.object(credentials, "get_session", return_value="s=1"):
            return [(r.content[0].text, bool(r.is_error)) for r in asyncio.run(go())]

    def sync(self):
        return self.calls("sync_accounts")[0]

    def check(self):
        return self.calls("check_sync")[0]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITES", "sync")


@pytest.fixture
def log(monkeypatch, tmp_path):
    monkeypatch.setenv("BUXFER_AUDIT_LOG", str(tmp_path / "log"))
    return lambda: [json.loads(line) for f in (tmp_path / "log").glob("*") for line in f.read_text("utf-8").splitlines()]


@pytest.fixture
def now(monkeypatch):
    time = [1000.0]
    monkeypatch.setattr(sync, "clock", lambda: time[0])
    return time


# === limits: checks 1 and 2 ===

@pytest.mark.parametrize("writes", ["", "off", "transactions, tags"])
def test_sync_is_its_own_kind_of_write(monkeypatch, writes, log):
    monkeypatch.setenv("BUXFER_WRITES", writes)
    site = Site()
    text, is_error = site.sync()
    assert is_error and text.startswith("🔒") and "BUXFER_WRITES" in text and not site.requests and not log()
    text, is_error = site.check()
    assert not is_error and "completed" in text


@pytest.mark.parametrize("extra", [{}, {"status": "closed"}])
def test_every_account_that_can_sync_must_be_allowed(on, monkeypatch, extra, log):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample 11")
    site = Site(account(11), account(12, **extra), account(13, canSync=False))
    text, is_error = site.sync()
    assert is_error and text.startswith("🔒") and "BUXFER_WRITE_ACCOUNTS" in text and 'Account 12: "Sample 12"' in text
    assert "1 of the 2 accounts" in text and "Account 13" not in text and "Sample 13" not in text and "can't leave any out" in text and not site.posts and not log()


def test_a_refused_account_without_a_name_is_given_by_id(on, monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample 11")
    text, is_error = (site := Site(account(11), account(12), account(14, name=None))).sync()
    assert is_error and "account 12, 14" in text and not site.posts


@pytest.mark.parametrize("bad", [None, "", 0, "x1"])
def test_an_account_without_a_readable_id_is_not_allowed(on, monkeypatch, bad):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample *")
    site = Site(account(11), account(bad, name="Sample 12"))
    text, is_error = site.sync()
    assert is_error and "BUXFER_WRITE_ACCOUNTS" in text and not site.posts


def test_one_that_cannot_sync_need_not_be_allowed(on, monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample 11, 12")
    site = Site()
    assert site.sync()[0].startswith("✅") and site.posts == [START, CONTINUE]


def test_buxfer_counts_more_accounts_than_were_checked(on, monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample *")
    site = Site()
    site.progress["numSyncableAccounts"] = 3
    text, is_error = site.sync()
    assert is_error and "counts 3 accounts" in text and "Buxfer's website should clear it" in text and not site.posts
    site = Site()
    site.replies[START] = lambda: site.run_sync(numSyncableAccounts=3) or {"status": "OK"}
    text, is_error = site.sync()
    assert not is_error and text.startswith("⚠️") and "one outside the limit may be included" in text


def test_without_a_limit_the_count_does_not_matter(on):
    site = Site()
    site.progress["numSyncableAccounts"] = 3
    assert site.sync()[0].startswith("✅")


@pytest.mark.parametrize("limit", ["all", "Sample *"])
@pytest.mark.parametrize("accounts", [
    [account(11), {k: v for k, v in account(12).items() if k != "canSync"}], [account(11), account(12, canSync=1)],
    [account(11), account(12, canSync=None)], [account(11, canSync=False)], [account(11), "odd"]])
def test_what_would_sync_must_be_known(on, monkeypatch, limit, accounts):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", limit)
    site = Site(*accounts)
    text, is_error = site.sync()
    assert is_error and "Nothing was started" in text and not site.posts


# === starting: checks 3 to 7 ===

def test_start(on, log):
    site = Site()
    text, is_error = site.sync()
    assert not is_error and text.startswith("✅ The sync has started: 2 syncing, 0 synced and 0 failed, of 2 accounts.")
    assert "check_sync" in text and "cancel it, in Buxfer" in text and "Source: Buxfer website" in text
    assert site.posts == [START, CONTINUE] and site.requests.count("/sync/all/progress") == 2
    (line,) = log()
    assert line["tool"] == "sync_accounts" and line["accounts"] == 2 and line["result"] == "ok"
    assert line["ids"] == [] and "Sample" not in json.dumps(line)


def test_one_is_running_already(on, log):
    site = Site()
    site.run_sync()
    text, is_error = site.sync()
    assert not is_error and text.startswith("ℹ️ A sync is running already") and "2 syncing" in text
    assert "cancel it, in Buxfer" in text and not site.posts and not log()


def test_two_calls_at_the_same_moment_start_one(on, monkeypatch):
    monkeypatch.setattr(writes, "SAVING", asyncio.Lock())  # it binds to this test's event loop
    site = Site()
    site.delay = 0.01  # so that the calls can overlap
    answers = [t for t, _ in site.calls("sync_accounts", "sync_accounts")]
    assert sorted(a[:1] for a in answers) == sorted(["✅", "ℹ️"[:1]]) and site.posts == [START, CONTINUE]


UNCLEAR = [httpx.ReadTimeout("x"), lambda: httpx.Response(503), lambda: httpx.Response(200, text="<html>"),
           lambda: httpx.Response(302), {"html": "no status"}]


ODD = [*({"status": s, "mesg": "Sample"} for s in (None, "ok", 1, "PENDING", "RUNNING", ["OK"])),
       lambda: httpx.Response(500, json={"status": "ERROR", "mesg": "Sample"}), lambda: httpx.Response(500, json={"status": "OK"})]


@pytest.mark.parametrize("reply", UNCLEAR + ODD)
@pytest.mark.parametrize("shows", [True, False])
def test_an_unclear_start_is_not_sent_again(on, now, monkeypatch, reply, shows, log):
    monkeypatch.setattr(pacing, "BACK_OFF", (0,))
    site = Site()

    def answer():
        if shows:
            site.run_sync()
        return reply() if callable(reply) else reply
    site.replies[START] = answer
    text, is_error = site.sync()
    assert not is_error and text.startswith("⚠️ The sync may or may not have started.") and "Don't start it again" in text
    assert ("a sync running" in text) is shows and ("doesn't show a new sync" in text) is not shows
    assert site.posts == [START] and log()[0]["result"] == "check"
    text, is_error = site.sync()
    assert site.posts == [START]
    if shows:
        assert text.startswith("ℹ️ A sync is running already")
        return
    assert is_error and "can be started in 10 min" in text
    assert "asked for a few minutes ago" in site.check()[0]
    now[0] += 599
    assert site.sync()[1] and site.posts == [START]
    now[0] += 1
    assert "asked for a few minutes ago" not in site.check()[0]
    site.replies.clear()
    assert site.sync()[0].startswith("✅")


@pytest.mark.parametrize("status", [2, 3])
def test_a_sync_that_shows_late_lifts_the_block(on, now, status):
    site = Site()
    site.replies[START] = httpx.ReadTimeout("x")
    assert site.sync()[0].startswith("⚠️") and site.sync()[1] and site.posts == [START]
    site.replies.clear()
    site.run_sync(status=status, syncEventIds=[3, 4])
    assert "asked for a few minutes ago" not in site.check()[0]
    assert site.sync()[0].startswith("✅") and site.posts == [START, START, CONTINUE]


def test_a_refused_start_is_an_error_and_blocks_nothing(on, log):
    site = Site()
    site.replies[START] = {"status": "ERROR", "mesg": "Sample refusal"}
    text, is_error = site.sync()
    assert is_error and "Sample refusal" in text and site.posts == [START] and log()[0]["result"] == "error"
    site.replies.clear()
    assert site.sync()[0].startswith("✅")


def held_back(path, monkeypatch):
    """The gate gives up on this POST before it leaves."""
    real = pacing.write

    async def write(request, limit=None):
        if request.__closure__ and any(c.cell_contents.endswith(path) for c in request.__closure__ if isinstance(c.cell_contents, str)):
            audit.held_back()
            raise pacing.BusyError(429, 60, sent=False, write=True)
        return await real(request, limit)
    monkeypatch.setattr(pacing, "write", write)


def test_a_start_that_never_left_is_an_error(on, monkeypatch, log):
    site = Site()
    with monkeypatch.context() as m:
        held_back(START, m)
        text, is_error = site.sync()
    assert is_error and "wasn't sent" in text and not site.posts and log()[0]["result"] == "not sent"
    assert site.sync()[0].startswith("✅")


@pytest.mark.parametrize("reply", [{"status": "ERROR", "mesg": "Sample refusal"}, "held back", *UNCLEAR[1:],
                                   httpx.ConnectTimeout("x"), httpx.ConnectError("x"), httpx.ReadError("x")])
@pytest.mark.parametrize("shows", [True, False])
def test_an_accepted_start_without_a_clear_continue_is_a_warning(on, monkeypatch, reply, shows, log):
    monkeypatch.setattr(pacing, "BACK_OFF", (0,))
    site = Site()
    if not shows:
        site.replies[START] = {"status": "OK"}
    if reply == "held back":
        held_back(CONTINUE, monkeypatch)
    else:
        site.replies[CONTINUE] = reply
    text, is_error = site.sync()
    assert not is_error and text.startswith("⚠️") and "accepted the start, but its second step" in text
    assert ("a sync running" in text) is shows and "Don't start it again" in text and log()[0]["result"] == "check"
    sent = list(site.posts)
    assert sent == [START] + [CONTINUE] * (reply != "held back")
    text, is_error = site.sync()
    assert site.posts == sent and is_error is not shows


def begun(site, status, events, after=None):
    """Buxfer's reply to the start shows the new sync, and its progress then shows this."""
    def reply():
        site.run_sync(syncEventIds=[])
        shown = site.progress
        site.run_sync(status=status, syncEventIds=events)
        site.replies["/sync/all/progress"] = after
        return {"status": "OK", "progress": shown}
    site.replies[START] = reply


def test_continue_that_is_not_answered_in_time_is_no_trouble_while_it_syncs(on, log):
    """As in the real sync: the start shows it, and continue holds its reply back."""
    site = Site()
    begun(site, 1, [])
    site.replies[CONTINUE] = httpx.ReadTimeout("x")
    text, is_error = site.sync()
    assert not is_error and text.startswith("✅ The sync has started: 2 syncing") and "hasn't answered the second step yet" in text
    assert site.posts == [START, CONTINUE] and log()[0]["result"] == "ok"
    assert site.sync()[0].startswith("ℹ️ A sync is running already") and site.posts == [START, CONTINUE]


@pytest.mark.parametrize("status, after, says", [(0, None, "doesn't show a new sync yet"),
                                                 (1, httpx.ReadTimeout("x"), "couldn't be read afterwards")])
def test_continue_not_answered_and_no_sync_shown_is_a_warning(on, status, after, says, log):
    site = Site()
    begun(site, status, [], after)
    site.replies[CONTINUE] = httpx.ReadTimeout("x")
    text, is_error = site.sync()
    assert not is_error and text.startswith("⚠️") and says in text and "wasn't answered in time" in text
    assert site.posts == [START, CONTINUE] and log()[0]["result"] == "check"
    site.replies.clear()
    site.progress["status"] = 2
    assert site.sync()[1] and site.posts == [START, CONTINUE]


@pytest.mark.parametrize("reply", [None, httpx.ReadTimeout("x")])
@pytest.mark.parametrize("status", [2, 3])
def test_one_that_buxfer_began_and_is_over_needs_no_ids(on, now, reply, status, log):
    site = Site()
    begun(site, status, [])
    site.replies[CONTINUE] = reply
    text, is_error = site.sync()
    assert not is_error and text.startswith("✅ The sync was started. Buxfer shows none running now")
    assert "may still be from the sync before" in text and ("cancelled, " if status == 3 else "completed, ") in text and log()[0]["result"] == "ok"
    assert "what became of it" in site.check()[0]  # it could also be the one before, so another start waits
    assert site.sync()[1] and site.posts == [START, CONTINUE]
    now[0] += 600
    site.replies.clear()
    assert site.sync()[0].startswith("✅")


def test_begun_but_not_continued_says_so(on):
    site = Site()
    begun(site, 2, [])
    site.replies[CONTINUE] = {"status": "ERROR", "mesg": "Sample refusal"}
    text, is_error = site.sync()
    assert not is_error and text.startswith("⚠️ The sync was started, but may not go on.") and "Sample refusal" in text
    assert "may still be from the sync before" in text and "a new sync" not in text


@pytest.mark.parametrize("after", [None, httpx.ReadTimeout("x")])
def test_the_count_in_the_reply_to_the_start_is_checked_too(on, monkeypatch, after):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample *")
    site = Site()
    begun(site, 2, [], after)
    reply = site.replies[START]

    def more():
        body = reply()
        body["progress"]["numSyncableAccounts"] = 3
        return body
    site.replies[START] = more
    site.replies[CONTINUE] = {"status": "OK"}
    text, is_error = site.sync()
    assert not is_error and text.startswith("⚠️") and "counts 3 accounts in this sync, but only 2 were checked" in text


@pytest.mark.parametrize("status", [0, 2, 3])
def test_a_start_reply_with_only_the_last_result_proves_nothing(on, status):
    site = Site()
    site.progress["status"] = status
    site.replies[START] = lambda: {"status": "OK", "progress": site.progress}
    text, is_error = site.sync()
    assert not is_error and text.startswith("⚠️ The sync may or may not have started.") and "doesn't show a new sync" in text
    assert site.sync()[1] and site.posts == [START, CONTINUE]


@pytest.mark.parametrize("progress", [None, "odd", {}, {"status": 1}, {"status": 9}])
def test_a_start_reply_that_does_not_show_the_sync_proves_nothing(on, progress):
    site = Site()
    site.replies[START] = {"status": "OK", "progress": progress}
    text, is_error = site.sync()
    assert not is_error and text.startswith("⚠️ The sync may or may not have started.") and site.posts == [START, CONTINUE]


@pytest.mark.parametrize("reply", [httpx.ReadTimeout("x"), lambda: httpx.Response(302), {"status": "ERROR", "mesg": "Sample"}])
def test_the_progress_cannot_be_read_afterwards(on, reply):
    site = Site()

    def then():
        site.replies["/sync/all/progress"] = reply
        return {"status": "OK"}
    site.replies[CONTINUE] = then
    text, is_error = site.sync()
    assert not is_error and text.startswith("⚠️") and "couldn't be read afterwards" in text
    site.replies.clear()
    site.run_sync(status=2, syncEventIds=[1, 2])  # still the old result
    text, is_error = site.sync()
    assert is_error and "asked for a few minutes ago" in text and site.posts == [START, CONTINUE]


@pytest.mark.parametrize("status, events, ok", [(2, [1, 2], False), (0, [], False), (0, [9], False), (2, [2, 9], True), (3, [9], True)])
def test_accepted_is_not_enough_to_say_it_started(on, status, events, ok):
    site = Site()
    site.replies[START] = lambda: site.run_sync(status=status, syncEventIds=events) or {"status": "OK"}
    text, is_error = site.sync()
    assert not is_error and text.startswith("✅" if ok else "⚠️")
    assert (("new sync that was completed" if status == 2 else "new sync that was cancelled") in text) is ok and site.posts == [START, CONTINUE]


def test_a_slow_sync_shows_at_a_later_look(on):
    site, looks = Site(), []

    def progress():
        looks.append(1)
        if len(looks) == 4:
            site.run_sync()
        return httpx.ReadTimeout("x") if len(looks) == 3 else None
    site.replies.update({START: {"status": "OK"}, "/sync/all/progress": progress})
    assert site.sync()[0].startswith("✅") and len(looks) == 4


def test_a_cancelled_call_still_blocks_the_next_start(on):
    site = Site()
    site.replies[START] = asyncio.CancelledError()

    async def go():
        async def send(transport, request):
            return await site.handle(request)
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send), \
             patch.object(credentials, "get_session", return_value="s=1"), pytest.raises(asyncio.CancelledError):
            await sync.sync_accounts()
    asyncio.run(go())
    site.replies.clear()
    assert site.sync()[1] and site.posts == [START]


@pytest.mark.parametrize("change", [
    {"status": 4}, {"status": None}, {"status": "1"}, {"status": True}, {"numSyncableAccounts": None}, {"numFailedAccounts": -1},
    {"syncEventIds": None}, {"syncEventIds": ["x y"]}])
def test_an_unknown_progress_stops_the_start(on, change):
    site = Site()
    site.progress.update(change)
    for text, is_error in (site.sync(), site.check()):
        assert is_error and f"`{next(iter(change))}`" in text and not site.posts
    site.replies["/sync/all/progress"] = {"status": "OK"}
    assert "there is no `progress`" in site.sync()[0] and not site.posts


# === check_sync: check 8 ===

NOBODY = "No account needs the person"


@pytest.mark.parametrize("status, head", [(0, "No sync is running:"), (1, "A sync is running"), (2, "completed"), (3, "cancelled")])
def test_check_sync_says_where_it_is(status, head):
    site = Site()
    site.progress["status"] = status
    text, is_error = site.check()
    assert not is_error and head in text and "2 synced and 0 failed, of 2 accounts" in text and "Transactions downloaded: 3" in text
    assert NOBODY in text and ("cancel it, in Buxfer" in text) is (status == 1)
    assert "Latest day any account synced: 2026-12-20" in text and "10:00" not in text and not site.posts


def test_check_sync_lists_the_accounts_that_need_the_person():
    site = Site(account(11, lastSynced="2026-10-01 08:00:00"), account(12, lastSynced=None), account(14))
    site.progress.update(numFailedAccounts=2, numChallengeErrors=1)
    site.lists = {4: [([(11, "Sample 11"), (12, "Sample 12")], "Please sync individually.")], 3: [([(14, "Sample 14")], "Enter a code")]}
    text, _ = site.check()
    assert '• "Sample 11" (ID 11), last synced 2026-10-01: "Please sync individually."' in text
    assert '• "Sample 12" (ID 12), last synced unknown: "Please sync individually."' in text
    assert text.index("The bank wants an answer:") < text.index('• "Sample 14" (ID 14)') and '"Enter a code"' in text
    assert "has to sync these in Buxfer" in text and "/sync?" not in text and NOBODY not in text and "⚠️" not in text


def test_an_answer_the_bank_wants_shows_whatever_the_count():
    site = Site()
    site.lists = {3: [([(12, "Sample 12")], "Enter a code")]}
    text, _ = site.check()
    assert '"Sample 12"' in text and "counts 0 accounts where the bank wants an answer, but its list has 1" in text


@pytest.mark.parametrize("reply", [
    {"status": "OK", "html": f'<div class="UISyncAllInfo">{inside}</div>'} for inside in (
        "", "No accounts", '<table class="Other"><tr><td>x</td></tr></table>',
        '<table class="UIItemList"><tr><td><b>Sample 11</b></td><td><p>Enter a code</p></td></tr></table>',
        '<table class="UIItemList"><tr><td><a href="/accounts/11">Sample 11</a></td></tr></table>')] + [
    {"status": "OK", "html": "<p>x</p>"}, {"status": "OK"}, {"status": "ERROR", "mesg": "Sample"},
                                   httpx.ReadTimeout("x")])
def test_a_list_that_cannot_be_read_is_not_an_empty_one(reply):
    site = Site()
    site.replies["/sync/all/info"] = reply
    text, is_error = site.check()
    assert not is_error and text.count("so some may be missing here") == 2 and NOBODY not in text


def test_a_shorter_list_and_a_row_without_an_account():
    site = Site()
    site.progress["numFailedAccounts"] = 2
    assert "counts 2 accounts that failed, but its list has 0" in site.check()[0]
    site.lists = {4: [([(11, "Sample 11")], "x"), ([], "Something failed")]}
    text, _ = site.check()
    assert "accounts that failed couldn't be read" in text and NOBODY not in text


def test_both_need_the_website(on):
    for name in ("sync_accounts", "check_sync"):
        site = Site()

        async def go():
            async with Client(server.mcp) as client:
                return (await client.call_tool(name, {})).content[0].text
        with patch.object(credentials, "get_session", return_value=""), patch.object(credentials, "get_token", return_value="t"):
            assert asyncio.run(go()).startswith("🔒")
        site.replies["/apix/accounts"] = site.replies["/sync/all/progress"] = lambda: httpx.Response(302)
        text, is_error = site.calls(name)[0]
        assert is_error and text.startswith("🔒") and "sign_in" in text
