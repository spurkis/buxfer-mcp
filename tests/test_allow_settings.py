"""BUXFER_ALLOW_DELETE and BUXFER_ALLOW_RECONCILE, and how rules follow the account limit."""
from unittest.mock import AsyncMock, patch

import pytest

from buxfer_mcp import apix, credentials, public_api, tools, write_policy

import test_website_bulk_split as bulk
import test_website_deletes as deletes
import test_website_tags_rules as rules
import test_website_upload as upload
from test_hardening import call as call_server
from test_website_writes import FakeSite, call as save, run, web_txn

pytestmark = pytest.mark.usefixtures("allow_writes")

P, RF, RA = tools.splits.SplitPiece, tools.rules.RuleFilter, tools.rules.RuleAction
DELETE, RECONCILE = "BUXFER_ALLOW_DELETE", "BUXFER_ALLOW_RECONCILE"
YES, NO = [None, "yes", "TRUE", " on "], ["no", "False", " OFF "]


@pytest.fixture
def setting(monkeypatch):
    def set_to(name, value):
        monkeypatch.delenv(name, raising=False) if value is None else monkeypatch.setenv(name, value)
    return set_to


def refused(out, name):
    return out.startswith("🔒") and f"{name} is no" in out and "Nothing was changed" in out


# === the values ===

@pytest.mark.parametrize("name", [DELETE, RECONCILE])
@pytest.mark.parametrize("value", ["", " ", "maybe", "0", "none", "no, yes"])
def test_an_unclear_value_stops_every_tool(setting, name, value):
    setting(name, value)
    text, is_error = call_server("list_accounts", {})
    assert is_error and f"{name} must be `yes` or `no`" in text and (not value.strip() or f"`{value}`" not in text)
    site = deletes.Site([deletes.txn(7)])  # and a write that isn't called through the server
    assert deletes.call(site, "7").startswith("🔒") and site.deleted == []


@pytest.mark.parametrize("value", YES + NO)
def test_the_switches_alone_turn_nothing_on(setting, monkeypatch, value):
    setting(DELETE, value)
    setting(RECONCILE, value)
    monkeypatch.delenv("BUXFER_WRITES")
    assert write_policy.settings_problem() == ""
    for check in (write_policy.check_delete, write_policy.check_reconcile):
        with pytest.raises(write_policy.PolicyError, match="writes are off"):
            check()


# === BUXFER_ALLOW_DELETE ===

@pytest.mark.parametrize("value", YES)
def test_deletes_work_when_allowed(setting, value):
    setting(DELETE, value)
    site = deletes.Site([deletes.txn(7)])
    assert deletes.call(site, "7").startswith("🗑️") and site.deleted == ["7"]
    site = rules.Site()
    assert site.call(tools.tags.delete_tags, "Other").startswith("🗑️")
    assert site.call(tools.rules.delete_rules, "500").startswith("🗑️")


@pytest.mark.parametrize("value", NO)
def test_deletes_are_refused_before_asking(setting, value):
    setting(DELETE, value)
    site = deletes.Site([deletes.txn(7), deletes.txn(8)])
    for ids in ("7", "7,8"):
        ctx, asked = deletes.fake_ctx()
        assert refused(deletes.call(site, ids, ctx), DELETE) and site.deleted == [] and asked == []
    site = rules.Site()
    ctx, asked = rules.fake_ctx()
    assert refused(site.call(tools.tags.delete_tags, "Sample / Sub, Other", ctx), DELETE)
    assert refused(site.call(tools.rules.delete_rules, "500, 501", ctx), DELETE)
    assert site.posts == [] and asked == []


def split_site(pieces=3):
    amounts = {3: ("5", "3", "2"), 2: ("6", "4")}[pieces]
    return bulk.Site([bulk.txn(7)], splits={"7": [("3:-", a, "A", "Other") for a in amounts]})


def test_splits_may_not_lose_pieces_without_deletes(setting):
    setting(DELETE, "no")
    site = split_site()
    two = [P(amount="6", tags="Other"), P(amount="4", tags="Other")]
    assert refused(site.call(tools.splits.unsplit_transaction, "7"), DELETE)
    assert refused(site.call(tools.splits.split_transaction, "7", two), DELETE)
    assert site.posts == [] and len(site.splits["7"]) == 3
    # a first split, the same number of pieces and more pieces delete nothing
    for site in (bulk.Site([bulk.txn(7)]), split_site(2)):
        assert site.call(tools.splits.split_transaction, "7", two).startswith("✅")
    three = [P(amount="5"), P(amount="3"), P(amount="2")]
    assert split_site(2).call(tools.splits.split_transaction, "7", three).startswith("✅")


