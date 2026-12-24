"""Write safety: isError on failures, the bulk limit without a dialog, upload file types, far-ahead
dates, and the audit log. Tools are called through the server, as an app calls them."""
import asyncio
import datetime
import json
import os
import stat
from unittest.mock import AsyncMock, patch

import pytest
from mcp.client import Client

from buxfer_mcp import apix, audit, credentials, public_api, server, tools, website, writes

from test_website_deletes import Site, txn
from test_website_tags_rules import Site as TagSite

REAL_WAITS = writes.FIND_WAITS  # before conftest.py removes the waiting

pytestmark = pytest.mark.usefixtures("allow_writes")


def call(name, args, patches=()):
    """Call a tool over MCP: (text, is_error)."""
    async def go():
        async with Client(server.mcp) as client:
            r = await client.call_tool(name, args)
            return r.content[0].text, bool(r.is_error)
    for p in patches:
        p.start()
    try:
        return asyncio.run(go())
    finally:
        for p in reversed(patches):
            p.stop()


@pytest.fixture
def log(monkeypatch, tmp_path):
    folder = tmp_path / "log"
    monkeypatch.setenv("BUXFER_AUDIT_LOG", str(folder))

    def lines():
        return [json.loads(l) for f in sorted(folder.glob("*")) for l in f.read_text("utf-8").splitlines()]
    lines.folder = folder
    return lines


# --- isError ---

def test_failures_set_is_error_and_keep_their_text():
    text, is_error = call("delete_transactions", {"transaction_ids": "abc"})
    assert is_error and text.startswith('❌ Error: "abc" isn\'t a transaction id')
    text, is_error = call("list_rules", {})
    assert is_error and text.startswith("🔒")


def test_success_is_not_an_error():
    text, is_error = call("delete_transactions", {"transaction_ids": "7"}, Site([txn(7)]).patches())
    assert not is_error and text.startswith("🗑️ Deleted 1")


def test_partial_delete_is_an_error_and_says_what_was_deleted(log):
    site = Site([txn(7), txn(8), txn(9)])
    real = site.post_form

    async def post_form(action, token, fields):
        if fields["id"] == "8":
            raise apix.BuxferError("Sample refusal")
        return await real(action, token, fields)
    site.post_form = post_form
    text, is_error = call("delete_transactions", {"transaction_ids": "7,8,9"}, site.patches())
    assert is_error and text.startswith("❌ Stopped after deleting 1 of 3")
    assert "Already deleted:\n• 7:" in text and "1 more was not tried" in text and "tool approval alone" in text
    assert log()[0]["ids"] == ["7", "8"] and log()[0]["result"] == "error"


def test_fallback_note_does_not_hide_a_failure():
    assert website.with_note("note\n\n", "❌ Error: x").startswith("❌ Error: x")
    assert website.with_note("note\n\n", "fine") == "note\n\nfine"


# --- the bulk limit without a dialog ---

IDS = ",".join(str(i) for i in range(1, 7))


@pytest.mark.parametrize("limit, ids, allowed", [
    (None, "1,2,3,4,5", True), (None, IDS, False), ("6", IDS, True), ("0", "1,2", False),
    ("0", "1", True), ("lots", IDS, False), ("-1", IDS, False)])
def test_bulk_limit_without_a_dialog(monkeypatch, limit, ids, allowed):
    if limit is not None:
        monkeypatch.setenv("BUXFER_BULK_MAX_WITHOUT_DIALOG", limit)
    site = Site([txn(i) for i in range(1, 7)])
    text, is_error = call("delete_transactions", {"transaction_ids": ids}, site.patches())
    assert is_error is not allowed
    assert site.deleted == (ids.split(",") if allowed else [])
    if not allowed:
        assert "Nothing was changed" in text and "BUXFER_BULK_MAX_WITHOUT_DIALOG" in text


# --- upload file types ---

