"""save_tag, delete_tags, save_rule, delete_rules: checks, write policy and read-back."""
import asyncio
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BUXFER_TOKEN", "test-token")

from buxfer_mcp import apix, credentials, write_policy, tools, forms

pytestmark = pytest.mark.usefixtures("allow_writes")
RF, RA = tools.rules.RuleFilter, tools.rules.RuleAction


def run(coro):
    return asyncio.run(coro)


EXPENSE = {"filter": "transaction_type", "matchType": "equal", "value": 3}  # a filter, as Buxfer keeps it


class Site:
    """Fake website: tags, rules and accounts; applies posted tag and rule forms."""

    def __init__(self):
        self.tags = [{"id": 1, "name": "Sample", "parentId": -1}, {"id": 2, "name": "Sample / Sub", "parentId": 1},
                     {"id": 3, "name": "Other", "parentId": -1}]
        self.accounts = [{"id": 11, "name": "Sample Account"}, {"id": 12, "name": "Live Account"}]
        self.rules = [{"id": 500, "data": {"filters": [{"filter": "account", "matchType": "equal", "value": "11"}, dict(EXPENSE)],
                                           "actions": [{"action": "tag_add", "value": [{"name": "Sample"}]}]}},
                      {"id": 501, "data": {"filters": [{"filter": "description", "matchType": "contains_text", "value": "x"}],
                                           "actions": [{"action": "tag_add", "value": [{"name": "Other"}]}]}}]
        self.posts, self.next_id = [], 900

    async def fetch_items(self, path, params=None):
        return {"tags": self.tags, "accounts": self.accounts}[path]

    async def fetch_rules(self):
        return [dict(r) for r in self.rules]

    async def get_form(self, path, params=None):
        t, a, f, _ = await self.get_form_page(path, params)
        return t, a, f

    async def get_form_page(self, path, params=None):
        pid = str((params or {}).get("id", ""))
        forms = {"/tag/add": ("/w/tag/add", {"name": "", "parentTagName": ""}),
                 "/tag/edit": ("/w/tag/edit", {"id": pid, "newName": "", "parentTagName": ""}),
                 "/tag/delete": ("/w/tag/delete", {"id": pid}),
                 "/rule/add": ("/w/rule/add", {"filter-0": "description", "matchType-description-filter-0": "contains_text"}),
                 "/rule/edit": ("/w/rule/add", {"id": pid, "filter-0": "account"}),
                 "/rule/delete": ("/w/rule/delete", {"id": pid})}
        action, fields = forms[path]
        html = ('<div name="value-status_edit-action-0" class="UIDropdown">'
                '<div class="dropdownOption realOption" value="1"><div class="optionValue">'
                '<div class="uppercase">Pending</div></div></div></div>'
                '<div name="value-type_edit-action-0" class="UIDropdown">'
                '<div class="dropdownOption realOption" value="3"><div class="optionValue">Expense</div></div>'
                '<div class="dropdownOption realOption" value="6"><div class="optionValue">Transfer</div></div></div>'
                '<div class="UIPopup UIDropdown"><div><input name="action-1" type="hidden"/></div>'
                '<div class="dropdownOption realOption" value="tag_add"><div class="optionValue">Add tags</div></div></div>'
                '<div class="UIPopup UIDropdown"><div><input name="value-transaction_type-filter-0" type="hidden"/></div>'
                '<div class="dropdownOption selected realOption" value="3"><div class="optionValue">'
                '<div class="uppercase">Expense</div></div></div></div>')
        return "tok", action, dict(fields), html

    async def post_form(self, action, token, fields):
        self.posts.append((action, dict(fields)))
        if action == "/w/tag/add":
            self.next_id += 1
            parent = next((t for t in self.tags if t["name"] == fields["parentTagName"]), None)
            name = f"{parent['name']} / {fields['name']}" if parent else fields["name"]
            self.tags.append({"id": self.next_id, "name": name, "parentId": parent["id"] if parent else -1})
        elif action == "/w/tag/edit":
            t = next(t for t in self.tags if str(t["id"]) == fields["id"])
            old = t["name"]
            new = f"{fields['parentTagName']} / {fields['newName']}" if fields["parentTagName"] else fields["newName"]
            for t in self.tags:  # the tags under it get a new full name too
                if f"{t['name']} / ".startswith(f"{old} / "):
                    t["name"] = new + t["name"][len(old):]
        elif action == "/w/tag/delete":
            self.tags = [t for t in self.tags if str(t["id"]) != fields["id"]]
        elif action == "/w/rule/add":
            n = sum(1 for k in fields if k.startswith("filter-"))
            m = sum(1 for k in fields if k.startswith("action-"))
            sets = [(fields[f"action-{i}"], fields[f"value-{fields[f'action-{i}']}-action-{i}"]) for i in range(m)]
            data = {"filters": [{"filter": k, "matchType": fields[f"matchType-{k}-filter-{i}"], "value": fields[f"value-{k}-filter-{i}"]}
                                for i in range(n) for k in [fields[f"filter-{i}"]]],
                    "actions": [{"action": a, "value": self.transfer_account(v, sets) if a.startswith("transfer_set") else "v"}
                                for a, v in sets]}
            if fields.get("id"):
                next(r for r in self.rules if str(r["id"]) == fields["id"])["data"] = data
            else:
                self.next_id += 1
                self.rules.append({"id": self.next_id, "data": data})
        elif action == "/w/rule/delete":
            self.rules = [r for r in self.rules if str(r["id"]) != fields["id"]]
        return ""

    def transfer_account(self, name, sets):
        """What Buxfer keeps for a transfer's account: it takes the name, never the id, and only next to a type of transfer."""
        found = [a for a in self.accounts if a["name"] == name]
        if not found:
            raise apix.BuxferError("Buxfer refused the change", says="The account name isn't valid")
        if ("type_edit", "6") not in sets:
            raise apix.BuxferError("Buxfer refused the change", says="The type must be transfer")
        return dict(found[-1])

    def call(self, coro_fn, *args, **kwargs):
        ps = [patch.object(credentials, "get_session", return_value="s=1"),
              patch.object(apix, "fetch_items", self.fetch_items),
              patch.object(apix, "fetch_rules", self.fetch_rules),
              patch.object(apix, "get_form", self.get_form),
              patch.object(apix, "get_form_page", self.get_form_page),
              patch.object(apix, "post_form", self.post_form)]
        for p in ps:
            p.start()
        try:
            return run(coro_fn(*args, **kwargs))
        finally:
            for p in reversed(ps):
                p.stop()


