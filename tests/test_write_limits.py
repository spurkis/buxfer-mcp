"""The write limits: BUXFER_WRITE_TAGS on transactions, and settings with a mistake in them."""
from unittest.mock import AsyncMock, patch

import pytest

from buxfer_mcp import apix, server, tools, write_policy, writes

from support import call as call_server, fake_ctx
import test_website_bulk_split as bulk
import test_website_upload as upload
from test_website_writes import FakeSite, call as save, web_txn

pytestmark = pytest.mark.usefixtures("allow_writes")

P = tools.splits.SplitPiece


@pytest.fixture
def tag_limit(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample, Sample / *, Home / *")


def refused(out, *rows):
    return out.startswith("🔒") and "BUXFER_WRITE_TAGS" in out and all(r in out for r in rows)


# === the rule itself ===

@pytest.mark.parametrize("before, after, rows", [
    ([], ["Sample"], []),
    ([], ["sample / new", " SAMPLE "], []),
    (["Other"], ["other"], []),                       # stays: not a change
    (["Other"], ["Other", "Sample"], []),
    (["Sample"], [], []),
    ([], ["Other"], ['Would add: "Other"']),
    (["Other"], ["Sample"], ['Would remove: "Other"']),
    (["Other"], ["Third"], ['Would add: "Third"', 'Would remove: "Other"']),
])
def test_only_changed_tags_are_checked(tag_limit, before, after, rows):
    if not rows:
        return write_policy.check_transaction_tags([(before, after)])
    with pytest.raises(write_policy.PolicyError, match="BUXFER_WRITE_TAGS") as e:
        write_policy.check_transaction_tags([(before, after)])
    assert e.value.rows == rows


def test_without_a_limit_any_tag_goes():
    write_policy.check_transaction_tags([(["Other"], ["Third"])])


# === save_transaction ===

def test_create_with_a_tag_outside_the_limit_is_refused(tag_limit):
    site = FakeSite(None, web_txn())
    out = save(site, description="x", amount="1", account_id="11", tags="home / repairs, groceries")
    assert refused(out, 'Would add: "Groceries"') and "Home" not in out and site.posted is None


def test_create_with_an_allowed_tag_or_none(tag_limit):
    for tags, saved in (("home / repairs", ["Home / Repairs"]), ("", [])):
        new = web_txn(i=8, description="New", tagNames=saved)
        site = FakeSite(None, new, listing=[[], [new]])
        with patch.object(writes, "read_url", AsyncMock(return_value="")):
            out = save(site, description="New", amount="4", account_id="11", tags=tags, date="2026-12-19")
        assert out.startswith("✅") and site.posted is not None


def test_edit_may_leave_an_outside_tag_in_place(tag_limit):
    site = FakeSite(web_txn(), web_txn(memo="new"))
    out = save(site, transaction_id="7", memo="new")
    assert out.startswith("✅") and site.posted["tagNames"] == "Groceries"
    site = FakeSite(web_txn(), web_txn(tagNames=["Groceries", "Home / Repairs"]))
    out = save(site, transaction_id="7", tags="groceries, home / repairs")
    assert out.startswith("✅") and site.posted["tagNames"] == "Groceries,Home / Repairs"


def test_edit_that_drops_an_outside_tag_is_refused(tag_limit):
    site = FakeSite(web_txn(), web_txn())
    out = save(site, transaction_id="7", tags="Home / Repairs")
    assert refused(out, 'Would remove: "Groceries"') and site.posted is None


def test_edit_checks_the_forms_tags_too(tag_limit):
    """Buxfer's API stops giving the tags, but its form still has one the edit would drop."""
    site = FakeSite(web_txn(tagNames=None), web_txn())
    out = save(site, transaction_id="7", tags="Home / Repairs")
    assert refused(out, 'Would remove: "Groceries"') and site.posted is None


def test_a_tag_that_does_not_exist_is_refused_even_if_allowed(tag_limit):
    site = FakeSite(web_txn(), web_txn())
    out = save(site, transaction_id="7", tags="Sample / New")
    assert 'No tag named "Sample / New"' in out and site.posted is None


# === edit_transactions ===

@pytest.mark.parametrize("ids", ["7", "7,8"])
@pytest.mark.parametrize("kwargs, row", [
    ({"tags_to_add": "Other"}, 'Would add: "Other"'), ({"tags_to_remove": "Other"}, 'Would remove: "Other"')])
def test_bulk_edit_refuses_outside_tags_before_asking(tag_limit, ids, kwargs, row):
    site = bulk.Site([bulk.txn(7), bulk.txn(8)])
    ctx, asked = fake_ctx()
    out = site.call(tools.bulk.edit_transactions, ids, ctx=ctx, **kwargs)
    assert refused(out, row) and site.posts == [] and asked == []


@pytest.mark.parametrize("ids", ["7", "7,8"])
def test_bulk_edit_leaves_outside_tags_alone(tag_limit, ids):
    site = bulk.Site([bulk.txn(7), bulk.txn(8)])
    out = site.call(tools.bulk.edit_transactions, ids, tags_to_add="Sample", memo="m", ctx=fake_ctx()[0])
    assert out.startswith("✅") and site.txns["7"]["tagNames"] == ["Other", "Sample"]


def test_one_edit_keeps_the_forms_tags_when_the_api_gives_none():
    site = bulk.Site([bulk.txn(7)])
    real = site.fetch_transaction

    async def fetch_transaction(tid):
        return {k: v for k, v in (await real(tid)).items() if k != "tagNames"}
    site.fetch_transaction = fetch_transaction
    site.call(tools.bulk.edit_transactions, "7", memo="m")
    assert site.posts[0][1]["tagNames"] == "Other"


# === split_transaction and unsplit_transaction ===

def split(tags, before=(), own="Other"):
    """Split transaction 7 into pieces with these tags; before: the tags of the pieces it has now."""
    site = bulk.Site([bulk.txn(7)], splits={"7": [("3:-", "1", "A", t) for t in before]} if before else None)
    real = site.get_form

    async def get_form(path, params=None):
        token, action, fields = await real(path, params)
        return token, action, {**fields, "tags": own} if path == "/transaction/split" else fields
    site.get_form = get_form
    out = site.call(tools.splits.split_transaction, "7", [P(amount="5", tags=t) for t in tags])
    return site, out


@pytest.mark.parametrize("tags, before, own, row", [
    (["Sample", ""], [], "Other", 'Would remove: "Other"'),         # a first split hides the transaction's own tag
    (["Sample", "Other"], [], "Sample", 'Would add: "Other"'),
    (["", ""], ["Other", ""], "", 'Would remove: "Other"'),
    (["Sample", "Other"], ["Sample", ""], "", 'Would add: "Other"'),
    (["Sample", ""], ["Sample", "", "Other"], "", 'Would remove: "Other"'),  # the piece that has it is dropped
])
def test_a_split_may_not_add_or_lose_an_outside_tag(tag_limit, tags, before, own, row):
    site, out = split(tags, before, own)
    assert refused(out, row) and site.posts == [] and len(site.splits.get("7", ())) == len(before)


@pytest.mark.parametrize("tags, before, own", [
    (["Other", "Other"], [], "Other"),
    (["Sample", "other"], [], "Other"),
    (["Sample", ""], [], ""),
    (["", "Other"], ["Other", ""], ""),
    (["Sample", "Other"], ["Sample", "", "Other"], ""),
])
def test_a_split_that_keeps_outside_tags_is_allowed(tag_limit, tags, before, own):
    site, out = split(tags, before, own)
    assert out.startswith("✅") and site.posts


@pytest.mark.parametrize("own, allowed", [("Other", True), ("", False)])
def test_unsplit_may_not_lose_an_outside_tag(tag_limit, own, allowed):
    site, _ = split(["Other", "Sample"], ["Other", ""], own)
    site.posts.clear()
    out = site.call(tools.splits.unsplit_transaction, "7")
    assert (out.startswith("✅") and site.posts) if allowed else (refused(out, 'Would remove: "Other"') and not site.posts)


# === upload_statement ===

def test_upload_does_not_import_tags_from_the_file(tag_limit):
    site = upload.Site()
    out = site.call(account_id="11", content=upload.OFX, file_name="s.ofx")
    assert "shouldImportTags" not in site.posts[0] and "not to import tags" in out and out.startswith("✅")
    site = upload.Site(csv=True)
    site.call(account_id="11", content=upload.CSV, file_name="s.csv", csv_columns="date,description,tags")
    assert site.uploads == [] and site.posts == []


def test_upload_refuses_a_tags_column_by_name(tag_limit):
    out = upload.Site(csv=True).call(account_id="11", content=upload.CSV, file_name="s.csv", csv_columns="date,Tags,amount")
    assert refused(out)


def test_a_csv_map_does_not_import_tags(tag_limit):
    site = upload.Site(csv=True)
    site.call(account_id="11", content=upload.CSV, file_name="s.csv", csv_columns="date,description,amount",
              date_format="YYYY/MM/DD")
    assert len(site.posts) == 2 and "shouldImportTags" not in site.posts[1]


@pytest.mark.parametrize("name, kind", [("s.qif", "auto"), ("s.ofx", "auto"), ("s.csv", "qif")])
def test_a_csv_under_another_name_gets_no_saved_map(tag_limit, name, kind):
    site = upload.Site(csv=True)
    out = site.call(account_id="11", content=upload.CSV, file_name=name, upload_type=kind)
    assert "shouldUsePreviousFieldMap" not in site.posts[0]
    assert len(site.posts) == 1 and "Nothing was imported yet" in out and "Call again with upload_type csv" in out
    out = site.call(account_id="11", content=upload.CSV, file_name=name, csv_columns="date,description,amount")
    assert name == "s.csv" or "only applies to CSV" in out
    site = upload.Site(csv=True)  # the advice works
    out = site.call(account_id="11", content=upload.CSV, file_name=name, upload_type="csv",
                    csv_columns="date,description,amount", date_format="YYYY/MM/DD")
    assert out.startswith("✅") and len(site.posts) == 2


def test_upload_without_a_limit_imports_tags():
    site = upload.Site()
    out = site.call(account_id="11", content=upload.OFX, file_name="s.ofx")
    assert site.posts[0]["shouldImportTags"] == "on" and "BUXFER_WRITE_TAGS" not in out


# === a transaction's own accounts: BUXFER_WRITE_ACCOUNTS ===

NONE = {"id": 0, "name": "None"}
TOOLS = {"delete": lambda site, ids: site.call(tools.bulk.delete_transactions, ids, ctx=fake_ctx()[0]),
         "edit": lambda site, ids: site.call(tools.bulk.edit_transactions, ids, memo="m", ctx=fake_ctx()[0])}


@pytest.fixture
def account_limit(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample Account")


def record_of(i, **fields):
    """A transaction with these fields just as given: bulk.txn builds its account from an id."""
    return {**bulk.txn(i), **fields}


def account_refused(out):
    return out.startswith("🔒") and "BUXFER_WRITE_ACCOUNTS" in out and "Nothing was changed" in out


UNREAD = [{"account": None}, {"account": {}}, {"account": NONE}, {"account": {"name": "Sample Account"}}, {"account": "Sample Account"},
          {"fromAccount": {"name": "Other Account"}}, {"fromAccount": {"id": 0, "name": "Other Account"}}, {"account": None, "fromAccount": NONE, "toAccount": NONE}]


@pytest.mark.parametrize("record", UNREAD)
@pytest.mark.parametrize("ids", ["7", "8,7"])  # 8's account is fine, but doesn't speak for 7
@pytest.mark.parametrize("name", TOOLS)
def test_a_transaction_without_a_readable_account_is_refused(account_limit, record, ids, name):
    site = bulk.Site([record_of(7, transactionType="loan", **record), bulk.txn(8)])
    out = TOOLS[name](site, ids)
    assert account_refused(out) and "Transaction 7:" in out and "Transaction 8:" not in out and site.posts == [], out


@pytest.mark.parametrize("args", [{"memo": "new"}, {"account_id": "11"}])
def test_save_needs_a_readable_account_too(monkeypatch, args):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = FakeSite(web_txn(account=None), web_txn())
    out = save(site, transaction_id="7", **args)
    assert account_refused(out) and site.posted is None, out


def test_a_split_needs_a_readable_account_on_every_piece(account_limit):
    pieces = [P(amount="5"), P(amount="5")]
    site = bulk.Site([record_of(7, account=None)])
    assert account_refused(site.call(tools.splits.split_transaction, "7", pieces)) and site.posts == []
    for tool, args in ((tools.splits.split_transaction, (pieces,)), (tools.splits.unsplit_transaction, ())):
        site = bulk.Site([bulk.txn(7)], splits={"7": [("3:-", "5", "A", ""), ("3:-", "5", "B", "")]})
        site.txns[site.splits["7"][1][4]]["account"] = None
        assert account_refused(site.call(tool, "7", *args)) and site.posts == []


@pytest.mark.parametrize("record, allowed", [
    ({"transactionType": "transfer", "account": None, "toAccount": {"id": 11}}, True),  # one-sided: no key for the other
    ({"transactionType": "transfer", "account": None, "toAccount": {"id": 11}, "fromAccount": NONE, "fromAccountId": None}, True),
    ({"transactionType": "transfer", "account": None, "toAccount": {"id": 11}, "fromAccountId": 12}, False),
    ({"transactionType": "transfer", "account": None, "toAccount": {"id": 11}, "fromAccount": {"id": 12}}, False),
])
def test_every_side_a_transfer_has_is_checked(account_limit, record, allowed):
    assert writes.accounts_known(record_of(7, **record))
    site = bulk.Site([record_of(7, **record)])
    out = TOOLS["edit"](site, "7")
    assert bool(site.posts) is allowed and ("BUXFER_WRITE_ACCOUNTS" in out) is not allowed, out


def test_without_an_account_limit_no_account_is_needed():
    site = bulk.Site([record_of(7, account=None)])
    TOOLS["edit"](site, "7")
    assert site.posts


@pytest.mark.parametrize("blank", ["", None, 0, "0"])
def test_a_blank_account_id_is_not_allowed_while_limited(monkeypatch, blank):
    write_policy.check({blank})
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    for ids in ({blank}, {"11", blank}):
        with pytest.raises(write_policy.PolicyError, match="names no account"):
            write_policy.check(ids)


def test_create_by_account_name_follows_the_limit(account_limit):
    accounts = [{"id": 11, "name": "Sample Account"}, {"id": 12, "name": "Other Account"}]
    new = web_txn(i=8, description="New")
    for name, sent in (("sample account", True), ("Other Account", False)):
        site = FakeSite(None, new, listing=[[], [new]])
        real = site.patches
        site.patches = lambda: [*real(), patch.object(apix, "fetch_items", AsyncMock(return_value=accounts)),
                                patch.object(writes, "read_url", AsyncMock(return_value=""))]
        out = save(site, description="New", amount="4", account_name=name, date="2026-12-19")
        assert (site.posted is not None) is sent and out.startswith("✅" if sent else "🔒"), out
        assert not sent or site.posted["accountId"] == "11"


@pytest.mark.parametrize("kwargs", [
    {"account_id": "11"}, {"transaction_type": "income", "account_id": "11"},
    {"transaction_type": "transfer", "from_account_id": "11"}, {"transaction_type": "transfer", "to_account_id": "11"},
    {"transaction_type": "transfer", "from_account_id": "11", "to_account_id": "12"},
    {"transaction_type": "transfer", "from_account_id": "12", "to_account_id": "11"},
    {"transaction_type": "transfer", "account_id": "11", "to_account_id": "12"}, {"transaction_type": "transfer", "account_id": "12", "to_account_id": "11"}])
def test_create_checks_every_account_it_names(monkeypatch, kwargs):
    given = {v for k, v in kwargs.items() if k != "transaction_type"}
    for limit in ("12", "11,12"):
        monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", limit)
        site = FakeSite(None, web_txn())
        out = save(site, description="New", amount="4", date="2026-12-19", **kwargs)
        if limit == "12":
            assert out.startswith("🔒") and "BUXFER_WRITE_ACCOUNTS" in out and "account 11 " in out and site.posted is None
        else:
            assert {site.posted[k] for k in ("accountId", "fromAccountId", "toAccountId")} - {""} == given


# === settings with a mistake ===

@pytest.mark.parametrize("name", ["BUXFER_WRITE", "BUXFER_WRITE_TAG", "BUXFER_WRITES_ACCOUNTS", "buxfer_write_tags",
                                  "BUXFER_WRITE_ACCOUNTS ", "BUXFER_ALLOW_DELET", "BUXFER_ALLOW", "buxfer_allow_delete",
                                  "BUXFER_WRITE_REPEAT"])
def test_a_misspelled_setting_stops_every_tool(monkeypatch, name):
    monkeypatch.setenv(name, "a private value")
    for tool, args in (("list_accounts", {}), ("sign_in", {}), ("delete_transactions", {"transaction_ids": "7"})):
        with patch.object(apix, "fetch_items", AsyncMock(side_effect=AssertionError("called Buxfer"))), \
             patch.object(apix, "fetch_transaction", AsyncMock(side_effect=AssertionError("called Buxfer"))):
            text, is_error = call_server(tool, args)
        assert is_error and text.startswith("❌") and f'"{name.strip()}' in text and "restart the app" in text
        assert "BUXFER_WRITE_ACCOUNTS, BUXFER_WRITE_TAGS" in text and "private value" not in text
        assert "leaving out an account, tag or repeat limit allows every" in text


@pytest.mark.parametrize("name", write_policy.LIMITS)
@pytest.mark.parametrize("value", ["", "  ", " , "])
def test_an_empty_limit_stops_every_tool(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    text, is_error = call_server("list_accounts", {})
    assert is_error and f"{name} is empty" in text


def test_writes_check_the_settings_too(monkeypatch):
    """Even when a tool isn't called through the server."""
    monkeypatch.setenv("BUXFER_WRITE_TAG", "Sample")
    site = FakeSite(web_txn(), web_txn())
    out = save(site, transaction_id="7", memo="x")
    assert out.startswith("🔒") and "BUXFER_WRITE_TAG" in out and site.posted is None


def test_good_settings_and_unset_limits_are_fine(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITES", "")
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample")
    monkeypatch.setenv("BUXFER_REQUEST_DELAY", "1")
    assert write_policy.settings_problem() == ""
    monkeypatch.setenv("BUXFER_ALLOW_DELETE", "no")
    assert write_policy.settings_problem() == ""
    for name in write_policy.SETTINGS:
        monkeypatch.delenv(name, raising=False)
    assert write_policy.settings_problem() == ""


def test_start_logs_the_mistake_and_still_answers(monkeypatch, caplog):
    monkeypatch.setenv("BUXFER_WRITE_TAG", "Sample")
    with patch.object(server.mcp, "run") as ran:
        server.main()
    assert ran.called and any("BUXFER_WRITE_TAG" in r.getMessage() and r.levelname == "ERROR" for r in caplog.records)
