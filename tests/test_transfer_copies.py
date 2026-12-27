"""Stopping a transfer that would probably be in Buxfer twice (docs/design.md, Safeguards)."""
import asyncio
import datetime
from unittest.mock import AsyncMock, patch

import pytest

from buxfer_mcp import apix, credentials, public_api, tools, transfers, writes

pytestmark = pytest.mark.usefixtures("allow_writes")

A, B, C = ({"id": i, "name": f"Sample {n}"} for i, n in ((11, "A"), (12, "B"), (13, "C")))


def txn(i, source=None, target=None, account=None, kind="transfer", date="2026-06-10", amount=500, **extra):
    sides = {k: v for k, v in (("fromAccount", source), ("toAccount", target), ("account", account)) if v}
    return {"id": i, "description": f"Move {i}", "date": date, "transactionType": kind, "tagNames": [],
            "status": "cleared", "totalAmount": amount, "memo": "", "isSplit": False, "canEdit": True, **sides, **extra}


class Site:
    """A Buxfer that holds transactions, lists them by account, dates and amount, and saves what is posted.
    form: fields in which its edit form differs from the record."""

    def __init__(self, *rows, broken_search=False, form=None):
        self.form = form or {}
        self.rows, self.queries, self.posted, self.broken_search = {str(t["id"]): t for t in rows}, [], [], broken_search

    async def fetch_transaction(self, i):
        return self.rows[str(i)]

    async def fetch_transactions(self, q, limit, start=1):
        self.queries.append(q)
        if "keywords" in q and self.broken_search:
            raise apix.Problem("Buxfer returned an error")
        found = []
        for t in self.rows.values():
            ids = {str((t.get(k) or {}).get("id")) for k in ("account", "fromAccount", "toAccount")}
            future = t["date"] > datetime.date.today().isoformat()
            if (q["accountId"] in ids and q["startDate"] <= t["date"] <= q["endDate"] and (not future or "keywords" in q)
                    and ("keywords" not in q or set(q["keywords"].lower().split()) & set(t["description"].lower().split()))
                    and ("amount" not in q or float(q["amount"]) == t["totalAmount"])):
                found.append(t)
        return found, False

    async def get_form(self, path, params=None):
        fields = {f: "" for f in tools.transactions.FORM_FIELDS}
        no_side = "0"  # as Buxfer's edit form has it
        if path == "/transaction/edit":
            t = self.rows[str(params["id"])]
            source, target, account = (str((t.get(k) or {}).get("id", "")) for k in ("fromAccount", "toAccount", "account"))
            if t["transactionType"] == "income":
                target = account
            elif t["transactionType"] == "expense":
                source = account
            fields.update(parentTid=str(t["id"]), description=t["description"], amount=f"{t['totalAmount']:,}", status="0",
                          accountId=account or source or target, fromAccountId=source, toAccountId=target)
            if t["transactionType"] == "transfer":
                fields.update(fromAccountId=source or no_side, toAccountId=target or no_side)
            fields.update(self.form)
        return "tok", "/w/transaction/add", fields

    async def post_form(self, action, token, fields):
        self.posted.append(fields)
        i = fields.get("parentTid") or "99"
        accounts = {str(a["id"]): a for a in (A, B, C)}
        fields = {**fields, **{k: "" for k in self.left_out(fields)}}
        self.rows[i] = txn(int(i), accounts.get(fields["fromAccountId"]), accounts.get(fields["toAccountId"]),
                           date=datetime.datetime.strptime(fields["date"], "%d %b %Y").date().isoformat(),
                           amount=float(fields["amount"].replace(",", "")), description=fields["description"])

    def left_out(self, fields):
        """The sides that Buxfer doesn't save, though it answers OK: a new account of a changed transfer, when that
        account has a copy a few days apart."""
        old = self.rows.get(fields.get("parentTid"))
        if not old or fields["transType"] != "6":
            return []
        day = datetime.datetime.strptime(fields["date"], "%d %b %Y").date()
        out, sides = [], (fields["fromAccountId"], fields["toAccountId"])
        for side, account, other in (("from", *sides), ("to", *sides[::-1])):
            if account and transfers.side_id(old, f"{side}Account") != account and any(
                    t is not old and transfers.is_copy(t, side, account, other, old["totalAmount"])
                    and abs((datetime.date.fromisoformat(t["date"]) - day).days) <= 5 for t in self.rows.values()):
                out.append(f"{side}AccountId")
        return out

    def save(self, tool=None, **kwargs):
        with patch.object(credentials, "get_session", return_value="s=1"), \
             patch.multiple(apix, fetch_transaction=self.fetch_transaction, fetch_transactions=self.fetch_transactions,
                            get_form=self.get_form, post_form=self.post_form), \
             patch.object(writes, "read_url", AsyncMock(return_value="")):
            return asyncio.run((tool or tools.transactions.save_transaction)(**kwargs))

    def sides(self, n=0):
        return self.posted[n]["fromAccountId"], self.posted[n]["toAccountId"]