def fake_ctx(confirm=True):
    asked = []

    async def elicit(message, schema):
        asked.append(message)
        return SimpleNamespace(action="accept", data=schema(confirm=confirm))

    session = SimpleNamespace(check_client_capability=lambda caps: True)
    return SimpleNamespace(request_context=SimpleNamespace(session=session), elicit=elicit), asked


# --- policy ---

def test_tag_policy_patterns(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample")
    assert write_policy.tag_allowed("sample") and not write_policy.tag_allowed("Sample / Sub")
    assert not write_policy.tag_allowed("Samples") and not write_policy.tag_allowed("A Sample")
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample, Sample / *")
    assert write_policy.tag_allowed("Sample") and write_policy.tag_allowed("sample/sub")
    assert not write_policy.tag_allowed("Samples")
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "S*")
    assert write_policy.tag_allowed("Sample / Sub") and not write_policy.tag_allowed("A Sample")


# --- tags ---

def test_create_tag_under_a_parent():
    site = Site()
    out = site.call(tools.tags.save_tag, name="Sample/ New")
    assert site.posts == [("/w/tag/add", {"name": "New", "parentTagName": "Sample"})]
    assert out.startswith("✅ Created the tag") and '"Sample / New" (ID 901)' in out


def test_create_tag_checks_names_and_parents():
    site = Site()
    assert "comma" in site.call(tools.tags.save_tag, name="A, B")
    assert 'No parent tag named "Nope"' in site.call(tools.tags.save_tag, name="Nope / New")
    assert "already exists" in site.call(tools.tags.save_tag, name="sample / sub")
    assert site.posts == []


def test_rename_and_move_tag():
    site = Site()
    out = site.call(tools.tags.save_tag, name="Sample / Sub", new_name="Other / Moved")
    assert site.posts[0][1] == {"id": "2", "newName": "Moved", "parentTagName": "Other"}
    assert 'Was: "Sample / Sub"\nNow: "Other / Moved" (ID 2)' in out


