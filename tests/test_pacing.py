"""The gate every request to Buxfer goes through (pacing.py): spacing, back-off, and never sending a write
twice. Buxfer and the clock are both fake, so nothing here waits."""
import ast
import asyncio
import tempfile
import datetime
import pathlib
from email.utils import format_datetime
from unittest.mock import AsyncMock, patch

import httpx
import pytest

import buxfer_mcp
from buxfer_mcp import apix, audit, credentials, pacing, public_api, tools, writes

from test_after_sending import Buxfer
from test_website_deletes import Site as DeleteSite, txn
from test_hardening import call, log  # noqa: F401 (log is a fixture)

REAL_SLEEP = asyncio.sleep


class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    async def sleep(self, seconds):
        self.slept.append(round(seconds, 3))
        self.now += seconds
        await REAL_SLEEP(0)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(pacing, "clock", lambda: c.now)
    monkeypatch.setattr(pacing, "sleep", c.sleep)
    monkeypatch.setattr(pacing, "READ_DELAY", 0.1)
    monkeypatch.setattr(pacing, "WRITE_DELAY", 0.5)
    return c


class Server:
    """Answers with the given replies in turn (a status, or (status, Retry-After)), then with 200."""

    def __init__(self, clock, *replies, takes=0):
        self.clock, self.replies, self.takes, self.sent, self.at_once = clock, list(replies), takes, [], 0

    async def __call__(self):
        self.at_once += 1
        assert self.at_once == 1, "two requests at once"
        self.sent.append(round(self.clock.now, 3))
        await REAL_SLEEP(0)
        self.clock.now += self.takes
        self.at_once -= 1
        reply = self.replies.pop(0) if self.replies else 200
        if isinstance(reply, Exception):
            raise reply
        status, wait = reply if isinstance(reply, tuple) else (reply, None)
        return httpx.Response(status, headers={"retry-after": wait} if wait is not None else {})


def run(coro):
    return asyncio.run(coro)


# --- spacing ---

def test_real_delays_are_the_agreed_ones():
    source = pathlib.Path(pacing.__file__).read_text("utf-8")
    assert "\nREAD_DELAY = 0.1 " in source and "\nWRITE_DELAY = 0.5 " in source


def test_a_gap_follows_each_request(clock):
    site = Server(clock, takes=1)

    async def go():
        await pacing.read(site)
        await pacing.write(site)
        await pacing.read(site)
    run(go())
    assert site.sent == [0, 1.1, 2.6]  # 0.1 s after the read's answer, 0.5 s after the write's


def test_no_wait_when_the_gap_has_passed(clock):
    site = Server(clock)

    async def go():
        await pacing.read(site)
        clock.now += 5
        await pacing.read(site)
    run(go())
    assert clock.slept == []


def test_requests_at_once_share_one_pace(clock):
    site = Server(clock)

    async def go():
        await asyncio.gather(*(pacing.read(site) for _ in range(4)))
    run(go())
    assert site.sent == [0, 0.1, 0.2, 0.3]


@pytest.mark.parametrize("raw, read, write", [("", 0.1, 0.5), ("3", 3, 3), ("0.3", 0.3, 0.5), ("0", 0.1, 0.5)])
def test_the_delay_setting_only_slows_down(clock, monkeypatch, raw, read, write):
    monkeypatch.setenv("BUXFER_REQUEST_DELAY", raw)
    assert (pacing.request_delay(False), pacing.request_delay(True)) == (read, write)


@pytest.mark.parametrize("raw, delay", [("slow", 0.1), ("-1", 0.1), ("nan", 0.1), ("inf", 5), ("60", 5)])
def test_a_bad_delay_setting_is_replaced_and_warned_about_once(clock, monkeypatch, caplog, raw, delay):
    pacing._slowdown.cache_clear()
    monkeypatch.setenv("BUXFER_REQUEST_DELAY", raw)
    assert [pacing.request_delay(False) for _ in range(3)] == [delay] * 3
    assert caplog.text.count("BUXFER_REQUEST_DELAY") == 1


# --- back-off ---