def test_setting_the_other_account_stops_at_a_likely_copy():
    site = Site(txn(7, A, description="Transfer To Account 32100 ab12345"),
                txn(8, target=B, date="2026-06-13", description="Transfer From Account 12300 AB12345"))
    out = site.save(transaction_id="7", to_account_id="12")
    assert out.startswith("❌ Not saved: transaction 7 may already be in Buxfer a second time") and not site.posted
    assert "• 8 | 2026-06-13 | transfer | 500.00" in out and 'same code in both descriptions: "ab12345"' in out
    assert "7, 8 in not_duplicates" in out and "save a new transfer" in out and "delete_transactions" in out
    assert "will probably not work" in out and out.index("Ask the person about both") < out.index("save a new transfer")


def test_the_caller_can_say_that_it_is_another_transfer():
    site = Site(txn(7, A), txn(8, target=B), txn(9, target=B))
    out = site.save(transaction_id="7", to_account_id="12", not_duplicates=["8"])
    assert out.startswith("❌ Not saved") and "• 9 |" in out and "• 8 |" not in out and not site.posted
    out = site.save(transaction_id="7", to_account_id="12", not_duplicates=["8", "9"])
    assert site.sides() == ("11", "12") and "not_duplicates" not in site.posted[0]
    # Buxfer answered OK, but left the new account out: never a ✅
    assert out.startswith("⚠️ Transaction updated, but not with the accounts asked for")
    assert "to account: asked for 12, Buxfer has none" in out and "Don't send this again" in out
    assert "from account:" not in out and len(site.posted) == 1
    assert "isn't a transaction id" in site.save(transaction_id="7", to_account_id="12", not_duplicates=["all"])


@pytest.mark.parametrize("other, stops", [
    (dict(target=B), True), (dict(source=A, target=B), True),            # its own copy; the whole transfer
    (dict(account=B, kind="income"), True), (dict(account=B, kind="refund"), True),
    (dict(account=B, kind="expense"), False), (dict(source=B), False),   # money going out
    (dict(source=C, target=B), False),                                   # from a third account
    (dict(target=B, date="2026-06-05"), True), (dict(target=B, date="2026-06-15"), True),
    (dict(target=B, date="2026-06-04"), False), (dict(target=B, date="2026-06-16"), False),
    (dict(target=B, amount=498.5), False),                               # a fee
    (dict(target=B, isForecastTransaction=True), False),
    (dict(target=B, fromAccount={"id": 0, "name": "None"}), True)])
def test_what_counts_as_a_copy(other, stops):
    site = Site(txn(7, A), txn(8, **other))
    out = site.save(transaction_id="7", to_account_id="12")
    assert out.startswith("❌ Not saved" if stops else "✅") and bool(site.posted) != stops


def test_accounts_that_save_as_asked_need_no_warning():
    far = Site(txn(7, A), txn(8, target=B, date="2026-05-31"))
    for site in (far, Site(txn(7, A))):
        assert site.save(transaction_id="7", to_account_id="12").startswith("✅") and site.rows["7"]["toAccount"] == B


@pytest.mark.parametrize("asked, record, fields", [
    ({"account": "11"}, dict(account=B, kind="expense"), ["account"]), ({"account": "12"}, dict(account=B, kind="income"), []),
    ({"from account": "11", "to account": "12"}, dict(source=C, target=B), ["from account"]),
    ({"from account": "", "to account": "12"}, dict(source=A, target=B), ["from account"]),
    ({"from account": "11", "to account": ""}, dict(source=A, toAccount={"id": 0, "name": "None"}), []), ({}, dict(source=A), [])])
def test_every_kind_of_account_is_compared(asked, record, fields):
    assert list(tools.transactions.account_diffs(asked, txn(7, **record))) == fields


def test_an_account_lost_in_another_edit_is_noticed():
    """Not seen live: the whole form is posted, so Buxfer could leave an account out of any edit."""
    for tool, args in ((None, {"transaction_id": "7"}), (tools.bulk.edit_transactions, {"transaction_ids": ["7"]})):
        site = Site(txn(7, A, B), txn(8, target=B))
        site.left_out = lambda fields: ["toAccountId"]
        out = site.save(tool, **args, description="New")
        assert out.startswith("⚠️") and "to account: asked for 12, Buxfer has none" in out