def test_tag_policy_blocks_live_tags(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample")
    site = Site()
    assert site.call(tools.tags.save_tag, name="Other / New").startswith("🔒")
    assert site.call(tools.tags.save_tag, tag_id="2", new_name="Other / Sub").startswith("🔒")
    assert site.call(tools.tags.delete_tags, "Other").startswith("🔒")
    assert site.posts == []


def test_a_rename_checks_the_tags_under_it(monkeypatch):
    """Each must be allowed as it is and as it would be."""
    def rename(limit, new="Fresh", **changes):
        monkeypatch.setenv("BUXFER_WRITE_TAGS", limit)
        site = Site()
        site.tags.append({"id": 4, "name": "Sample / Sub / Deep", "parentId": 2})
        site.tags[1].update(changes)
        return site, site.call(tools.tags.save_tag, name="Sample", new_name=new)
    for limit, row in (("Sample, Fresh, Fresh / *", "Sample / Sub"), ("Sample, Sample / *, Fresh", "Fresh / Sub"),
                       ("Sample, Sample / Sub, Fresh, Fresh / *", "Sample / Sub / Deep")):
        site, out = rename(limit)
        assert out.startswith("🔒") and "the tags under it too" in out and f'Tag: "{row}"' in out and site.posts == [], out
    site, out = rename("sample, sample / *, Fresh, Fresh / *")
    assert out.startswith("✅") and [t["name"] for t in site.tags] == ["Fresh", "Fresh / Sub", "Other", "Fresh / Sub / Deep"]
    site, out = rename("Sample, Sample / *, Fresh, Fresh / *", name="Elsewhere")  # under it by id, not by name
    assert "doesn't agree on which are under this one" in out and site.posts == []
    site, out = rename("Sample, Fresh, Fresh / *", parentId=-1)  # and by name, not by id
    assert out.startswith("🔒") and site.posts == []
    assert rename("all")[1].startswith("✅")


def test_writes_off_blocks_tags(monkeypatch):
    monkeypatch.delenv("BUXFER_WRITES")
    site = Site()
    assert "BUXFER_WRITES" in site.call(tools.tags.save_tag, name="Sample / New") and site.posts == []


def test_delete_tag_with_children_is_refused_unless_both_go():
    site = Site()
    assert "has tags under it" in site.call(tools.tags.delete_tags, "Sample")
    ctx, asked = fake_ctx()
    out = site.call(tools.tags.delete_tags, "Sample, Sample / Sub", ctx)
    assert [p[1]["id"] for p in site.posts] == ["2", "1"]  # children first
    assert out.startswith("🗑️ Deleted 2 tags") and "budgets are deleted" in asked[0]


def test_deleting_a_tag_needs_the_one_above_it_allowed(monkeypatch):
    """Buxfer gives its transactions that tag."""
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample / *, Other")
    site = Site()
    out = site.call(tools.tags.delete_tags, "Sample / Sub")
    assert out.startswith("🔒") and "It is under: " in out and site.posts == []
    assert "transactions lose them:" in site.call(tools.tags.delete_tags, "Other")
    site.tags = [t for t in site.tags if t["id"] != 1]  # the one above isn't listed
    assert site.call(tools.tags.delete_tags, "2").startswith("🔒") and len(site.posts) == 1
    site = Site()
    for tag in site.tags:
        del tag["parentId"]
    assert "Nothing was deleted" in site.call(tools.tags.delete_tags, "Sample / Sub") and site.posts == []
    assert site.call(tools.tags.delete_tags, "Other").startswith("🗑️")
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample, Sample / *")
    out = Site().call(tools.tags.delete_tags, "Sample / Sub")
    assert out.startswith("🗑️") and "get the tag above instead" in out


def test_delete_tags_not_confirmed():
    site = Site()
    ctx, _ = fake_ctx(confirm=False)
    out = site.call(tools.tags.delete_tags, "Sample / Sub, Other", ctx)
    assert out.startswith("🛑") and site.posts == []


# --- rules ---

IS_EXPENSE = RF(field="transaction_type", value="expense")


def test_create_rule_maps_names_and_reads_back():
    site = Site()
    out = site.call(tools.rules.save_rule,
                    [RF(field="description", match="phrase", value="SHOP"), RF(field="account", value="Sample Account")],
                    [RA(action="tag_add", value="sample / sub"), RA(action="status_edit", value="Pending")])
    action, f = site.posts[0]
    assert action == "/w/rule/add" and "id" not in f
    assert (f["filter-0"], f["matchType-description-filter-0"], f["value-description-filter-0"]) == ("description", "phrase", "SHOP")
    assert (f["filter-1"], f["matchType-account-filter-1"], f["value-account-filter-1"]) == ("account", "equal", "11")
    assert f["value-tag_add-action-0"] == "Sample / Sub" and f["value-status_edit-action-1"] == "1"
    assert "applyRule" not in f and out.startswith("✅ Created the rule") and "Rule 901" in out


def test_rule_menus_keep_to_their_own_choices():
    _, _, _, html = run(Site().get_form_page("/rule/add"))
    assert forms.parse_form_options(html) == {"value-status_edit-action-0": [("1", "Pending")],
                                             "value-type_edit-action-0": [("3", "Expense"), ("6", "Transfer")], "action-1": [("tag_add", "Add tags")],
                                             "value-transaction_type-filter-0": [("3", "Expense")]}


def test_a_dropdowns_choices_are_read_whatever_is_between_their_tags():
    html = """<div class="UIDropdown"> <input type="hidden" name="a" value="2"> <div class="x"> <!-- never closed -->
        <div value="1" class="realOption">
          <div class="optionValue"> <div>One &amp; only</div> <span>more</span></div>
        </div>
        <div class="selected realOption" value="2"><img src="x"/>Two<b>B</b></div>
        <div name="b" class="UIDropdown"><div class="realOption" value="3"><i></i>Three</div></div>
        <div name="c" class="UIDropdown"></div>"""
    assert forms.parse_choices(html) == {"a": [("1", "One & only more", False), ("2", "TwoB", True)], "b": [("3", "Three", False)]}
    assert forms.parse_form_options(html) == {"a": [("1", "One & only"), ("2", "Two")], "b": [("3", "")]}


def test_rule_filters_on_a_type_by_name():
    site = Site()
    site.call(tools.rules.save_rule, [RF(field="account", value="11"), RF(field="transaction_type", value="expense")],
              [RA(action="tag_add", value="Sample")])
    assert site.posts[0][1]["value-transaction_type-filter-1"] == "3"


def test_rule_sends_the_words_to_remove():
    site = Site()
    out = site.call(tools.rules.save_rule, [RF(field="account", value="11")], [RA(action="description_remove", value="POS")])
    assert site.posts[0][1]["value-description_remove-action-0"] == "POS" and out.startswith("✅")
    out = site.call(tools.rules.save_rule, [RF(field="account", value="11")], [RA(action="description_remove")])
    assert "needs a value" in out and len(site.posts) == 1


def test_rule_needs_an_allowed_account_filter_when_accounts_are_limited(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
    site = Site()
    out = site.call(tools.rules.save_rule, [RF(field="description", value="SHOP")], [RA(action="tag_add", value="Sample")])
    assert out.startswith("🔒") and "account = ..." in out
    out = site.call(tools.rules.save_rule, [RF(field="account", value="Live Account"), IS_EXPENSE], [RA(action="tag_add", value="Sample")])
    assert out.startswith("🔒") and site.posts == []
    out = site.call(tools.rules.save_rule, [RF(field="account", value="Sample Account"), IS_EXPENSE], [RA(action="tag_add", value="Sample")])
    assert out.startswith("✅")


@pytest.mark.parametrize("extra", [[], [RF(field="transaction_type", match="!=", value="expense")],
                                   [RF(field="transaction_type", value="6")], [RF(field="description", value="expense")]])
def test_a_rule_needs_a_type_with_one_account_when_accounts_are_limited(monkeypatch, extra):
    site = Site()
    args = [RF(field="account", value="11"), *extra], [RA(action="tag_add", value="Sample")]
    choices = [("3", "Expense"), ("4", "Income"), ("6", "Transfer")]
    monkeypatch.setattr(forms, "parse_form_options", lambda html: {"value-transaction_type-filter-0": choices})
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    out = site.call(tools.rules.save_rule, *args)
    assert out.startswith("🔒") and "transaction_type = ..." in out and site.posts == []
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "all")
    assert site.call(tools.rules.save_rule, *args).startswith("✅")


def test_a_types_label_counts_before_its_number(monkeypatch):
    """If Buxfer renumbered its menu, a known number could stand for a transfer."""
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    monkeypatch.setattr(forms, "parse_form_options", lambda html: {"value-transaction_type-filter-0": [("3", "Transfer")]})
    site = Site()
    out = site.call(tools.rules.save_rule, [RF(field="account", value="11"), RF(field="transaction_type", value="3")],
                    [RA(action="tag_add", value="Sample")])
    assert out.startswith("🔒") and site.posts == []


def test_a_type_that_is_not_from_buxfers_menu_does_not_count(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    monkeypatch.setattr(forms, "parse_form_options", lambda html: {})
    site = Site()
    out = site.call(tools.rules.save_rule, [RF(field="account", value="11"), IS_EXPENSE], [RA(action="tag_add", value="Sample")])
    assert out.startswith("🔒") and site.posts == []


@pytest.mark.parametrize("type_filter, allowed", [
    (EXPENSE, True), ({**EXPENSE, "value": 9, "valueForDisplay": "Refund"}, True), ({**EXPENSE, "value": 10}, False), ({**EXPENSE, "value": "Income"}, True),
    (None, False), ({**EXPENSE, "matchType": "not_equal"}, False), ({**EXPENSE, "value": "6"}, False),
    ({**EXPENSE, "value": ["3", "6"]}, False), ({**EXPENSE, "value": None}, False), ({**EXPENSE, "value": []}, False)])
def test_an_old_rules_type_filter_is_checked(monkeypatch, type_filter, allowed):
    for args in ((tools.rules.delete_rules, "500"),
                 (tools.rules.save_rule, [RF(field="account", value="11"), IS_EXPENSE], [RA(action="tag_add", value="Sample")], "500")):
        for limit in ("11", "all"):
            monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", limit)
            site = Site()
            site.rules[0]["data"]["filters"][1:] = [type_filter] if type_filter else []
            out = site.call(*args)
            assert bool(site.posts) == (allowed or limit == "all")
            assert site.posts or out.startswith("🔒") and "Rule 500, as it is now" in out and "Rules page" in out


@pytest.mark.parametrize("lost", [0, 1])
def test_a_limiting_filter_that_does_not_read_back_is_a_warning(monkeypatch, lost):
    site = Site()
    post = site.post_form

    async def post_form(*args):
        await post(*args)
        site.rules[-1]["data"]["filters"][lost]["value"] = "12"
    site.post_form = post_form
    args = [RF(field="account", value="11"), IS_EXPENSE], [RA(action="tag_add", value="Sample")]
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    out = site.call(tools.rules.save_rule, *args)
    assert out.startswith("⚠️ Saved, but the rule's account and type filters") and "active now" in out and len(site.posts) == 1
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "all")
    assert site.call(tools.rules.save_rule, *args).startswith("✅")


def test_rule_tags_must_be_allowed(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample")
    site = Site()
    out = site.call(tools.rules.save_rule, [RF(field="account", value="11")], [RA(action="tag_add", value="Other")])
    assert out.startswith("🔒") and site.posts == []


def test_replace_rule_checks_the_old_rule_too(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = Site()
    out = site.call(tools.rules.save_rule, [RF(field="account", value="11")], [RA(action="tag_add", value="Sample")], rule_id="501")
    assert out.startswith("🔒") and site.posts == []  # 501 isn't limited to an allowed account
    out = site.call(tools.rules.save_rule, [RF(field="account", value="11"), IS_EXPENSE], [RA(action="tag_add", value="Sample")],
                    rule_id="500", apply_to_past=True)
    assert site.posts[0][1]["id"] == "500" and site.posts[0][1]["applyRule"] == "on"
    assert out.startswith("✅ Replaced the rule. It was also applied") and "Rule 500" in out


def test_rule_input_errors():
    site = Site()
    assert "at least one filter" in site.call(tools.rules.save_rule, [], [RA(action="tag_add", value="Sample")])
    assert "No tag named" in site.call(tools.rules.save_rule, [RF(field="account", value="11")], [RA(action="tag_add", value="Nope")])
    assert "isn't one of Buxfer's choices" in site.call(tools.rules.save_rule, [RF(field="account", value="11")],
                                                        [RA(action="status_edit", value="Maybe")])
    assert "No rule with id 9" in site.call(tools.rules.save_rule, [RF(field="account", value="11")],
                                            [RA(action="tag_add", value="Sample")], rule_id="9")
    assert site.posts == []


TRANSFER = RA(action="type_edit", value="Transfer")
SOURCE, DESTINATION = "transfer_set_source", "transfer_set_destination"
FROM_11 = [RF(field="account", value="11"), IS_EXPENSE]


@pytest.mark.parametrize("rule_id", ["", "500"])
@pytest.mark.parametrize("source, destination", [("11", "12"), ("sample account", "LIVE ACCOUNT")])
def test_rule_sends_a_transfers_accounts_by_name(rule_id, source, destination):
    site = Site()
    out = site.call(tools.rules.save_rule, FROM_11,
                    [RA(action=SOURCE, value=source), TRANSFER, RA(action=DESTINATION, value=destination)], rule_id=rule_id)
    f = site.posts[0][1]
    assert out.startswith("✅")
    assert f["value-account-filter-0"] == "11"  # a filter takes the id
    assert f[f"value-{SOURCE}-action-0"] == "Sample Account" and f[f"value-{DESTINATION}-action-2"] == "Live Account"
    assert f["value-type_edit-action-1"] == "6" and '"Live Account"' in out


def test_a_transfer_rule_can_be_replaced_with_what_list_rules_shows(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "Sample*")
    site = Site()
    actions = [TRANSFER, RA(action=SOURCE, value="11")]
    assert site.call(tools.rules.save_rule, FROM_11, actions).startswith("✅")
    saved = site.rules[-1]["data"]["actions"][1]
    assert saved["value"] == {"id": 11, "name": "Sample Account"}
    assert f'{SOURCE} "Sample Account"' in site.call(tools.rules.list_rules, "sample account")
    out = site.call(tools.rules.save_rule, FROM_11, [TRANSFER, RA(action=SOURCE, value="Sample Account")], rule_id="901")
    assert out.startswith("✅ Replaced") and site.rules[-1]["data"]["actions"][1] == saved


@pytest.mark.parametrize("types", [[], ["Expense"], ["Transfer", "Expense"]])
def test_a_transfer_account_needs_the_type_set_to_transfer(types):
    site = Site()
    out = site.call(tools.rules.save_rule, FROM_11,
                    [RA(action=SOURCE, value="11"), *(RA(action="type_edit", value=t) for t in types)])
    assert out.startswith("❌") and "type_edit with the value transfer" in out and site.posts == []


@pytest.mark.parametrize("name", ["Sample Account", "sample  ACCOUNT ", "Sámple Account", "Ｓample Acc\u200bount"])
@pytest.mark.parametrize("value", ["11", "Sample Account"])
@pytest.mark.parametrize("limit", ["11", "all"])
def test_a_transfer_account_whose_name_is_shared_is_refused(monkeypatch, name, value, limit):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", limit)
    site = Site()
    site.accounts.append({"id": 13, "name": name})
    out = site.call(tools.rules.save_rule, FROM_11, [TRANSFER, RA(action=SOURCE, value=value)])
    assert out.startswith("❌") and "More than one" in out and "Account 13" in out and site.posts == []


def test_a_transfer_account_must_exist_and_have_a_name():
    site = Site()
    site.accounts.append({"id": 13, "name": " "})
    for value, says in (("99", "No account with id 99"), ("13", "has no name"), ("", "needs a value"), ("Nope", "No account named")):
        assert says in site.call(tools.rules.save_rule, FROM_11, [TRANSFER, RA(action=SOURCE, value=value)])
    assert site.posts == []


def test_a_transfer_account_that_reads_back_as_another_is_a_warning():
    site = Site()
    site.transfer_account = lambda name, sets: {"id": 14, "name": name}
    out = site.call(tools.rules.save_rule, FROM_11, [TRANSFER, RA(action=SOURCE, value="11")], apply_to_past=True)
    assert f"asked for: {SOURCE} 11\n" in out and f"saved: {SOURCE} 14\n" in out and "Rules page" in out
    assert out.startswith("⚠️ Saved, but the rule's transfer source") and "applied to past" in out and len(site.posts) == 1


def test_a_swapped_source_and_destination_is_a_warning():
    site = Site()
    swapped = {"Sample Account": {"id": 12, "name": "Live Account"}, "Live Account": {"id": 11, "name": "Sample Account"}}
    site.transfer_account = lambda name, sets: swapped[name]
    out = site.call(tools.rules.save_rule, FROM_11, [TRANSFER, RA(action=SOURCE, value="11"), RA(action=DESTINATION, value="12")])
    assert out.startswith("⚠️ Saved, but the rule's transfer source")
    assert f"asked for: {DESTINATION} 12, {SOURCE} 11\n" in out and f"saved: {DESTINATION} 11, {SOURCE} 12\n" in out


def test_delete_rules(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = Site()
    assert site.call(tools.rules.delete_rules, "501").startswith("🔒")
    assert "No rule with id 9" in site.call(tools.rules.delete_rules, "500, 9")
    assert site.posts == []
    out = site.call(tools.rules.delete_rules, "500")
    assert site.posts == [("/w/rule/delete", {"id": "500"})] and out.startswith("🗑️ Deleted 1 rule")


def test_a_blank_rule_id_makes_no_new_rule():
    site = Site()
    out = site.call(tools.rules.save_rule, [RF(field="description", value="x")], [RA(action="tag_add", value="Other")], rule_id="  ")
    assert out.startswith("❌") and "rule_id is a number" in out and site.posts == []
