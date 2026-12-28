"""edit_transactions (bulk edit), split_transaction and unsplit_transaction on the website."""
from unittest.mock import patch

import pytest

from buxfer_mcp import apix, tools

import support
from support import fake_ctx, patched, run, signed_in

pytestmark = pytest.mark.usefixtures("allow_writes")

TAGS = [{"id": 1, "name": "Sample"}, {"id": 2, "name": "Sample / Child"}, {"id": 3, "name": "Other"}]


def txn(i, account=11, **extra):
    return support.txn(i, account, **{"totalAmount": 10, "amount": -10, "tagNames": ["Other"], "memo": "", **extra})


def split_form(tid, rows=(), top_type="3:-", amount="10"):
    f = {"tid": str(tid), "transactionDate": "19 Dec", "transaction-type": top_type, "transaction-amount": amount,
         "description": f"Txn {tid}", "tags": "Other"}
    for i in range(tools.splits.SPLIT_ROWS):
        f.update({f"date-{i}": "19 Dec", f"transaction-{i}-type": top_type, f"transaction-{i}-amount": "",
                  f"desc-{i}": "", f"tags-{i}": ""})
    for i, (code, amt, desc, tags, pid) in enumerate(rows):
        f.update({f"transaction-{i}-type": code, f"transaction-{i}-amount": amt, f"desc-{i}": desc, f"tags-{i}": tags,
                  f"parentTid-{i}": pid, f"status-{i}": "0"})
    return f


class Site:
    """Fake website: transactions by id, the bulk-edit dialog, the split form; records every post."""

    def __init__(self, txns, apply=True, bulk_tids=None, splits=None, piece_account=11, edit_tid=None):
        self.txns = {str(t["id"]): t for t in txns}
        self.posts, self.apply, self.bulk_tids, self.edit_tid = [], apply, bulk_tids, edit_tid
        self.splits = {}                    # tid -> rows (type, amount, desc, tags, piece id)
        self.piece_account, self.next_id = piece_account, 100
        for tid, rows in (splits or {}).items():
            self.splits[tid] = [self.piece(*r) for r in rows]

    def piece(self, code, amt, desc, tags, pid=""):
        if not pid:
            self.next_id += 1
            pid = str(self.next_id)
        self.txns[pid] = txn(pid, account=self.piece_account, canEdit=False)
        return (code, amt, desc, tags, pid)

    def top_of(self, tid):
        for top, rows in self.splits.items():
            if tid == top or tid in {r[4] for r in rows}:
                return top
        return tid

    async def fetch_transaction(self, tid):
        if tid in self.splits or tid not in self.txns:
            raise apix.RefusedError("Buxfer /apix/transaction returned an error (HTTP 200)")
        return dict(self.txns[tid])  # a copy, so a later change does not alter what was read before

    async def fetch_items(self, path, params=None):
        return TAGS if path == "tags" else [{"id": 11, "name": "Sample Account"}, {"id": 12, "name": "Other Account"}]

    async def get_form(self, path, params=None):
        if path == "/transaction/edit":
            tid = str(params["id"])
            t = self.txns[tid]
            return "tok", "/w/transaction/add", {
                "parentTid": self.edit_tid or tid, "url": t.get("url", ""), "transType": "3", "description": t["description"], "amount": "10",
                "accountId": "11", "fromAccountId": "11", "toAccountId": "", "tagNames": ",".join(t["tagNames"]),
                "date": "19 Dec", "memo": t["memo"], "status": "0", "periodUnit": "month"}
        if path == "/transaction/split":
            tid = self.top_of(str(params["tid"]))
            t = self.txns.get(tid, {})
            return "tok", "/w/transaction/split", split_form(tid, self.splits.get(tid, ()), amount=str(t.get("totalAmount", 10)))
        if path == "/split/remove":
            return "tok", "/w/split/remove", {"tid": str(params["tid"])}
        raise AssertionError(path)

    async def post_for_form(self, path, token, data):
        assert path == "/w/transaction/bulk/action" and data["actionName"] == "edit" and data["target"]
        if "," not in data["bulkSelectedTids"]:  # Buxfer answers one id with another form
            return "tok2", "/w/transaction/add", {"parentTid": data["bulkSelectedTids"], "description": "", "tagNames": ""}
        return "tok2", "/w/transaction/bulk/action", {
            "": "", "description": "", "amount": "", "date": "", "memo": "", "url": "", "status": "",
            "tagsToAdd": "", "tagsToRemove": "", "hasProvidedEditInputs": "true", "actionName": "edit",
            "bulkSelectedTids": self.bulk_tids or data["bulkSelectedTids"], "filterParams": data["filterParams"]}

    async def post_form(self, action, token, fields):
        self.posts.append((action, dict(fields)))
        if not self.apply:
            return ""
        if action == "/w/transaction/bulk/action":
            for tid in fields["bulkSelectedTids"].split(","):
                t = self.txns[tid]
                if fields["memo"]:
                    t["memo"] = fields["memo"]
                if fields["description"]:
                    t["description"] = fields["description"]
                tags = [x for x in t["tagNames"] if x.lower() not in fields["tagsToRemove"].lower().split(",")]
                t["tagNames"] = tags + [x for x in fields["tagsToAdd"].split(",") if x]
        elif action == "/w/transaction/add":
            self.txns[fields["parentTid"]].update(memo=fields["memo"], description=fields["description"], url=fields["url"],
                                                  status={"0": "cleared", "1": "pending", "2": "reconciled"}[fields["status"]],
                                                  tagNames=[x for x in fields["tagNames"].split(",") if x])
        elif action == "/w/transaction/split":
            tid = fields["tid"]
            self.splits[tid] = [self.piece(fields[f"transaction-{i}-type"], fields[f"transaction-{i}-amount"],
                                           fields[f"desc-{i}"], fields[f"tags-{i}"], fields.get(f"parentTid-{i}", ""))
                                for i in range(tools.splits.SPLIT_ROWS) if fields[f"transaction-{i}-amount"]]
        elif action == "/w/split/remove":
            self.splits.pop(fields["tid"], None)
        return ""

    def patches(self):
        return [signed_in(),
                patch.object(apix, "fetch_transaction", self.fetch_transaction),
                patch.object(apix, "fetch_items", self.fetch_items),
                patch.object(apix, "get_form", self.get_form),
                patch.object(apix, "post_for_form", self.post_for_form),
                patch.object(apix, "post_form", self.post_form)]

    def call(self, fn, *args, **kwargs):
        with patched(*self.patches()):
            return run(fn(*args, **kwargs))


