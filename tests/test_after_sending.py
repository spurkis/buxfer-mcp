"""What the tools say when something fails after a write was sent: never an invitation to send it again,
and always what is already gone. Also what reaches the log."""
import json
import logging
import urllib.parse
from unittest.mock import patch

import httpx
import pytest

from buxfer_mcp import apix, audit, credentials, tools

from test_hardening import ahead, call, log  # noqa: F401 (log is a fixture)
from test_website_bulk_split import Site as SplitSite, txn as split_txn
from test_website_tags_rules import RA, RF, Site as TagSite
from test_website_deletes import Site as DeleteSite, txn
from test_website_upload import CSV, OFX, Site as UploadSite

pytestmark = pytest.mark.usefixtures("allow_writes")


# --- save_transaction, over a fake Buxfer that answers HTTP requests ---

class Buxfer:
    """Saves one row per POST. fail_on: the step that fails (post, or list: the read-back), and how."""

    def __init__(self, fail_on=None, how=None):
        self.fail_on, self.how = fail_on, how
        self.rows, self.requests, self.public = [], [], 0

    def fail(self, request):
        if self.how == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        if self.how == "signed out":
            return httpx.Response(302, headers={"location": "/login"})
        return httpx.Response(502, text="<html>Bad gateway</html>")

    async def handle(self, _transport, request):
        path, query = request.url.path, dict(request.url.params)
        self.requests.append((request.method, path, query))
        if path.startswith("/api/"):
            self.public += 1
            return httpx.Response(200, json={"response": {"status": "OK", "id": 5}})
        if path == "/w/transaction/add":
            form = dict(urllib.parse.parse_qsl((await request.aread()).decode()))
            self.rows.append(txn(9, description=form["description"], date=ahead(self.days)))
            return self.fail(request) if self.fail_on == "post" else httpx.Response(200, json={"status": "OK"})
        if path == "/apix/transactions":
            if self.rows and self.fail_on == "list":
                return self.fail(request)
            return httpx.Response(200, json={"items": self.rows})
        if path == "/apix/transaction":
            return httpx.Response(200, json=self.rows[0])
        fields = "".join(f'<input name="{f}" value="">' for f in tools.transactions.FORM_FIELDS)
        return httpx.Response(200, json={"status": "OK", "authToken": "tok",
                                         "html": f'<form action="/w/transaction/add">{fields}</form>'})

    def create(self, days=0, session="s=1"):
        return self.call("save_transaction", {"description": "Private words", "amount": "4", "account_id": "11",
                                              "date": ahead(days)}, days, session)

    def call(self, name, args, days=0, session="s=1"):
        self.days = days
        handle = self.handle

        async def send(transport, request):
            r = await handle(transport, request)
            r.request = request
            return r
        return call(name, args,
                    [patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
                     patch.object(credentials, "get_session", return_value=session),
                     patch.object(credentials, "get_token", return_value="made-up-token")])


def test_the_fake_buxfer_saves():
    site = Buxfer()
    text, is_error = site.create()
    assert not is_error and text.startswith("✅") and "ID: 9" in text


@pytest.mark.parametrize("how", ["timeout", "signed out", "bad gateway"])
def test_create_saved_but_not_read_back_is_a_warning(log, how):
    site = Buxfer("list", how)
    text, is_error = site.create()
    assert not is_error and text.startswith("⚠️ Buxfer accepted this") and "Don't send it again" in text
    assert len(site.rows) == 1 and site.public == 0
    assert log()[0]["result"] == "check"


@pytest.mark.parametrize("how", ["timeout", "signed out", "bad gateway"])
def test_create_without_a_clear_answer_says_it_may_be_saved(log, how):
    site = Buxfer("post", how)
    text, is_error = site.create()
    assert is_error and "may or may not have gone through" in text and "before sending it again" in text
    assert "nothing was changed" not in text
    assert len(site.rows) == 1 and site.public == 0  # no second save through the public API
    assert log()[0]["result"] == "error"


def test_without_a_session_nothing_is_sent(log):
    """The API token is no way round the sign-in."""
    site = Buxfer()
    text, is_error = site.create(session="")
    assert is_error and text.startswith("🔒 Nothing was saved.") and "sign_in" in text
    assert site.requests == [] and log() == []


def test_a_session_that_expired_before_the_save_sends_nothing(log):
    site = Buxfer(None, "signed out")

    async def handle(transport, request):
        site.requests.append((request.method, request.url.path, {}))
        return site.fail(request)
    site.handle = handle
    text, is_error = site.create()
    assert is_error and text.startswith("🔒 Nothing was saved.") and "expired" in text and "sign_in" in text
    assert [m for m, _, _ in site.requests] == ["GET"] and log() == []


