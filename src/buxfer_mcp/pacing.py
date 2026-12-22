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

logger = logging.getLogger("buxfer-server")

READ_DELAY = 0.1    # seconds after a read
WRITE_DELAY = 0.5   # seconds after a write (any POST)
BUSY_STATUSES = (429, 503)
BACK_OFF = (2, 4, 8)    # seconds to pause when Buxfer doesn't say how long; the last one repeats
READ_RETRIES = 3        # times a read is sent again
MAX_WAIT = 30           # seconds of pauses one tool call sits through before it gives up
MAX_PAUSE = 3600        # longest pause to take from Buxfer, so an odd reply can't shut the gate for days
MAX_SLOWDOWN = 60       # largest BUXFER_REQUEST_DELAY

# Tests replace these with a fake clock
clock = time.monotonic
sleep = asyncio.sleep


class BusyError(Exception):
    """Buxfer asked for fewer requests. Not a ValueError, so no tool takes it for a missing record.
    sent: the request reached Buxfer, so a write may have gone through."""

    def __init__(self, status, wait, sent, write):
        self.sent = sent
        unsent = " This change wasn't sent." if write and not sent else ""
        super().__init__(f"Buxfer is busy or wants fewer requests (HTTP {status}).{unsent} "
                         f"Wait at least {max(1, math.ceil(wait))} s before using Buxfer again.")


@functools.lru_cache  # so that a bad value is warned about once
def _slowdown(raw):
    try:
        seconds = float(raw or 0)
    except ValueError:
        seconds = -1
    if not 0 <= seconds <= MAX_SLOWDOWN:  # also false for nan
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


class Gate:
    def __init__(self):
        # Held while waiting and while a request is out. Nothing inside takes another lock, so it can't
        # deadlock with transactions.SAVING; `async with` frees it after an error or a cancelled call.
        self._lock = asyncio.Lock()
        self._next = self._pause_until = -math.inf
        self._busy = 0          # busy replies in a row, from any call
        self._status = None     # the last busy reply's status
        self.paused = 0         # seconds spent in pauses so far

    async def _wait_turn(self, start, write):
        pause = self._pause_until - clock()
        if pause > 0:
            if self.paused - start + pause > MAX_WAIT:
                raise BusyError(self._status, pause, sent=False, write=write)
            await sleep(pause)
            self.paused += pause
        gap = self._next - clock()
        if gap > 0:
            await sleep(gap)

    async def send(self, request, write):
        """Send one request when its turn comes, and return the response. request: a coroutine function."""
        start = _call_start.get()
        if start is None:
            start = self.paused
        tries = 0
        while True:
            async with self._lock:
                await self._wait_turn(start, write)
                try:
                    response = await request()
                finally:
                    self._next = clock() + request_delay(write)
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

# gate.paused when the current tool call began, so that MAX_WAIT covers the whole call
_call_start = contextvars.ContextVar("buxfer_call_start", default=None)


@contextlib.contextmanager
def tool_call():
    """Count the pauses met from here on against one tool call's MAX_WAIT."""
    token = _call_start.set(gate.paused)
    try:
        yield
    finally:
        _call_start.reset(token)


async def read(request):
    return await gate.send(request, write=False)


async def write(request):
    """For every POST, even one that only fetches a form: none is ever sent twice."""
    return await gate.send(request, write=True)