# === edit_transactions ===

def test_bulk_edit_changes_only_given_fields_and_reads_back():
    site = Site([txn(7), txn(8)])
    ctx, asked = fake_ctx()
    out = site.call(tools.bulk.edit_transactions, "7,8", memo="note", tags_to_add="sample / child",
                    tags_to_remove="other", ctx=ctx)
    [(action, fields)] = site.posts
    assert action == "/w/transaction/bulk/action" and fields["bulkSelectedTids"] == "7,8"
    assert fields["memo"] == "note" and fields["tagsToAdd"] == "Sample / Child" and fields["tagsToRemove"] == "Other"
    assert fields["description"] == "" and fields["amount"] == "" and "" not in fields
    assert len(asked) == 1 and asked[0].startswith("Change these 2 Buxfer transactions?")
    assert out.startswith("✅ Changed 2 transactions (website)") and "⚠️" not in out


def test_one_transaction_uses_its_own_edit_form():
    site = Site([txn(7, tagNames=["Other", "Sample"], memo="old")])
    ctx, asked = fake_ctx()
    out = site.call(tools.bulk.edit_transactions, "7", url="https://example.com", tags_to_add="sample,sample / child",
                    tags_to_remove="other", ctx=ctx)
    [(action, fields)] = site.posts
    assert action == "/w/transaction/add" and fields["parentTid"] == "7" and fields["periodUnit"] == "never"
    assert fields["tagNames"] == "Sample,Sample / Child" and fields["url"] == "https://example.com"
    assert fields["memo"] == "old" and fields["description"] == "Txn 7" and fields["date"] == "19 Dec 2026"
    assert asked == [] and out.startswith("✅ Changed 1 transaction (website)") and "⚠️" not in out


def test_one_transaction_can_lose_its_last_tag():
    site = Site([txn(7)])
    out = site.call(tools.bulk.edit_transactions, "7", tags_to_remove="Other")
    assert site.posts[0][1]["tagNames"] == "" and "⚠️" not in out


def lines(out):
    """{id: line} of an edit's answer."""
    return {x[2:].split(":")[0]: x for x in out.splitlines() if x.startswith("• ")}