@pytest.mark.parametrize("fail_on", ["post", "list"])
@pytest.mark.parametrize("days", [1, 10, 30])
def test_advice_after_a_create_is_to_search_by_keyword(fail_on, days):
    """A list without keywords leaves future rows out, so an agent that only tried that would save it again."""
    text, _ = Buxfer(fail_on, "timeout").create(days)
    assert f'keywords "Private words", start_date and end_date {ahead(days)}' in text
    assert "without them, a list leaves out future transactions" in text


@pytest.mark.parametrize("session, name, args", [
    ("s=1", "save_transaction", None), ("", "list_tags", {})])
def test_request_addresses_stay_out_of_the_log(caplog, session, name, args):
    """They hold the description (a far-ahead lookup) and the API token."""
    with caplog.at_level(logging.INFO):
        site = Buxfer()
        site.call(name, args, 60, session) if args is not None else site.create(60, session)
    assert site.requests and any("keywords" in q or "token" in q for _, _, q in site.requests)
    for secret in ("made-up-token", "Private", "keywords="):
        assert secret not in caplog.text


# --- rules and tags ---

class Flaky:
    """Mixin for the fake sites: names in after_post fail once something was posted."""

    def break_after_post(self, name, error=None):
        real = getattr(self, name)

        async def flaky(*args, **kwargs):
            if self.posts:
                raise error or apix.SessionError("expired")
            return await real(*args, **kwargs)
        setattr(self, name, flaky)
        return self


class FlakyTags(Flaky, TagSite):
    pass


class FlakySplits(Flaky, SplitSite):
    pass


class FlakyUpload(Flaky, UploadSite):
    pass


def save_rule(site):
    return site.call(tools.rules.save_rule, [RF(field="account", value="11")], [RA(action="tag_add", value="Sample")])


def test_rule_saved_but_not_read_back_is_a_warning():
    for error in (apix.SessionError("expired"), ValueError("HTTP error (ReadTimeout)")):
        site = FlakyTags().break_after_post("fetch_rules", error)
        out = save_rule(site)
        assert out.startswith("⚠️ Buxfer accepted this") and "Don't send it again" in out and len(site.posts) == 1


def test_rule_that_reads_back_missing_is_a_warning():
    site = TagSite()

    async def post_form(action, token, fields):
        return ""
    site.post_form = post_form
    assert save_rule(site).startswith("⚠️ Buxfer accepted this")


@pytest.mark.parametrize("kwargs", [{"name": "Sample / New"}, {"name": "Sample / Sub", "new_name": "Moved"}])
def test_tag_saved_but_not_read_back_is_a_warning(kwargs):
    site = FlakyTags().break_after_post("fetch_items")
    out = site.call(tools.tags.save_tag, **kwargs)
    assert out.startswith("⚠️ Buxfer accepted this") and len(site.posts) == 1


def fail_second_post(site):
    real, calls = site.post_form, []

    async def post_form(action, token, fields):
        calls.append(action)
        if len(calls) == 2:
            raise apix.UnsureError("sample.")
        return await real(action, token, fields)
    site.post_form = post_form
    return site


def test_rules_delete_that_stops_says_what_is_gone(monkeypatch):
    site = TagSite()
    site.rules = [{"id": i, "data": {"filters": [{"filter": "description", "matchType": "x", "value": f"Words {i}"}],
                                     "actions": []}} for i in (601, 602, 603)]
    out = fail_second_post(site).call(tools.rules.delete_rules, "601,602,603")
    assert out.startswith("❌ Stopped after deleting 1 of 3: ") and "Stopped at:\n• Rule 602" in out
    gone = out.split("Already deleted:")[1]
    assert "Rule 601" in gone and "Words 601" in gone and "1 more was not tried" in gone


def test_tags_delete_that_stops_says_what_is_gone():
    out = fail_second_post(TagSite()).call(tools.tags.delete_tags, "Sample, Sample / Sub")
    assert out.startswith("❌ Stopped after deleting 1 of 2: ") and 'Stopped at:\n• "Sample" (ID' in out
    assert 'Already deleted:\n• "Sample / Sub" (ID 2)' in out


@pytest.mark.parametrize("tool, arg, reads", [("delete_rules", None, "fetch_rules"), ("delete_tags", "Sample / Sub", "fetch_items")])
def test_deletes_that_cannot_be_checked_list_what_was_sent(tool, arg, reads):
    site = FlakyTags().break_after_post(reads)
    arg = arg or str(site.rules[0]["id"])
    out = site.call(getattr(tools.rules if tool == "delete_rules" else tools.tags, tool), arg)
    assert out.startswith("⚠️ Buxfer accepted this") and "🗑️ Deleted 1" in out