@pytest.mark.parametrize("status", [429, 503])
def test_a_read_is_retried_after_2_4_and_8_seconds(clock, status):
    site = Server(clock, status, status, status)
    assert run(pacing.read(site)).status_code == 200
    assert site.sent == [0, 2, 6, 14]


def test_a_read_gives_up_after_three_retries(clock):
    site = Server(clock, *[429] * 9)
    with pytest.raises(pacing.BusyError, match="HTTP 429.*at least 8 s"):
        run(pacing.read(site))
    assert len(site.sent) == 4


def test_back_off_starts_again_after_a_good_answer(clock):
    site = Server(clock, 429, 200, 429)

    async def go():
        await pacing.read(site)
        await pacing.read(site)
    run(go())
    assert site.sent == [0, 2, 2.1, 4.1]


def test_other_errors_are_not_retried(clock):
    site = Server(clock, 500)
    assert run(pacing.read(site)).status_code == 500
    assert len(site.sent) == 1


def test_it_waits_as_long_as_buxfer_asks(clock):
    site = Server(clock, (429, "7"))
    run(pacing.read(site))
    assert site.sent == [0, 7]


def test_retry_after_forms():
    def asked(value):
        return pacing.retry_after(httpx.Response(429, headers={"retry-after": value}))
    soon = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=20)
    assert asked(" 12 ") == 12
    assert 18 <= asked(format_datetime(soon, usegmt=True)) <= 20
    assert asked("99999999") == asked("Fri, 31 Dec 2999 23:59:59 GMT") == pacing.MAX_PAUSE
    for useless in ("", "0", "-5", "soon", "1.5", "nan", "9" * 5000, "Mon, 01 Jan 2001 00:00:00 GMT"):
        assert asked(useless) is None
    assert pacing.retry_after(httpx.Response(429)) is None


def test_a_pause_holds_up_every_call(clock):
    site = Server(clock, (429, "10"))

    async def go():
        await asyncio.gather(*(pacing.read(site) for _ in range(3)))
    run(go())
    assert site.sent == [0, 10, 10.1, 10.2]


def test_a_long_pause_stops_the_call_and_the_next_ones_at_once(clock):
    site = Server(clock, (503, "120"))

    async def go():
        with pytest.raises(pacing.BusyError, match="HTTP 503.*at least 120 s"):
            await pacing.read(site)
        clock.now += 20
        with pytest.raises(pacing.BusyError, match="at least 100 s") as e:
            await pacing.write(site)
        assert not e.value.sent and "wasn't sent" in str(e.value)
        assert len(site.sent) == 1 and clock.slept == []
        clock.now += 100
        assert (await pacing.read(site)).status_code == 200
    run(go())


def test_pauses_add_up_over_one_tool_call(clock):
    """20 s then 20 s is too long for one call, but not for two."""
    async def go(one_call):
        pacing.gate = pacing.Gate()
        site = Server(clock, (429, "20"), 200, (429, "20"))
        if one_call:
            with pacing.tool_call():
                await pacing.read(site)
                await pacing.read(site)
        else:
            for _ in range(2):
                with pacing.tool_call():
                    await pacing.read(site)
    with pytest.raises(pacing.BusyError):
        run(go(True))
    run(go(False))


def test_pauses_met_by_other_calls_are_not_counted(clock):
    """A call left open at a confirmation dialog while others wait for Buxfer keeps its own 30 s."""
    site = Server(clock, (429, "20"), 200, (429, "15"))

    async def other():
        with pacing.tool_call():
            await pacing.read(site)

    async def go():
        with pacing.tool_call():
            await asyncio.create_task(other())
            assert (await pacing.read(site)).status_code == 200
    run(go())


def test_a_write_is_never_sent_twice(clock):
    site = Server(clock, 429)
    with pytest.raises(pacing.BusyError) as e:
        run(pacing.write(site))
    assert e.value.sent and len(site.sent) == 1


def test_a_write_waits_out_a_short_pause_then_goes_once(clock):
    site = Server(clock, (429, "5"))

    async def go():
        with pytest.raises(pacing.BusyError):
            await pacing.write(site)
        await pacing.write(site)
    run(go())
    assert site.sent == [0, 5]


# --- the gate is always freed ---