def test_upload_takes_statement_files_only(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("x")
    link = tmp_path / "statement.csv"
    link.symlink_to(secret)
    for args in ((str(secret), "", ""), (str(link), "", ""), ("", "x", "notes.txt"), ("", "x", "csv")):
        with pytest.raises(ValueError, match="Only statement files"):
            tools.upload.read_statement(*args)
    good = tmp_path / "May.OFX"
    good.write_text("x")
    assert tools.upload.read_statement(str(good), "", "") == ("May.OFX", b"x")


# --- dates ---

def test_far_ahead_dates_are_flagged():
    today = datetime.date.today()
    assert writes.date_note("") == ""
    assert writes.date_note((today + datetime.timedelta(days=30)).isoformat()) == ""
    assert "more than 30 days ahead" in writes.date_note((today + datetime.timedelta(days=31)).isoformat())


def test_public_api_fallback_checks_dates_too():
    request = AsyncMock()
    with patch.object(credentials, "get_token", return_value="t"), patch.object(public_api, "make_buxfer_request", request):
        text, is_error = call("save_transaction", {"description": "x", "amount": "5", "account_id": "11", "date": "1970-01-01"})
    assert is_error and "1980 to 2999" in text and not request.called


# --- saving ---

FORM = {f: "" for f in tools.transactions.FORM_FIELDS}


def edit_patches(after, posts):
    """The website for one edit of transaction 7; after is what reads back (or an exception)."""
    async def post_form(action, token, fields):
        posts.append(fields)
        return ""
    return [patch.object(credentials, "get_session", return_value="s=1"),
            patch.object(credentials, "get_token", return_value="t"),
            patch.object(apix, "fetch_transaction", AsyncMock(side_effect=[txn(7), after])),
            patch.object(apix, "get_form", AsyncMock(return_value=("tok", "/w/transaction/add", {**FORM, "parentTid": "7"}))),
            patch.object(apix, "post_form", post_form)]


def test_session_lost_after_a_save_never_saves_again():
    posts, public = [], AsyncMock()
    with patch.object(public_api, "make_buxfer_request", public):
        text, is_error = call("save_transaction", {"transaction_id": "7", "description": "New"},
                              edit_patches(apix.SessionError("expired"), posts))
    assert not is_error and text.startswith("⚠️ Buxfer accepted this") and "Don't send it again" in text
    assert len(posts) == 1 and not public.called


# --- audit log ---

def test_audit_line_holds_ids_and_field_names_only(log):
    text, _ = call("save_transaction", {"transaction_id": "7", "description": "Private words", "amount": "98.76"},
                   edit_patches(txn(7, description="Private words", totalAmount=98.76), []))
    assert text.startswith("✅")
    [line] = log()
    assert datetime.datetime.fromisoformat(line.pop("time")).tzinfo
    assert line == {"tool": "save_transaction", "action": "edit", "source": "website", "ids": ["7"],
                    "fields": ["description", "amount"], "result": "ok"}
    [file] = log.folder.iterdir()
    assert file.name == f"writes-{datetime.date.today():%Y-%m}.jsonl"
    if os.name == "posix":
        assert stat.S_IMODE(file.stat().st_mode) == 0o600


def test_audit_values_are_opt_in(log, monkeypatch):
    monkeypatch.setenv("BUXFER_AUDIT_LOG_VALUES", "on")
    call("save_transaction", {"transaction_id": "7", "description": "New"}, edit_patches(txn(7, description="New"), []))
    [line] = log()
    assert line["before"]["7"]["description"] == "Txn 7" and line["after"]["7"]["description"] == "New"


def test_audit_marks_a_write_that_reads_back_differently(log):
    _, is_error = call("save_transaction", {"transaction_id": "7", "description": "New"}, edit_patches(txn(7), []))
    assert log()[0]["result"] == "check" and not is_error  # an error would invite a second save


def test_audit_logs_the_public_api_fallback(log):
    answer = {"response": {"id": 5, "description": "x", "amount": 5}}
    with patch.object(credentials, "get_token", return_value="t"), \
         patch.object(public_api, "make_buxfer_request", AsyncMock(return_value=answer)):
        call("save_transaction", {"transaction_id": "5", "description": "x"})
    assert log()[0]["source"] == "public API" and log()[0]["ids"] == ["5"]


def test_audit_skips_reads_and_refused_writes(log, monkeypatch):
    monkeypatch.setenv("BUXFER_WRITES", "off")
    _, is_error = call("delete_transactions", {"transaction_ids": "7"}, Site([txn(7)]).patches())
    call("list_rules", {})
    assert is_error and log() == []


def test_audit_logs_a_cancelled_write(log):
    with pytest.raises(asyncio.CancelledError):
        with audit.recording("sample"):
            audit.write(["1"], ["name"])
            raise asyncio.CancelledError
    assert log()[0]["result"] == "interrupted"


def test_a_log_that_cannot_be_written_is_reported_but_hides_nothing(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setenv("BUXFER_AUDIT_LOG", str(blocker / "log"))
    text, is_error = call("delete_transactions", {"transaction_ids": "7"}, Site([txn(7)]).patches())
    assert not is_error and "Deleted 1" in text and "couldn't be saved to the audit log" in text


def test_audit_folder_setting(monkeypatch, tmp_path):
    monkeypatch.setenv("BUXFER_AUDIT_LOG", "OFF")
    assert audit.folder() is None and "is off" in audit.status_line()
    default = audit.platformdirs.user_log_dir("buxfer-mcp", appauthor=False)
    for value in ("", "on", "relative/folder"):
        monkeypatch.setenv("BUXFER_AUDIT_LOG", value)
        assert audit.folder() == default
    monkeypatch.setenv("BUXFER_AUDIT_LOG", str(tmp_path))
    assert str(tmp_path) in audit.status_line()


def test_session_lost_part_way_still_says_what_was_deleted():
    site = Site([txn(7), txn(8)])
    real = site.post_form

    async def post_form(action, token, fields):
        if fields["id"] == "8":
            raise apix.SessionError("expired")
        return await real(action, token, fields)
    site.post_form = post_form
    text, is_error = call("delete_transactions", {"transaction_ids": "7,8"}, site.patches())
    assert is_error and "after deleting 1 of 2" in text and "expired" in text and "7: 2026-12-19" in text


def test_audit_never_holds_tag_names(log):
    with audit.recording("save_tag"):
        TagSite().call(tools.tags.save_tag, name="Sample / New")
    with audit.recording("delete_tags"):
        TagSite().call(tools.tags.delete_tags, "Sample / Sub")
    created, deleted = log()
    assert created["action"] == "create" and created["ids"] == ["901"] and created["fields"] == ["name"]
    assert deleted["ids"] == ["2"] and deleted["result"] == "ok"
    assert "Sample" not in json.dumps([created, deleted])


# --- creating in the future: Buxfer lists such rows only in a keyword search, which lags a save ---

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

    return posts, [patch.object(credentials, "get_session", return_value="s=1"),
                   patch.object(apix, "fetch_transactions", fetch_transactions),
                   patch.object(apix, "fetch_transaction", fetch_transaction),
                   patch.object(apix, "get_form", AsyncMock(return_value=("tok", "/w/transaction/add", dict(FORM)))),
                   patch.object(apix, "post_form", post_form)]


def create(patches, days, description="Sample plan"):
    return call("save_transaction", {"description": description, "amount": "4", "account_id": "11", "date": ahead(days)},
                patches)


@pytest.mark.parametrize("lag", [0, 1, 3])
@pytest.mark.parametrize("days, warned", [(-40, False), (0, False), (1, False), (7, False), (30, False), (31, True), (60, True)])
def test_create_is_found_whatever_its_date(log, days, warned, lag):
    # An older twin and a row sharing a word must not be taken for the new one
    rows = [txn(5, description="Sample plan", date=ahead(days)), txn(6, description="Sample other", date=ahead(days))]
    posts, patches = far_site(rows, lag=lag)
    text, is_error = create(patches, days, " Sample plan ")
    assert not is_error and text.startswith("✅ Transaction added") and "ID: 9" in text and len(posts) == 1
    assert ("more than 30 days ahead" in text) is warned
    assert log()[0]["ids"] == ["9"] and log()[0]["result"] == "ok"


def test_the_real_waits_outlast_the_lag():
    assert REAL_WAITS[0] == 0 and 3 <= sum(REAL_WAITS) <= 10  # the lag was under a second


def test_a_transaction_saved_elsewhere_is_not_taken_for_the_new_one(log):
    """One with the same description, saved just before from elsewhere, turns up in the search first."""
    posts, patches = far_site([], lag=2)
    fetch = patches[1].new

    async def fetch_transactions(params, limit, start=1):
        found, more = await fetch(params, limit, start)
        other = [txn(8, description="Sample plan", date=ahead(9), totalAmount=99),
                 txn(7, description="Sample plan", date=ahead(8))]
        return (found + other if posts and "keywords" in params else found), more
    patches[1] = patch.object(apix, "fetch_transactions", fetch_transactions)
    text, _ = create(patches, 9)
    assert text.startswith("✅") and "ID: 9" in text and log()[0]["ids"] == ["9"]


@pytest.mark.parametrize("days, saved", [(-5, True), (0, True), (1, False), (60, False)])
def test_a_description_buxfer_cannot_search_for(days, saved):
    posts, patches = far_site([])
    fetch = patches[1].new

    async def fetch_transactions(params, limit, start=1):
        if "keywords" in params:
            raise ValueError("Buxfer /apix/transactions returned an error (HTTP 400)")
        return await fetch(params, limit, start)
    patches[1] = patch.object(apix, "fetch_transactions", fetch_transactions)
    text, is_error = create(patches, days, "--- !!!")
    if saved:
        assert "ID: 9" in text and len(posts) == 1
    else:
        assert is_error and "nothing was saved" in text and posts == []


def test_a_date_written_loosely_is_still_matched():
    _, patches = far_site([])
    text, _ = call("save_transaction", {"description": "Sample plan", "amount": "4", "account_id": "11", "date": " 2026-1-5 "}, patches)
    assert "ID: 9" in text and "⚠️" not in text


def test_create_with_an_accent_and_two_spaces_is_found():
    _, patches = far_site([], lag=1)
    text, _ = create(patches, 60, "Café  & test")
    assert "ID: 9" in text


@pytest.mark.parametrize("saved_ids, lag", [((), 0), ((9, 10), 0), ((9,), 99)])
def test_create_that_cannot_be_told_apart_says_not_to_save_again(log, saved_ids, lag):
    posts, patches = far_site([], saved_ids, lag)
    text, is_error = create(patches, 60)
    matches = 0 if lag else len(saved_ids)
    assert not is_error and f"{matches} matches" in text and "Don't save it again" in text
    assert len(posts) == 1 and log()[0]["result"] == "check"


def test_a_long_description_keeps_the_search_short():
    query, words = tools.transactions.new_queries({"accountId": "11"}, "word " * 1000)
    assert "keywords" not in query and len(words["keywords"]) == 200


def test_saves_run_one_at_a_time():
    """Two alike at once: each must get its own id."""
    rows, posts = [], []

    async def fetch_transactions(params, limit, start=1):
        found = list(rows) if "keywords" in params else []
        await asyncio.sleep(0)
        return found, False

    async def post_form(action, token, fields):
        posts.append(fields)
        rows.append(txn(len(rows) + 1, description=fields["description"], date=ahead(9)))
        await asyncio.sleep(0.01)

    async def fetch_transaction(tid):
        return next(t for t in rows if t["id"] == tid)

    async def both():
        args = dict(description="Same", amount="4", account_id="11", date=ahead(9))
        return await asyncio.gather(*(tools.transactions.save_transaction(**args) for _ in range(2)))
    with patch.object(tools.transactions, "SAVING", asyncio.Lock()), \
         patch.object(credentials, "get_session", return_value="s=1"), \
         patch.object(apix, "fetch_transactions", fetch_transactions), patch.object(apix, "post_form", post_form), \
         patch.object(apix, "fetch_transaction", fetch_transaction), \
         patch.object(apix, "get_form", AsyncMock(return_value=("tok", "/w/transaction/add", dict(FORM)))):
        first, second = asyncio.run(both())
    assert "ID: 1" in first and "ID: 2" in second and len(posts) == 2


def test_create_refuses_a_blank_description():
    posts, patches = far_site([])
    text, is_error = call("save_transaction", {"description": "  ", "amount": "4", "account_id": "11"}, patches)
    assert is_error and "Description is required" in text and posts == []