@pytest.mark.parametrize("before, kind, account", [
    (dict(target=B), "income", "12"), (dict(target=B), "expense", "12"), (dict(source=A), "refund", "11"),
    (dict(source=A, target=B), "income", "12"), (dict(source=A, target=B), "expense", "11"),
    (dict(account=A, kind="income"), "expense", "11")])
def test_a_transfer_made_another_type_takes_its_account_from_the_record(before, kind, account):
    site = Site(txn(7, **before), form={"accountId": ""})
    site.save(transaction_id="7", transaction_type=kind)
    side = "toAccountId" if kind in ("income", "refund") else "fromAccountId"
    assert site.posted[0]["accountId"] == site.posted[0][side] == account


def test_spaces_around_an_id_are_dropped():
    site = Site(txn(7, A))
    assert site.save(transaction_id="7", to_account_id=" 12 ").startswith("✅") and site.sides() == ("11", "12")


def test_adding_the_source_looks_for_money_going_out():
    for other in (dict(source=A), dict(account=A, kind="expense")):
        site = Site(txn(7, target=B), txn(8, **other))
        assert "• 8 |" in site.save(transaction_id="7", from_account_id="11") and not site.posted
    site = Site(txn(7, target=B), txn(8, account=A, kind="income"))
    assert site.save(transaction_id="7", from_account_id="11").startswith("✅") and site.sides() == ("11", "12")


def test_a_match_uses_the_new_amount_and_date():
    site = Site(txn(7, A, date="2026-01-01", amount=1), txn(8, target=B, amount=1234.5))
    out = site.save(transaction_id="7", to_account_id="12", amount=1234.5, date="2026-06-10")
    assert "• 8 |" in out and not site.posted


def test_a_copy_that_shares_a_code_comes_first():
    site = Site(txn(7, A, description="Out ref99887"), txn(8, target=B), txn(9, target=B, description="In REF99887"))
    out = site.save(transaction_id="7", to_account_id="12")
    assert out.index("• 9 |") < out.index("• 8 |") and out.count("same code") == 1


def test_other_edits_look_for_nothing():
    site = Site(txn(7, A, B), txn(8, A, B))
    assert site.save(transaction_id="7", description="New").startswith("✅")
    assert site.save(transaction_id="7", from_account_id="12", to_account_id="11").startswith("✅")  # turned round
    assert site.save(transaction_id="7", transaction_type="transfer", amount=5).startswith("✅")
    assert site.sides(2) == ("12", "11") and len(site.queries) == 2  # only for turning it round
    one_sided = Site(txn(7, A), txn(8, target=B))
    assert one_sided.save(transaction_id="7", description="New").startswith("✅") and not one_sided.queries


def test_moving_one_side_looks_only_in_the_new_account():
    site = Site(txn(7, A, B), txn(8, target=C), txn(9, A))
    out = site.save(transaction_id="7", to_account_id="13")
    assert "• 8 |" in out and "• 9 |" not in out and [q["accountId"] for q in site.queries] == ["13"]


@pytest.mark.parametrize("before, args, sides", [
    (dict(source=A), {"to_account_id": "12"}, ("11", "12")),
    (dict(target=B), {"from_account_id": "11"}, ("11", "12")),
    (dict(source=A, target=B), {"to_account_id": "13"}, ("11", "13")),
    (dict(account=A, kind="expense"), {"transaction_type": "transfer", "to_account_id": "12"}, ("11", "12")),
    (dict(account=B, kind="income"), {"transaction_type": "transfer", "from_account_id": "11"}, ("11", "12")),
    (dict(account=B, kind="income"), {"transaction_type": "transfer"}, ("", "12"))])
def test_a_side_that_is_not_passed_stays(before, args, sides):
    """It used to be emptied, which moved the transfer to the other account instead of adding that account."""
    site = Site(txn(7, **before))
    assert site.save(transaction_id="7", **args).startswith("✅") and site.sides() == sides


@pytest.mark.parametrize("empty", ["", "0", "13"])
def test_the_kept_side_comes_from_the_record_not_the_form(empty, monkeypatch):
    """The limit is checked against the record: an account that only the form has must never be saved."""
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = Site(txn(7, A), form={"toAccountId": empty})
    assert site.save(transaction_id="7", from_account_id="11").startswith("✅") and site.sides() == ("11", "")


def test_a_form_with_0_for_the_empty_side_looks_for_nothing():
    site = Site(txn(7, A), form={"toAccountId": "0"})
    assert site.save(transaction_id="7", description="New").startswith("✅") and not site.queries