def test_an_error_frees_the_gate(clock):
    site = Server(clock, httpx.ReadTimeout("slow"))

    async def go():
        with pytest.raises(httpx.ReadTimeout):
            await pacing.write(site)
        await pacing.read(site)
    run(go())
    assert site.sent == [0, 0.5]  # it may have reached Buxfer, so the gap still counts


@pytest.mark.parametrize("cancel_during", ["request", "pause", "queue"])
def test_a_cancelled_call_frees_the_gate(clock, cancel_during, monkeypatch):
    async def go():
        site, stuck = Server(clock), asyncio.Event()

        async def hang(*_):
            stuck.set()
            await asyncio.Event().wait()
        if cancel_during == "pause":
            pacing.gate._pause_until = 5
            monkeypatch.setattr(pacing, "sleep", hang)
            victim = asyncio.create_task(pacing.read(site))
        else:
            victim = asyncio.create_task(pacing.read(hang))
        await stuck.wait()
        if cancel_during == "queue":
            holder, victim = victim, asyncio.create_task(pacing.read(site))
            await REAL_SLEEP(0)
        victim.cancel()
        with pytest.raises(asyncio.CancelledError):
            await victim
        if cancel_during == "queue":
            holder.cancel()
        monkeypatch.setattr(pacing, "sleep", clock.sleep)
        assert (await asyncio.wait_for(pacing.read(site), 1)).status_code == 200
        assert len(site.sent) == 1
    run(go())


# --- a stalled Buxfer (these use real time, with the limits cut to a fraction of a second) ---

async def never():
    await asyncio.Event().wait()


async def trickle():
    """Something arrives often enough that httpx's own timeout would never fire."""
    while True:
        await REAL_SLEEP(0.005)


@pytest.mark.parametrize("stall", [never, trickle])
def test_a_stalled_request_is_cut_off_and_frees_the_gate(monkeypatch, stall):
    monkeypatch.setattr(pacing, "REQUEST_LIMIT", 0.05)

    async def go():
        with pytest.raises(httpx.ReadTimeout):
            await asyncio.wait_for(pacing.read(stall), 2)
        assert not pacing.gate._lock.locked()
    run(go())


def test_an_upload_gets_longer(monkeypatch):
    monkeypatch.setattr(pacing, "REQUEST_LIMIT", 0.01)

    async def slow():
        await REAL_SLEEP(0.05)
        return httpx.Response(200)
    assert run(pacing.write(slow, limit=5)).status_code == 200


@pytest.mark.parametrize("send, unsent", [(pacing.read, False), (pacing.write, True)])
def test_the_queue_behind_a_stalled_request_gives_up(monkeypatch, send, unsent):
    monkeypatch.setattr(pacing, "MAX_QUEUE", 0.05)
    sent = []

    async def request():
        sent.append(1)
        return httpx.Response(200)

    async def go():
        holder = asyncio.create_task(pacing.read(never))
        await REAL_SLEEP(0)
        results = await asyncio.wait_for(asyncio.gather(*(send(request) for _ in range(3)), return_exceptions=True), 2)
        for e in results:
            assert isinstance(e, pacing.BusyError) and not e.sent and ("wasn't sent" in str(e)) is unsent
            assert "still waiting for an answer" in str(e) and "HTTP" not in str(e)
        assert sent == []
        holder.cancel()
        await asyncio.gather(holder, return_exceptions=True)
        assert (await asyncio.wait_for(send(request), 2)).status_code == 200  # no turn was lost
    run(go())


# --- every request goes through it ---

def test_every_request_in_the_code_goes_through_the_gate():
    """Each client.get/post/request must be the body of a lambda handed to pacing."""
    found = 0
    for path in pathlib.Path(buxfer_mcp.__file__).parent.rglob("*.py"):
        tree = ast.parse(path.read_text("utf-8"))
        gated = {id(n.args[0].body) for n in ast.walk(tree) if isinstance(n, ast.Call) and n.args
                 and isinstance(n.args[0], ast.Lambda)
                 and ast.unparse(n.func) in ("pacing.read", "pacing.write", "send")}
        # A streamed one is read whole inside the gate, by the helper that wraps it
        gated |= {id(n.args[0]) for n in ast.walk(tree) if isinstance(n, ast.Call) and id(n) in gated and n.args
                  and ast.unparse(n.func) == "_read_capped"}
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and ast.unparse(n.func.value) in ("client", "httpx"):
                if n.func.attr in ("get", "post", "put", "patch", "delete", "request", "send", "stream"):
                    found += 1
                    assert id(n) in gated, f"{path.name}:{n.lineno} skips the gate"
    assert found == 8


