"""Buxfer's Sync All: its progress, its results and the two requests that start it. See docs/website-api.md, "Sync"."""
import re
import urllib.parse
from html.parser import HTMLParser
from typing import NamedTuple

import httpx

from .. import apix

SYNC_INACTIVE, SYNC_RUNNING, SYNC_COMPLETED, SYNC_CANCELLED = range(4)  # the progress's status
SYNC_NEEDS_ANSWER, SYNC_FAILED = 3, 4  # syncStatus: the accounts the bank wants an answer for, and those that failed


class SyncProgress(NamedTuple):
    """Where the sync that runs now is, or how the last one ended."""
    status: int
    total: int
    syncing: int
    synced: int
    failed: int
    needs_answer: int
    transactions: int
    events: frozenset  # the ids of the sync's events: a new sync has new ones


_SYNC_COUNTS = ("status", "numSyncableAccounts", "numSyncingAccounts", "numSyncedAccounts", "numFailedAccounts",
                "numChallengeErrors", "numTransactions")


async def fetch_sync_progress():
    """GET /sync/all/progress. Anything we don't know stops it: a sync mustn't start on a guess."""
    body = await apix.site_request("GET", "/sync/all/progress")
    apix.check_page(body, "Buxfer's sync progress returned an error")
    return _sync_progress(body)


def _sync_progress(body):
    progress = body.get("progress")
    if not isinstance(progress, dict):
        raise apix.BuxferError("Buxfer's sync progress wasn't as expected: there is no `progress`. The website may have changed")
    odd = [k for k in _SYNC_COUNTS if type(progress.get(k)) is not int or progress[k] < 0]
    events = progress.get("syncEventIds")
    if not isinstance(events, list) or any(not re.fullmatch(r"\d{1,20}", str(e), re.ASCII) for e in events):
        odd.append("syncEventIds")
    if "status" not in odd and progress["status"] > SYNC_CANCELLED:
        odd.append("status")
    if odd:
        raise apix.BuxferError(f"Buxfer's sync progress couldn't be read: {', '.join(f'`{k}`' for k in odd)} is missing or "
                          "isn't a value we know. The website may have changed")
    return SyncProgress(*(progress[k] for k in _SYNC_COUNTS), frozenset(map(str, events)))


class _SyncListParser(HTMLParser):
    """The rows of the sync dialog's table.UIItemList: [({account id: name}, error)]. One row can hold several
    accounts. Only links to /account?id= are taken: the one to /sync?accountId= may start a sync."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.dialog = self.table = False
        self.rows, self.cells = [], []  # cells: whether each row has any, which a heading doesn't
        self._tables = self._divs = 0  # how deep we are in the list's table, and in a row's error
        self._account = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        self.dialog = self.dialog or "UISyncAllInfo" in classes
        if tag == "table" and (self._tables or "UIItemList" in classes):
            self._tables += 1
            self.table = True
        if not self._tables:
            return
        if tag == "tr" and self._tables == 1:
            self.rows.append(({}, []))
            self.cells.append(False)
            self._divs, self._account = 0, None
        elif tag == "td" and self.rows:
            self.cells[-1] = True
        elif tag == "div" and self.rows and (self._divs or "readableText" in classes):
            self._divs += 1
        elif tag == "a" and self.rows:
            self._account = self._account_id(a.get("href"))
            if self._account:
                self.rows[-1][0].setdefault(self._account, [])

    @staticmethod
    def _account_id(href):
        try:
            url = urllib.parse.urlsplit(href or "")
        except ValueError:
            return None
        found = urllib.parse.parse_qs(url.query).get("id", [""])[0] if url.path == "/account" else ""
        return found if re.fullmatch(r"\d{1,20}", found, re.ASCII) else None

    def handle_endtag(self, tag):
        if tag == "table" and self._tables:
            self._tables -= 1
        elif tag == "div" and self._divs:
            self._divs -= 1
        elif tag == "a":
            self._account = None

    def handle_data(self, data):
        if not self._tables or not self.rows:
            return
        accounts, error = self.rows[-1]
        if self._account:
            accounts[self._account].append(data)
        elif self._divs:
            error.append(data)


async def fetch_sync_accounts(sync_status):
    """The accounts with one result in the last sync, from /sync/all/info: {id: (name, Buxfer's error)}."""
    body = await apix.site_request("GET", "/sync/all/info", {"syncStatus": sync_status})
    apix.check_page(body, "Buxfer's list of synced accounts returned an error")
    p = _SyncListParser()
    p.feed(body.get("html") if isinstance(body.get("html"), str) else "")
    found = {}
    for (accounts, error), cells in zip(p.rows, p.cells):
        error = " ".join("".join(error).split())
        if (error or cells) and not accounts:
            raise apix.BuxferError("Buxfer's list of synced accounts has a row whose account couldn't be read")
        for i, name in accounts.items():
            found[i] = (" ".join("".join(name).split()), error)
    if not p.dialog or not p.table:
        raise apix.BuxferError("Buxfer's list of synced accounts wasn't as expected; the website may have changed")
    return found


async def sync_token():
    """An authToken for the two requests below, which have no form of their own. It comes from a small form that changes
    nothing, not from the dashboard, whose page can start a sync."""
    token, _, _ = await apix.get_form("/tag/add")
    return token


async def start_sync(token):
    """Start Buxfer's Sync All: every account that can sync. Buxfer's page then sends continue_sync once.
    Returns the progress in Buxfer's reply, which shows the new sync, or None when it can't be read.
    Only Buxfer's known way to refuse counts as a refusal (BuxferError): taking any other for one would let a second
    start follow."""
    body = await apix.post_write("/w/sync/all/start", token, {}, only_200=True)
    if body["status"] == "ERROR":
        raise apix.BuxferError("Buxfer refused to start the sync", says=body.get("mesg"))
    if body["status"] != "OK":
        raise apix.UnsureError("the reply had a status we don't know.")
    try:
        return _sync_progress(body)
    except apix.BuxferError:
        return None


# Connecting and sending get less than the gate's 30 seconds, so a request that runs out of time there was sent
CONTINUE_TIMEOUT = httpx.Timeout(30.0, connect=8.0, write=8.0, pool=8.0)


async def continue_sync(token):
    """The second step. Returns False when Buxfer took it but didn't reply in time, as it did in the live run: it seems
    to keep the request open while it works, and the sync went on to its end."""
    try:
        body = await apix.post_write("/w/sync/all/continue", token, {}, timeout=CONTINUE_TIMEOUT)
    except apix.UnsureError as e:
        if e.no_reply:
            return False
        raise
    if body.get("status") != "OK":
        raise apix.BuxferError("Buxfer refused the change", says=body.get("mesg"))
    return True