def test_other_changes_still_work_without_deletes(setting):
    setting(DELETE, "no")
    assert save(FakeSite(web_txn(), web_txn(memo="m")), transaction_id="7", memo="m").startswith("✅")
    site = rules.Site()
    assert site.call(tools.tags.save_tag, tag_id="3", new_name="Third").startswith("✅")
    assert site.call(tools.rules.save_rule, [RF(field="account", value="11")], [RA(action="tag_add", value="Sample")],
                     rule_id="500").startswith("✅")


# === BUXFER_ALLOW_RECONCILE ===

@pytest.mark.parametrize("value", YES)
def test_reconciling_works_when_allowed(setting, value):
    setting(RECONCILE, value)
    site = FakeSite(web_txn(), web_txn(status="reconciled"))
    assert save(site, transaction_id="7", status="reconciled").startswith("✅") and site.posted["status"] == "2"


@pytest.mark.parametrize("value", NO)
@pytest.mark.parametrize("status", ["reconciled", "Reconciled"])
def test_save_may_not_reconcile(setting, value, status):
    setting(RECONCILE, value)
    site = FakeSite(web_txn(), web_txn(status="reconciled"))
    assert refused(save(site, transaction_id="7", status=status, memo="m"), RECONCILE) and site.posted is None
    site = FakeSite(None, web_txn())
    out = save(site, description="x", amount="1", account_id="11", status=status)
    assert refused(out, RECONCILE) and site.posted is None


@pytest.mark.parametrize("before, args", [
    ("reconciled", {"memo": "m"}), ("reconciled", {"memo": "m", "status": "reconciled"}),
    ("reconciled", {"status": "cleared"}), ("cleared", {"status": "pending"})])
def test_other_edits_are_allowed_without_reconciling(setting, before, args):
    setting(RECONCILE, "no")
    site = FakeSite(web_txn(status=before), web_txn(**{"status": before, **args}))
    assert save(site, transaction_id="7", **args).startswith("✅") and site.posted is not None


@pytest.mark.parametrize("ids", ["7", "7,8"])
def test_bulk_edit_may_not_reconcile(setting, ids):
    setting(RECONCILE, "no")
    site = bulk.Site([bulk.txn(7), bulk.txn(8, status="reconciled")])
    ctx, asked = bulk.fake_ctx()
    assert refused(site.call(tools.bulk.edit_transactions, ids, status="reconciled", ctx=ctx), RECONCILE)
    assert site.posts == [] and asked == []
    assert site.call(tools.bulk.edit_transactions, "8", status="reconciled", memo="m").startswith("✅")
    assert site.call(tools.bulk.edit_transactions, ids, memo="m", ctx=ctx).startswith("✅")


@pytest.mark.parametrize("status", [" reconciled", "2", "reconciled "])
def test_the_public_api_gets_no_unknown_status(status):
    with patch.object(credentials, "get_session", return_value=""), \
         patch.object(credentials, "get_token", return_value="t"), \
         patch.object(public_api, "public_set_transaction", AsyncMock(return_value="✅ ok")) as post:
        out = run(tools.transactions.save_transaction(description="d", amount="1", account_id="11", status=status))
    assert not post.called and "status must be" in out


MENU = [("0", "Cleared"), ("1", "Pending"), ("2", "Reconciled")]


@pytest.mark.parametrize("options", [{}, {"f-0": MENU}, {"f-0": [("7", "Reconciled"), ("8", "Cleared"), ("9", "Pending")]}])
def test_a_rules_status_is_read_from_the_menu(options):
    for label in ("Reconciled", "Cleared", "pending"):
        sent = tools.rules.match_choice(options, "f-1", label)
        assert tools.rules.may_reconcile(options, "f-1", sent) == (label == "Reconciled")
    assert tools.rules.may_reconcile({}, "f-0", "2") and tools.rules.may_reconcile({}, "f-0", "new status")
    assert not tools.rules.may_reconcile({}, "f-0", "0")


@pytest.mark.parametrize("rule_id", ["", "500"])
@pytest.mark.parametrize("status", ["Reconciled", "2"])
def test_a_rule_may_not_reconcile(setting, rule_id, status):
    site = rules.Site()
    args = ([RF(field="account", value="11")], [RA(action="tag_add", value="Sample"), RA(action="status_edit", value=status)])
    with patch.object(apix, "parse_form_options", return_value={"value-status_edit-action-0": MENU}):
        setting(RECONCILE, "no")
        assert refused(site.call(tools.rules.save_rule, *args, rule_id=rule_id), RECONCILE) and site.posts == []
        args[1][1].value = "Cleared"
        assert site.call(tools.rules.save_rule, *args, rule_id=rule_id).startswith("✅")
        setting(RECONCILE, None)
        args[1][1].value = status
        assert site.call(tools.rules.save_rule, *args, rule_id=rule_id).startswith("✅")
    assert site.posts[-1][1]["value-status_edit-action-1"] == "2"