# --- the tools, over a fake Buxfer that answers HTTP requests ---

class BusyBuxfer(Buxfer):
    """Says it's busy at one step: post, list (the read-back) or before (the reads before the save)."""

    def __init__(self, step, status=429, wait=None, times=99):
        super().__init__(step)
        self.step, self.status, self.wait, self.times = step, status, wait, times
        self.posts = 0

    def fail(self, request):
        if self.times <= 0:
            return httpx.Response(200, json={"items": self.rows})
        self.times -= 1
        return httpx.Response(self.status, headers={"retry-after": self.wait} if self.wait else {}, text="<html>Busy</html>")

    async def handle(self, transport, request):
        assert pacing.gate._lock.locked(), "sent outside the gate"
        self.posts += request.method == "POST"
        if self.step == "before" and not self.rows and self.times > 0 and request.url.path == "/apix/transactions":
            return self.fail(request)
        return await super().handle(transport, request)


@pytest.mark.usefixtures("allow_writes")
class TestSave:
    @pytest.mark.parametrize("status", [429, 503])
    def test_a_busy_answer_to_the_save_says_it_may_be_saved(self, clock, log, status):
        site = BusyBuxfer("post", status)
        text, is_error = site.create()
        assert is_error and "may or may not have gone through" in text and "before sending it again" in text
        assert f"HTTP {status}" in text and 'keywords "Private words"' in text and "wasn't sent" not in text
        assert site.posts == 1 and site.public == 0
        assert log()[0]["result"] == "error"

    def test_a_busy_answer_to_the_public_api_save_says_the_same(self, clock):
        site = BusyBuxfer("post")

        async def handle(transport, request):
            site.posts += 1
            return site.fail(request)
        site.handle = handle
        text, is_error = site.create(session="")
        assert is_error and "may have been saved" in text and "made-up-token" not in text and site.posts == 1

    def test_busy_before_the_save_saves_nothing(self, clock):
        site = BusyBuxfer("before", wait="300")
        text, is_error = site.create()
        assert is_error and "at least 300 s" in text and "may" not in text
        assert site.posts == 0 and len(site.requests) == 0 and site.public == 0

    @pytest.mark.parametrize("session", ["s=1", ""])
    def test_a_stalled_save_says_it_may_be_saved(self, monkeypatch, log, session):
        monkeypatch.setattr(pacing, "REQUEST_LIMIT", 0.1)
        site = BusyBuxfer(None)
        real = site.handle

        async def handle(transport, request):
            r = await real(transport, request)
            if request.method == "POST":
                await never()
            return r
        site.handle = handle
        text, is_error = site.create(session=session)
        assert is_error and "ReadTimeout" in text and "before sending it again" in text and "wasn't sent" not in text
        assert ("may or may not have gone through" if session else "may have been saved") in text
        assert site.posts == 1 and log()[0]["result"] == "error" and not pacing.gate._lock.locked()

    def test_a_public_api_save_held_back_says_it_was_not_sent(self, clock, log):
        site = BusyBuxfer(None)
        pacing.gate._pause_until, pacing.gate._status = 300, 429
        text, is_error = site.create(session="")
        assert is_error and "This change wasn't sent" in text and "may have been saved" not in text
        assert site.posts == 0 and log()[0]["result"] == "not sent"

    def test_a_save_held_back_at_the_gate_says_it_was_not_sent(self, clock, log):
        """Another call meets a busy Buxfer after this one has read the form."""
        site = BusyBuxfer(None)
        real = site.handle

        async def handle(transport, request):
            r = await real(transport, request)
            if request.url.path == "/transaction/add":
                pacing.gate._pause_until, pacing.gate._status = clock.now + 300, 429
            return r
        site.handle = handle
        text, is_error = site.create()
        assert is_error and "This change wasn't sent" in text and "may or may not" not in text
        assert site.posts == 0 and site.public == 0 and log()[0]["result"] == "not sent"

    def test_busy_during_the_read_back_is_a_warning(self, clock, log):
        site = BusyBuxfer("list")
        text, is_error = site.create()
        assert not is_error and text.startswith("⚠️ Buxfer accepted this") and "Don't send it again" in text
        assert site.posts == 1 and log()[0]["result"] == "check"

    def test_a_short_pause_during_the_read_back_is_waited_out(self, clock):
        site = BusyBuxfer("list", times=2)
        text, is_error = site.create()
        assert not is_error and text.startswith("✅") and "ID: 9" in text and site.posts == 1

    def test_the_save_lock_and_the_gate_are_both_freed(self, clock):
        """Two saves and a read at once, the first save meeting a busy Buxfer: all finish, and nothing stays held."""
        site = BusyBuxfer("post", times=1)

        async def send(transport, request):
            r = await site.handle(transport, request)
            r.request = request
            return r

        async def go():
            save = dict(description="Sample", amount="4", account_id="11", date="2026-01-05")
            site.days = -1
            return await asyncio.wait_for(asyncio.gather(
                tools.transactions.save_transaction(**save), tools.transactions.save_transaction(**save),
                tools.transactions.list_transactions()), 5)
        with patch.object(writes, "SAVING", asyncio.Lock()), \
             patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send), \
             patch.object(credentials, "get_session", return_value="s=1"):
            first, _, listed = run(go())
            assert not writes.SAVING.locked() and not pacing.gate._lock.locked()
        assert "may or may not have gone through" in first and not listed.startswith("❌")
        assert site.posts == 2  # one each