def test_bulk_edit_shows_all_the_tags_each_has_afterwards():
    site = Site([txn(7, tagNames=[]), txn(8, tagNames=["Other"])])
    out = site.call(tools.bulk.edit_transactions, "7,8", tags_to_add="sample / child", ctx=fake_ctx()[0])
    assert out.startswith("✅ Changed 2")
    assert lines(out)["7"].endswith('| tags: "Sample / Child"')
    assert lines(out)["8"].endswith('| tags: "Other", "Sample / Child"')


@pytest.mark.parametrize("ids", ["7", "7,8"])
def test_bulk_edit_says_when_no_tags_are_left(ids):
    site = Site([txn(7), txn(8)])
    out = site.call(tools.bulk.edit_transactions, ids, tags_to_remove="Other", ctx=fake_ctx()[0])
    assert out.startswith("✅") and all(x.endswith("| no tags") for x in lines(out).values())


def test_bulk_edit_shows_the_tags_buxfer_has_not_the_ones_asked_for():
    site = Site([txn(7), txn(8)], apply=False)
    out = site.call(tools.bulk.edit_transactions, "7,8", tags_to_add="Sample", ctx=fake_ctx()[0])
    assert out.startswith("⚠️") and lines(out)["7"].endswith('| tags: "Other"')


def test_no_tags_is_not_said_when_buxfer_leaves_the_tags_out():
    assert tools.bulk.tags_line({}) == "tags: not given by Buxfer"


def test_bulk_edit_shows_a_new_memo_and_url_once():
    out = Site([txn(7)]).call(tools.bulk.edit_transactions, "7", memo="note", url="https://example.com")
    assert 'New memo, where it saved: "note"' in out
    assert 'New URL, where it saved: "https://example.com"' in out
    out = Site([txn(7), txn(8)]).call(tools.bulk.edit_transactions, "7,8", memo="note", ctx=fake_ctx()[0])
    assert out.count('"note"') == 1 and "URL" not in out
    out = Site([txn(7)]).call(tools.bulk.edit_transactions, "7", tags_to_add="Sample")
    assert "New memo" not in out and "URL" not in out


def test_bulk_edit_does_not_show_a_memo_that_did_not_save():
    out = Site([txn(7)], apply=False).call(tools.bulk.edit_transactions, "7", memo="note")
    assert "New memo" not in out and 'memo: asked for "note"' in out


def reading_back(site, tid, reply):
    """The site, where reading transaction tid gives reply(its record) once the edit is sent."""
    real = site.fetch_transaction

    async def fetch_transaction(i):
        t = await real(i)
        return reply(t) if site.posts and str(i) == tid else t
    site.fetch_transaction = fetch_transaction
    return site


def test_removing_a_tag_is_not_confirmed_when_buxfer_leaves_the_tags_out():
    site = reading_back(Site([txn(7)]), "7", lambda t: {k: v for k, v in t.items() if k != "tagNames"})
    out = site.call(tools.bulk.edit_transactions, "7", tags_to_remove="Other")
    assert out.startswith("⚠️") and "removing them couldn't be checked" in out and "tags: not given by Buxfer" in out


def test_bulk_edit_shows_which_transaction_kept_its_old_memo():
    site = reading_back(Site([txn(7), txn(8)]), "8", lambda t: {**t, "memo": "old"})
    out = site.call(tools.bulk.edit_transactions, "7,8", memo="note", ctx=fake_ctx()[0])
    assert out.startswith("⚠️") and 'memo: asked for "note", Buxfer has "old"' in out
    assert 'New memo, where it saved: "note"' in out


def test_bulk_edit_shows_what_was_checked_before_a_read_back_failed():
    def fail(t):
        raise apix.BuxferError("Timed out")
    site = reading_back(Site([txn(7), txn(8)]), "8", fail)
    out = site.call(tools.bulk.edit_transactions, "7,8", memo="note", ctx=fake_ctx()[0])
    assert out.startswith("⚠️ Buxfer accepted this") and lines(out)["7"].endswith('| tags: "Other"')
    assert 'New memo, where it saved: "note"' in out


def test_one_transaction_stops_if_the_form_is_for_another():
    site = Site([txn(7)], edit_tid="8")
    out = site.call(tools.bulk.edit_transactions, "7", memo="x")
    assert "different transaction" in out and site.posts == []


def test_bulk_edit_reports_what_did_not_read_back():
    site = Site([txn(7), txn(8)], apply=False)
    out = site.call(tools.bulk.edit_transactions, "7,8", memo="note", tags_to_add="Sample", ctx=fake_ctx()[0])
    assert out.startswith("⚠️ Changed 2 transactions, but 2 didn't read back as asked")
    assert 'memo: asked for "note", Buxfer has ""' in out and 'tag "Sample" wasn\'t added' in out