class UploadSite(upload.Site):
    """An account with 3 Reconciled transactions; an upload adds some more."""

    def __init__(self, more=0, **kwargs):
        super().__init__(**kwargs)
        self.more, self.counted = more, 0

    async def fetch_total(self, params):
        if "status" not in params:
            return await super().fetch_total(params)
        assert params == {"accountId": "11", "status": "reconciled"}
        self.counted += 1
        return 3 + (self.more if self.total > 5 else 0)


@pytest.mark.parametrize("value, more, warned", [("no", 0, False), ("no", 1, True), ("no", 2, True), (None, 1, False)])
def test_an_upload_that_reconciles_is_reported(setting, value, more, warned):
    setting(RECONCILE, value)
    site = UploadSite(more)
    out = site.call(account_id="11", content=upload.OFX, file_name="s.ofx")
    assert out.startswith("⚠️" if warned else "✅") and (f"{more} more Reconciled" in out) == warned
    assert site.counted == (2 if value else 0)
    assert ("check for new Reconciled ones" in out) == (value == "no")  # which can't see future rows either
    site = UploadSite(more, csv=True)
    out = site.call(account_id="11", content=upload.CSV, file_name="s.csv", csv_columns="date,description,amount",
                    date_format="YYYY/MM/DD")
    assert ("more Reconciled" in out) == warned


# === rules and BUXFER_WRITE_ACCOUNTS ===

TRANSFERS = ["transfer_set_source", "transfer_set_destination"]


def rule(action, value, account="11", match="equal"):
    return {"id": 502, "data": {"filters": [{"filter": "account", "matchType": match, "value": account}],
                                "actions": [{"action": action, "value": value}]}}


@pytest.mark.parametrize("action", TRANSFERS)
def test_a_transfer_account_is_not_an_account_filter(monkeypatch, action):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
    site = rules.Site()
    to_allowed = [rules.TRANSFER, RA(action=action, value="11")]
    for filters in ([RF(field="description", value="x")], [RF(field="account", match="!=", value="11")]):
        out = site.call(tools.rules.save_rule, filters, to_allowed)
        assert out.startswith("🔒") and "account = ..." in out
    out = site.call(tools.rules.save_rule, [RF(field="account", value="11")],
                    [rules.TRANSFER, RA(action=action, value="Live Account")])
    assert out.startswith("🔒") and "account 12" in out and site.posts == []
    assert site.call(tools.rules.save_rule, [RF(field="account", value="11")], to_allowed).startswith("✅")


@pytest.mark.parametrize("action", TRANSFERS)
@pytest.mark.parametrize("value, allowed", [
    ("11", True), (11, True), ({"id": 11, "name": "x"}, True), ([{"id": 11}], True),
    ("12", False), (12, False), ({"id": 12, "name": "x"}, False), ([{"id": 11}, {"id": 12}], False),
    (None, False), ("", False), ([], False), ({"name": "x"}, False), (0, False)])  # unreadable: refused
def test_an_old_rules_transfer_accounts_are_checked(monkeypatch, action, value, allowed):
    for call in (lambda s: s.call(tools.rules.delete_rules, "502"),
                 lambda s: s.call(tools.rules.save_rule, [RF(field="account", value="11")],
                                  [RA(action="tag_add", value="Sample")], rule_id="502")):
        monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
        site = rules.Site()
        site.rules.append(rule(action, value))
        out = call(site)
        assert bool(site.posts) == allowed and (allowed or out.startswith("🔒") and "BUXFER_WRITE_ACCOUNTS" in out)
        monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "all")
        site = rules.Site()
        site.rules.append(rule(action, value))
        call(site)
        assert site.posts


def test_an_account_named_unknown_lets_no_unreadable_one_through(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11, unknown")
    site = rules.Site()
    site.rules.append(rule("transfer_set_source", {"name": "x"}))
    out = site.call(tools.rules.delete_rules, "502")
    assert out.startswith("🔒") and "couldn't be read" in out and site.posts == []


def test_a_filter_on_account_0_does_not_limit_a_rule(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = rules.Site()
    site.rules.append(rule("tag_add", [{"name": "Sample"}], account=0))
    assert site.call(tools.rules.delete_rules, "502").startswith("🔒")
    out = site.call(tools.rules.save_rule, [RF(field="account", value="0")], [RA(action="tag_add", value="Sample")])
    assert out.startswith("🔒") and site.posts == []