def test_the_pause_limit_covers_a_whole_tool_call(clock):
    """Each page meets a 20 s pause: fine alone, too long together."""
    sent = []

    async def send(_transport, request):
        sent.append(request.url.params["navStart"])
        if len(sent) % 2:
            return httpx.Response(429, headers={"retry-after": "20"}, request=request)
        return httpx.Response(200, json={"items": [{"id": i} for i in range(10)]}, request=request)
    text, is_error = call("list_transactions", {}, [
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
        patch.object(credentials, "get_session", return_value="s=1")])
    assert is_error and "at least 20 s" in text and sent == ["1", "1", "11"]


def test_the_log_only_says_not_sent_when_nothing_went_out(clock):
    """A split made again is two writes: once the first is out, the log mustn't say nothing was sent."""
    site = Server(clock, 200, (429, "300"))

    async def go():
        audit.write(["7"])
        await pacing.write(site)
        with pytest.raises(pacing.BusyError):
            await pacing.read(site)
        with pytest.raises(pacing.BusyError):
            await pacing.write(site)
    with audit.recording("sample") as entry:
        run(go())
    assert entry.failure == "error"


def test_a_bulk_delete_stopped_at_the_gate_logs_not_sent(clock, allow_writes, log):
    site = DeleteSite([txn(7), txn(8)])
    real = site.post_form

    async def post_form(action, token, fields):
        if fields["id"] == "8":
            pacing.gate._pause_until, pacing.gate._status = clock.now + 300, 429
        await pacing.write(AsyncMock(return_value=httpx.Response(200)))
        return await real(action, token, fields)
    site.post_form = post_form
    text, is_error = call("delete_transactions", {"transaction_ids": "7,8"}, site.patches())
    assert is_error and "Stopped after deleting 1 of 2" in text and "This change wasn't sent" in text
    assert log()[0]["ids"] == ["7", "8"] and log()[0]["result"] == "not sent"


def test_sign_in_does_not_doubt_the_token_when_buxfer_is_busy(clock):
    busy = AsyncMock(side_effect=pacing.BusyError(429, 60, sent=True, write=False))
    with patch.object(credentials, "token_source", return_value="keyring"), \
         patch.object(public_api, "make_buxfer_request", busy):
        text = run(tools.sign_in.token_status())
    assert "at least 60 s" in text and "refused" not in text and "README" not in text