def test_rules_delete_has_the_bulk_limit():
    site = TagSite()
    site.rules = [{"id": i, "data": {}} for i in range(601, 607)]
    out = site.call(tools.rules.delete_rules, ",".join(str(r["id"]) for r in site.rules))
    assert out.startswith("❌") and "BUXFER_BULK_MAX_WITHOUT_DIALOG" in out and site.posts == []


# --- delete and bulk edit ---

def test_delete_accepted_but_not_confirmed_says_so():
    site = DeleteSite([txn(7)])
    real = site.get_form

    async def get_form(path, params=None):
        if site.deleted:
            raise ValueError("HTTP error (ReadTimeout)")
        return await real(path, params)
    site.get_form = get_form
    text, is_error = call("delete_transactions", {"transaction_ids": "7"}, site.patches())
    assert is_error and "Buxfer accepted the delete, but it couldn't be confirmed" in text


def test_bulk_edit_not_read_back_is_a_warning():
    site = FlakySplits([split_txn(7), split_txn(8)]).break_after_post("fetch_transaction", ValueError("HTTP error"))
    out = site.call(tools.bulk.edit_transactions, "7,8", memo="new")
    assert "⚠️ Buxfer accepted this" in out and "transaction 7, 8" in out and "✅" not in out


# --- splits ---

OLD = {"7": [("3:-", "5", "First", ""), ("3:-", "3", "Second", ""), ("3:-", "2", "Third", "")]}
TWO = [tools.splits.SplitPiece(amount="6"), tools.splits.SplitPiece(amount="4")]


@pytest.mark.parametrize("error, state", [
    (apix.SessionError("expired"), "whole again"), (ValueError("HTTP error"), "whole again"),
    (apix.BuxferError("Sample refusal"), "whole again"), (apix.UnsureError("sample."), "may be whole or split")])
def test_split_that_cannot_be_made_again_says_what_was_lost(error, state):
    site = SplitSite([split_txn(7)], splits=OLD)
    real = site.post_form

    async def post_form(action, token, fields):
        if action == "/w/transaction/split":
            raise error
        return await real(action, token, fields)
    site.post_form = post_form
    out = site.call(tools.splits.split_transaction, "7", TWO)
    assert out.startswith("❌") and "The old split was removed" in out and state in out
    assert all(words in out for words in ("First", "Second", "Third"))


@pytest.mark.parametrize("error", [apix.SessionError("expired"), ValueError("HTTP error")])
def test_split_form_lost_after_removing_says_what_was_lost(error):
    site = FlakySplits([split_txn(7)], splits=OLD).break_after_post("get_form", error)
    out = site.call(tools.splits.split_transaction, "7", TWO)
    assert out.startswith("❌") and "whole again" in out and "Third" in out


def test_unsplit_without_a_clear_answer_lists_the_pieces():
    site = SplitSite([split_txn(7)], splits=OLD)

    async def post_form(action, token, fields):
        raise apix.UnsureError("sample.")
    site.post_form = post_form
    out = site.call(tools.splits.unsplit_transaction, "7")
    assert out.startswith("❌") and "may or may not have gone through" in out and "Third" in out


def test_split_and_unsplit_not_read_back_are_warnings():
    site = FlakySplits([split_txn(7)]).break_after_post("get_form")
    assert site.call(tools.splits.split_transaction, "7", TWO).startswith("⚠️ Buxfer accepted this")
    site = FlakySplits([split_txn(7)], splits=OLD).break_after_post("fetch_transaction")
    out = site.call(tools.splits.unsplit_transaction, "7")
    assert out.startswith("⚠️ Buxfer accepted this") and "Third" in out


# --- upload, and the audit lines not covered elsewhere ---

def test_upload_not_counted_is_a_warning():
    site = FlakyUpload().break_after_post("fetch_total")
    out = site.call(account_id="11", content=OFX, file_name="s.ofx")
    assert out.startswith("⚠️ Buxfer accepted this") and len(site.posts) == 1


def test_audit_lines_for_rules_splits_and_uploads(log):
    with audit.recording("save_rule"):
        save_rule(TagSite())
    with audit.recording("split_transaction"):
        SplitSite([split_txn(7)]).call(tools.splits.split_transaction, "7", TWO)
    with audit.recording("upload_statement"):  # only asks for the column map: nothing written
        UploadSite(csv=True).call(account_id="11", content=CSV, file_name="s.csv")
    with audit.recording("upload_statement"):
        UploadSite().call(account_id="11", content=OFX, file_name="s.ofx")
    rule, split, upload = log()
    assert rule["fields"] == ["filters", "actions"] and rule["action"] == "create" and len(rule["ids"]) == 1
    assert split["ids"] == ["7"] and split["fields"] == ["pieces"]
    assert upload["account"] == "11" and upload["added"] == 1
    assert {line["result"] for line in (rule, split, upload)} == {"ok"}
    assert "Sample" not in json.dumps([rule, split, upload])