@pytest.mark.parametrize("before, args, says", [
    (dict(target=B), {"account_id": "11"}, "which side"),
    (dict(account=B, kind="income"), {"transaction_type": "transfer", "account_id": "12", "from_account_id": "11"}, "which side"),
    (dict(source=A, target=B), {"to_account_id": "11"}, "two different accounts"),
    (None, {"account_id": "13", "from_account_id": "11", "to_account_id": "12"}, "source once"),
    (None, {"from_account_id": "11", "to_account_id": "11"}, "two different accounts")])
def test_unclear_sides_are_refused(before, args, says):
    site = Site(txn(7, **before)) if before else Site()
    out = site.save(**({"transaction_id": "7"} if before else NEW), **args)
    assert out.startswith("❌") and says in out and not site.posted


def test_a_side_whose_account_changes_direction_is_checked():
    site = Site(txn(7, A, B), txn(8, B))
    assert "• 8 |" in site.save(transaction_id="7", from_account_id="12", to_account_id="13") and not site.posted
    site = Site(txn(7, account=A, kind="income"), txn(8, A))
    out = site.save(transaction_id="7", transaction_type="transfer", from_account_id="11", to_account_id="12")
    assert "• 8 |" in out and not site.posted


def test_an_expense_made_a_transfer_is_checked():
    site = Site(txn(7, account=A, kind="expense"), txn(8, account=B, kind="income"))
    out = site.save(transaction_id="7", transaction_type="transfer", to_account_id="12")
    assert "• 8 | 2026-06-10 | income" in out and not site.posted


NEW = dict(description="Move money", amount=500, transaction_type="transfer", date="2026-06-10")


@pytest.mark.parametrize("copy", [txn(8, A), txn(8, target=B), txn(8, A, B)])
def test_a_new_transfer_between_two_accounts_is_checked_on_both_sides(copy):
    site = Site(copy)
    out = site.save(**NEW, from_account_id="11", to_account_id="12")
    assert out.startswith("❌ Not saved: this new transfer") and out.count("• 8 |") == 1 and not site.posted
    assert "don't add another" in out and "Leave the rest alone" in out and "delete" not in out
    out = site.save(**NEW, from_account_id="11", to_account_id="12", not_duplicates=["8"])
    assert out.startswith("✅") and len(site.posted) == 1


def test_a_new_one_sided_transfer_is_not_checked():
    site = Site(txn(8, target=B))
    assert site.save(**NEW, to_account_id="12").startswith("✅")
    assert not any("amount" in q for q in site.queries)


@pytest.mark.parametrize("broken", [False, True])
def test_a_future_copy_is_searched_for_by_keyword(broken):
    """Buxfer leaves future dates out of a list. A description it can't search for doesn't block the save."""
    day = (datetime.date.today() + datetime.timedelta(days=10)).isoformat()
    site = Site(txn(7, A, date=day), txn(8, target=B, date=day), broken_search=broken)
    out = site.save(transaction_id="7", to_account_id="12")
    # Not found, so it's sent, and Buxfer leaves the account out: the read-back still notices
    assert out.startswith("⚠️ Transaction updated, but not" if broken else "❌ Not saved") and bool(site.posted) == broken
    assert ("may have been missed" in out) == broken


def test_a_check_that_fails_saves_nothing():
    site = Site(txn(7, A))
    site.fetch_transactions = AsyncMock(side_effect=apix.Problem("Buxfer returned an error"))
    assert site.save(transaction_id="7", to_account_id="12").startswith("❌") and not site.posted


def test_an_account_outside_the_limit_is_refused_before_looking(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = Site(txn(7, A), txn(8, target=B))
    out = site.save(transaction_id="7", to_account_id="12")
    assert out.startswith("🔒") and not site.queries and not site.posted


@pytest.mark.parametrize("args, noted", [
    ({"transaction_id": "7", "to_account_id": "12"}, True), ({**NEW, "from_account_id": "11", "to_account_id": "12"}, True),
    ({**NEW, "account_id": "11", "to_account_id": "12"}, True), ({**NEW, "to_account_id": "12"}, False),
    ({"transaction_id": "7", "description": "New"}, False)])
def test_the_public_api_says_that_it_did_not_look(args, noted):
    with patch.object(credentials, "get_session", return_value=""), patch.object(credentials, "get_token", return_value="t"), \
         patch.object(public_api, "public_set_transaction", AsyncMock(return_value="✅ ok")):
        out = asyncio.run(tools.transactions.save_transaction(**args))
    assert out.startswith("✅ ok") and ("Not checked for duplicates" in out) == noted


def test_codes():
    assert transfers.codes("Transfer To Account 321 CAxy9012, ref: 77-12345") == {"caxy9012", "12345"}
    assert transfers.codes(None) == set()
