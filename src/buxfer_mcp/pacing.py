"""One gate for every request to Buxfer, website and public API alike. See docs/design.md, "Request pacing".

Requests go one at a time, with a short gap after each. When Buxfer answers "too many requests" (429) or
"unavailable" (503), the whole gate pauses. Reads are then sent again; a write never is.
"""
import asyncio
import contextlib
import contextvars
import datetime
import functools
import logging
import math
import os
import time
from email.utils import parsedate_to_datetime

import httpx

from . import audit

logger = logging.getLogger("buxfer-server")

READ_DELAY = 0.1    # seconds after a read
WRITE_DELAY = 0.5   # seconds after a write (any POST)
BUSY_STATUSES = (429, 503)
BACK_OFF = (2, 4, 8)    # seconds to pause when Buxfer doesn't say how long; the last one repeats
READ_RETRIES = 3        # times a read is sent again
MAX_WAIT = 30           # seconds of pauses one tool call sits through before it gives up
REQUEST_LIMIT = 30      # seconds for one request, start to finish (httpx's own timeout restarts with each byte)
UPLOAD_LIMIT = 120      # the same, for sending or fetching a file
MAX_QUEUE = 60          # seconds a request waits behind others before it gives up
MAX_PAUSE = 3600        # longest pause to take from Buxfer, so an odd reply can't shut the gate for days
MAX_SLOWDOWN = 5        # largest BUXFER_REQUEST_DELAY: a save takes 7 or more requests, and an app may stop waiting

# Tests replace these with a fake clock
clock = time.monotonic
sleep = asyncio.sleep


class BusyError(Exception):
    """The gate gave up on a request: Buxfer asked for fewer, or (status None) the queue didn't move.
    Not a ValueError, so no tool takes it for a missing record.
    sent: the request reached Buxfer, so a write may have gone through."""
    rows = ()  # the text is all ours: see formatting.explain

    def __init__(self, status, wait, sent, write):
        self.sent = sent
        why = (f"Buxfer is busy or wants fewer requests (HTTP {status})." if status
               else "Earlier requests to Buxfer are still waiting for an answer.")
        unsent = " This change wasn't sent." if write and not sent else ""
        super().__init__(f"{why}{unsent} Wait at least {max(1, math.ceil(wait))} s before using Buxfer again.")


@functools.lru_cache  # so that a bad value is warned about once
def _slowdown(raw):
    try:
        seconds = float(raw or 0)
    except ValueError:
        seconds = -1
    if seconds > MAX_SLOWDOWN:
        logger.warning(f"BUXFER_REQUEST_DELAY is more than {MAX_SLOWDOWN} seconds; using {MAX_SLOWDOWN}")
        return MAX_SLOWDOWN
    if not seconds >= 0:  # also true for nan
        logger.warning(f"BUXFER_REQUEST_DELAY isn't a number of seconds from 0 to {MAX_SLOWDOWN}; ignoring it")
        return 0
    return seconds


def request_delay(write):
    """Seconds to leave after a request. BUXFER_REQUEST_DELAY can lengthen it, never shorten it."""
    return max(WRITE_DELAY if write else READ_DELAY, _slowdown(os.environ.get("BUXFER_REQUEST_DELAY", "").strip()))


def retry_after(response):
    """Seconds Buxfer asks us to wait (Retry-After: a number or a date), or None."""
    value = (response.headers.get("retry-after") or "").strip()
    try:
        if value.isascii() and value.isdigit():
            seconds = int(value)
        else:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=datetime.timezone.utc)
            seconds = when.timestamp() - time.time()
    except (TypeError, ValueError, OverflowError):
        return None
    return min(seconds, MAX_PAUSE) if seconds > 0 else None


class Call:
    """One tool call's own share of the waiting, so that MAX_WAIT covers the whole call and no other."""
    def __init__(self):
        self.paused = 0


_call = contextvars.ContextVar("buxfer_call", default=None)


@contextlib.contextmanager
def tool_call():
    """Count the pauses met from here on against one tool call's MAX_WAIT."""
    token = _call.set(Call())
    try:
        yield
    finally:
        _call.reset(token)


class Gate:
    def __init__(self):
        # Held while waiting and while a request is out. Nothing inside takes another lock, so it can't
        # deadlock with writes.SAVING; _turn frees it after an error or a cancelled call.
        self._lock = asyncio.Lock()
        self._next = self._pause_until = -math.inf
        self._busy = 0          # busy replies in a row, from any call
        self._status = None     # the last busy reply's status

    @contextlib.asynccontextmanager
    async def _turn(self, write):
        """Hold the gate, or give up when the requests ahead take too long."""
        try:
            async with asyncio.timeout(MAX_QUEUE):
                await self._lock.acquire()
        except TimeoutError:
            raise BusyError(None, REQUEST_LIMIT, sent=False, write=write) from None
        try:
            yield
        finally:
            self._lock.release()

    async def _wait_turn(self, call, write):
        pause = self._pause_until - clock()
        if pause > 0:
            if call.paused + pause > MAX_WAIT:
                raise BusyError(self._status, pause, sent=False, write=write)
            await sleep(pause)
            call.paused += pause
        gap = self._next - clock()
        if gap > 0:
            await sleep(gap)

    async def send(self, request, write, limit, elsewhere=False):
        """Send one request when its turn comes, and return the response. request: a coroutine function."""
        try:
            return await self._send(request, write, limit, elsewhere)
        except BusyError as e:
            if write and not e.sent:
                audit.held_back()
            raise

    async def _send(self, request, write, limit, elsewhere):
        call = _call.get() or Call()
        tries = 0
        while True:
            async with self._turn(write):
                await self._wait_turn(call, write)
                if write:
                    audit.sending()
                try:
                    async with asyncio.timeout(limit):
                        response = await request()
                except TimeoutError:
                    # As httpx's own timeout, so that every caller treats it the same: a write may have gone through
                    raise httpx.ReadTimeout(f"No full answer in {limit} s") from None
                finally:
                    self._next = clock() + request_delay(write)
                if elsewhere:
                    return response
                if response.status_code not in BUSY_STATUSES:
                    self._busy = 0
                    return response
                wait = retry_after(response) or BACK_OFF[min(self._busy, len(BACK_OFF) - 1)]
                self._busy += 1
                self._status = response.status_code
                self._pause_until = clock() + wait
            logger.warning(f"Buxfer answered HTTP {response.status_code}; pausing requests for {math.ceil(wait)} s")
            tries += 1
            if write or tries > READ_RETRIES:
                raise BusyError(response.status_code, wait, sent=True, write=write)


gate = Gate()


async def read(request, limit=None):
    return await gate.send(request, write=False, limit=limit or REQUEST_LIMIT)


async def read_elsewhere(request, limit=None):
    """A read from a host that isn't Buxfer's own. It takes its turn, but a busy answer says nothing about Buxfer: it
    comes back as it is, without a pause for other requests."""
    return await gate.send(request, write=False, limit=limit or REQUEST_LIMIT, elsewhere=True)


async def write(request, limit=None):
    """For every POST, even one that only fetches a form: none is ever sent twice."""
    return await gate.send(request, write=True, limit=limit or REQUEST_LIMIT)