@pytest.mark.parametrize("fields, line", [({"memo": "note"}, ""), ({"status": "pending"}, "Status: cleared → pending")])
def test_bulk_edit_shows_a_status_change_only_when_there_is_one(fields, line):
    out = Site([txn(7)]).call(tools.bulk.edit_transactions, "7", **fields)
    assert out.startswith("✅ Changed 1")
    assert ("→" in out) == bool(line) and line in out


def test_bulk_edit_changes_nothing_if_any_id_is_missing_or_split():
    site = Site([txn(7), txn(8, isSplit=True)])
    out = site.call(tools.bulk.edit_transactions, "7,8,9", memo="x")
    assert site.posts == [] and out.startswith("❌ Nothing was changed")
    assert "8: part of a split" in out and "9: not found" in out


def test_bulk_edit_checks_the_policy(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = Site([txn(7), txn(8, account=12)])
    out = site.call(tools.bulk.edit_transactions, "7,8", memo="x", ctx=fake_ctx()[0])
    assert site.posts == [] and out.startswith("🔒") and "account 12" in out


@pytest.mark.parametrize("kwargs, message", [
    ({}, "at least one field"),
    ({"tags_to_add": "Other", "tags_to_remove": "other"}, "both added and removed"),
    ({"tags_to_add": "Nope"}, 'No tag named "Nope"'),
    ({"status": "done"}, "status must be"),
    ({"amount": "0"}, "more than 0"),
])
def test_bulk_edit_refuses_bad_input(kwargs, message):
    site = Site([txn(7)])
    out = site.call(tools.bulk.edit_transactions, "7", **kwargs)
    assert message in out and site.posts == []


def test_bulk_edit_stops_if_the_form_is_for_other_transactions():
    site = Site([txn(7), txn(8)], bulk_tids="7,8,9")
    out = site.call(tools.bulk.edit_transactions, "7,8", memo="x", ctx=fake_ctx()[0])
    assert site.posts == [] and "other transactions" in out


def test_bulk_edit_not_confirmed():
    site = Site([txn(7), txn(8)])
    out = site.call(tools.bulk.edit_transactions, "7,8", memo="x", ctx=fake_ctx(confirm=False)[0])
    assert site.posts == [] and "nothing was changed" in out


# === split_transaction ===

P = tools.splits.SplitPiece


def test_split_fills_the_form_and_reads_back():
    site = Site([txn(7)])
    out = site.call(tools.splits.split_transaction, "7", [P(amount="6", tags="Sample"), P(amount="4.00", description="Part", tags="Other")])
    [(action, f)] = site.posts
    assert action == "/w/transaction/split" and f["tid"] == "7"
    assert (f["transaction-0-amount"], f["desc-0"], f["tags-0"], f["transaction-0-type"]) == ("6.00", "Txn 7", "Sample", "3:-")
    assert (f["transaction-1-amount"], f["desc-1"], f["tags-1"]) == ("4.00", "Part", "Other")
    assert f["transaction-2-amount"] == ""
    assert out.startswith("✅ Transaction split (website)") and "⚠️" not in out and '-6.00 "Txn 7"' in out


def test_split_mixes_types_when_they_add_up():
    site = Site([txn(7)])
    out = site.call(tools.splits.split_transaction, "7", [P(amount="12"), P(amount="2", transaction_type="refund")])
    assert site.posts and site.posts[0][1]["transaction-1-type"] == "9:+" and out.startswith("✅")


@pytest.mark.parametrize("pieces, message", [
    ([P(amount="6"), P(amount="3")], "add up to -9.00, but the transaction is -10.00"),
    ([P(amount="10")], "Give 2 to 50 pieces"),
    ([P(amount="5"), P(amount="5", tags="Nope")], 'No tag named "Nope"'),
    ([P(amount="5"), P(amount="-5")], "more than 0"),
])
def test_split_refuses_bad_pieces(pieces, message):
    site = Site([txn(7)])
    out = site.call(tools.splits.split_transaction, "7", pieces)
    assert message in out and site.posts == []


def test_changing_a_split_shows_what_it_was():
    site = Site([txn(7)], splits={"7": [("3:-", "5", "A", ""), ("3:-", "5", "B", "")]})
    out = site.call(tools.splits.split_transaction, "7", [P(amount="7"), P(amount="3")])
    assert out.startswith("✅ Split changed") and 'Was:\n• 101: -5.00 "A"' in out and '• 101: -7.00 "Txn 7"' in out
    posted = site.posts[0][1]
    assert posted["transaction-1-amount"] == "3.00" and posted["desc-1"] == "Txn 7" and posted["parentTid-1"] == "102"


def test_fewer_pieces_remakes_the_split():
    site = Site([txn(7)], splits={"7": [("3:-", "4", "A", ""), ("3:-", "3", "B", ""), ("3:-", "3", "C", "")]})
    out = site.call(tools.splits.split_transaction, "7", [P(amount="7"), P(amount="3")])
    assert [a for a, _ in site.posts] == ["/w/split/remove", "/w/transaction/split"]
    posted = site.posts[1][1]
    assert "parentTid-0" not in posted and posted["transaction-1-amount"] == "3.00"
    assert "removed and made again: the pieces have new ids." in out and "⚠️" not in out and "• 104: -7.00" in out


def test_split_accepts_a_piece_id():
    site = Site([txn(7)], splits={"7": [("3:-", "5", "A", ""), ("3:-", "5", "B", "")]})
    out = site.call(tools.splits.split_transaction, "102", [P(amount="7"), P(amount="3")])
    assert out.startswith("✅ Split changed (website)") and 'Transaction 7: "Txn 7"' in out and site.posts[0][1]["tid"] == "7"


def test_split_policy_uses_the_pieces_account(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = Site([txn(7)], splits={"7": [("3:-", "5", "A", ""), ("3:-", "5", "B", "")]}, piece_account=12)
    out = site.call(tools.splits.split_transaction, "7", [P(amount="7"), P(amount="3")])
    assert out.startswith("🔒") and site.posts == []


def test_split_refuses_transfers():
    site = Site([txn(7, transactionType="transfer")])
    site.get_form_orig = site.get_form

    async def get_form(path, params=None):
        token, action, f = await site.get_form_orig(path, params)
        if path == "/transaction/split":
            f["transaction-type"] = "6:-"
        return token, action, f
    site.get_form = get_form
    out = site.call(tools.splits.split_transaction, "7", [P(amount="5"), P(amount="5")])
    assert "can only split expenses, income and refunds" in out and site.posts == []


def test_split_warns_when_it_does_not_read_back():
    site = Site([txn(7)], apply=False)
    out = site.call(tools.splits.split_transaction, "7", [P(amount="6"), P(amount="4")])
    assert "doesn't read back as asked" in out


# === unsplit_transaction ===

def test_delete_splits_removes_and_reads_back():
    site = Site([txn(7)], splits={"7": [("3:-", "6", "A", "Sample"), ("3:-", "4", "B", "")]})
    out = site.call(tools.splits.unsplit_transaction, "7")
    assert site.posts == [("/w/split/remove", {"tid": "7"})]
    assert out.startswith("✅ Splits removed") and 'Removed pieces:\n• 101: -6.00 "A" | expense | "Sample"' in out


def test_delete_splits_accepts_a_piece_id():
    site = Site([txn(7)], splits={"7": [("3:-", "6", "A", ""), ("3:-", "4", "B", "")]})
    out = site.call(tools.splits.unsplit_transaction, "101")
    assert site.posts == [("/w/split/remove", {"tid": "7"})] and out.startswith("✅ Splits removed")


def test_delete_splits_on_a_whole_transaction_does_nothing():
    site = Site([txn(7)])
    out = site.call(tools.splits.unsplit_transaction, "7")
    assert site.posts == [] and out.startswith("ℹ️ This transaction isn't split")


def test_delete_splits_checks_the_policy(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "12")
    site = Site([txn(7)], splits={"7": [("3:-", "5", "A", ""), ("3:-", "5", "B", "")]}, piece_account=11)
    out = site.call(tools.splits.unsplit_transaction, "7")
    assert out.startswith("🔒") and site.posts == []


def test_split_with_unreadable_pieces_is_refused():
    site = Site([txn(7)], splits={"7": [("3:-", "5", "A", ""), ("3:-", "5", "B", "")]})
    for pid in ("101", "102"):
        del site.txns[pid]
    out = site.call(tools.splits.unsplit_transaction, "7")
    assert out.startswith("❌") and site.posts == []


# === list_transactions: one account per list ===

def test_list_refuses_several_accounts():
    with signed_in():
        out = run(tools.transactions.list_transactions(account_id="1,2"))
    assert "one account when listing" in out