def busy_transport(sent, status=429, wait="300"):
    async def send(_transport, request):
        sent.append(request.url.path)
        return httpx.Response(status, headers={"retry-after": wait}, request=request)
    return [patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
            patch.object(credentials, "get_session", return_value="s=1"),
            patch.object(credentials, "get_token", return_value="made-up-token")]


@pytest.mark.parametrize("name, args", [
    ("list_accounts", {}), ("list_tags", {}), ("list_budgets", {}), ("list_rules", {}), ("list_repeats", {}),
    ("sync_accounts", {}), ("check_sync", {}),
    ("list_transactions", {}), ("count_transactions", {}), ("list_membership_payments", {}),
    ("download_membership_invoice", {"invoice_id": "7", "save_to": tempfile.gettempdir()}),
    ("download_transactions", {"month": "2025-01", "save_to": tempfile.gettempdir()}),
    ("delete_transactions", {"transaction_ids": "7,8"}), ("edit_transactions", {"transaction_ids": "7,8", "memo": "x"}),
    ("split_transaction", {"transaction_id": "7", "pieces": [{"amount": "1"}, {"amount": "2"}]}),
    ("unsplit_transaction", {"transaction_id": "7"}), ("save_tag", {"name": "Test"}), ("delete_tags", {"tags": "Test"}),
    ("delete_rules", {"rule_ids": "7"}), ("sign_in", {}), ("delete_repeat", {"repeat_id": "7", "apply_to": "this_and_future"}),
    ("save_repeat", {"description": "x", "amount": 1, "period": "month", "start_date": "2999-01-01", "account_id": "11"}),
    ("list_budgets", {"tag": "Test"}), ("delete_budget", {"tag": "Test", "apply_to": "whole_budget"}),
    ("save_budget", {"tag": "Test", "amount": 1, "period": "month", "account_id": "11"}),
    ("upload_statement", {"account_id": "11", "content": "x", "file_name": "a.ofx"}),
])
@pytest.mark.usefixtures("allow_writes")
def test_every_tool_says_buxfer_is_busy_after_one_request(clock, name, args):
    """Not "no such transaction", nor "sign in again", nor a try on the public API."""
    sent = []
    text, is_error = call(name, args, busy_transport(sent))
    assert is_error and "at least 300 s" in text and "not found" not in text
    assert len(sent) == 1


def test_a_staged_file_that_met_a_busy_buxfer_was_not_imported(clock):
    posts = []

    async def send(_transport, request):
        if request.method == "GET":
            html = '<form action="/w/upload/file"><input name="__authToken" value="t"></form>'
            return httpx.Response(200, text=html, request=request)
        posts.append(request.url.path)
        return httpx.Response(429, request=request)
    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send), \
         patch.object(credentials, "get_session", return_value="s=1"), \
         pytest.raises(apix.BuxferError, match="HTTP 429.*nothing was imported"):
        run(apix.upload_file("a.ofx", b"x"))
    assert posts == ["/w/upload/file"]


def test_a_bulk_dialog_that_met_a_busy_buxfer_changed_nothing(clock):
    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request",
                      AsyncMock(side_effect=lambda r: httpx.Response(429, request=r))) as send, \
         patch.object(credentials, "get_session", return_value="s=1"), \
         pytest.raises(apix.BuxferError, match="HTTP 429.*nothing was changed"):
        run(apix.post_for_form("/w/transaction/bulk/action", "t", {}))
    assert send.call_count == 1


def test_a_file_upload_gets_its_own_time_limit():
    """ADR 0002, check 19: the upload itself, and nothing else."""
    limits = []

    async def gate(send, limit=None):
        limits.append(limit)
        html = '<form action="/w/upload/file"><input name="__authToken" value="t"></form>'
        return httpx.Response(200, text=html if len(limits) == 1 else "no id")
    with patch.object(pacing, "read", gate), patch.object(pacing, "write", gate), \
         patch.object(credentials, "get_session", return_value="s=1"), pytest.raises(apix.BuxferError, match="confirm"):
        run(apix.upload_file("a.ofx", b"x"))
    assert limits == [None, pacing.UPLOAD_LIMIT] and pacing.UPLOAD_LIMIT > pacing.REQUEST_LIMIT
