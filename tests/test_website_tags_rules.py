"""save_tag, delete_tags, save_rule, delete_rules: checks, write policy and read-back."""
import asyncio
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BUXFER_TOKEN", "test-token")

from buxfer_mcp import apix, credentials, write_policy, writes, tools

pytestmark = pytest.mark.usefixtures("allow_writes")
RF, RA = tools.rules.RuleFilter, tools.rules.RuleAction


def run(coro):
    return asyncio.run(coro)


class Site:
    """Fake website: tags, rules and accounts; applies posted tag and rule forms."""

    def __init__(self):
        self.tags = [{"id": 1, "name": "Sample", "parentId": -1}, {"id": 2, "name": "Sample / Sub", "parentId": 1},
                     {"id": 3, "name": "Other", "parentId": -1}]
        self.accounts = [{"id": 11, "name": "Sample Account"}, {"id": 12, "name": "Live Account"}]
        self.rules = [{"id": 500, "data": {"filters": [{"filter": "account", "matchType": "equal", "value": "11"}],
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
            t["name"] = f"{fields['parentTagName']} / {fields['newName']}" if fields["parentTagName"] else fields["newName"]
        elif action == "/w/tag/delete":
            self.tags = [t for t in self.tags if str(t["id"]) != fields["id"]]
        elif action == "/w/rule/add":
            n = sum(1 for k in fields if k.startswith("filter-"))
            m = sum(1 for k in fields if k.startswith("action-"))
            data = {"filters": [{"filter": fields[f"filter-{i}"], "matchType": "x", "value": "v"} for i in range(n)],
                    "actions": [{"action": fields[f"action-{i}"], "value": "v"} for i in range(m)]}
            if fields.get("id"):
                next(r for r in self.rules if str(r["id"]) == fields["id"])["data"] = data
            else:
                self.next_id += 1
                self.rules.append({"id": self.next_id, "data": data})
        elif action == "/w/rule/delete":
            self.rules = [r for r in self.rules if str(r["id"]) != fields["id"]]
        return ""

    def call(self, coro_fn, *args, **kwargs):
        ps = [patch.object(credentials, "get_session", return_value="s=1"),
              patch.object(apix, "fetch_items", self.fetch_items),
              patch.object(apix, "fetch_rules", self.fetch_rules),
              patch.object(apix, "get_form", self.get_form),
              patch.object(apix, "get_form_page", self.get_form_page),
              patch.object(apix, "post_form", self.post_form),
              patch.object(writes, "WRITE_DELAY", 0)]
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
    assert out.startswith("✅ Created tag 'Sample / New' (ID 901)")


def test_create_tag_checks_names_and_parents():
    site = Site()
    assert "comma" in site.call(tools.tags.save_tag, name="A, B")
    assert "No parent tag named 'Nope'" in site.call(tools.tags.save_tag, name="Nope / New")
    assert "already exists" in site.call(tools.tags.save_tag, name="sample / sub")
    assert site.posts == []


def test_rename_and_move_tag():
    site = Site()
    out = site.call(tools.tags.save_tag, name="Sample / Sub", new_name="Other / Moved")
    assert site.posts[0][1] == {"id": "2", "newName": "Moved", "parentTagName": "Other"}
    assert "Renamed tag 'Sample / Sub' to 'Other / Moved' (ID 2)" in out


def test_tag_policy_blocks_live_tags(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_TAGS", "Sample")
    site = Site()
    assert site.call(tools.tags.save_tag, name="Other / New").startswith("🔒")
    assert site.call(tools.tags.save_tag, tag_id="2", new_name="Other / Sub").startswith("🔒")
    assert site.call(tools.tags.delete_tags, "Other").startswith("🔒")
    assert site.posts == []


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


def test_delete_tags_not_confirmed():
    site = Site()
    ctx, _ = fake_ctx(confirm=False)
    out = site.call(tools.tags.delete_tags, "Sample / Sub, Other", ctx)
    assert out.startswith("🛑") and site.posts == []


# --- rules ---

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
    assert "applyRule" not in f and out.startswith("✅ Created rule 901")


def test_rule_menus_keep_to_their_own_choices():
    _, _, _, html = run(Site().get_form_page("/rule/add"))
    assert apix.parse_form_options(html) == {"value-status_edit-action-0": [("1", "Pending")], "action-1": [("tag_add", "Add tags")],
                                             "value-transaction_type-filter-0": [("3", "Expense")]}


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
    out = site.call(tools.rules.save_rule, [RF(field="account", value="Live Account")], [RA(action="tag_add", value="Sample")])
    assert out.startswith("🔒") and site.posts == []
    out = site.call(tools.rules.save_rule, [RF(field="account", value="Sample Account")], [RA(action="tag_add", value="Sample")])
    assert out.startswith("✅")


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
    out = site.call(tools.rules.save_rule, [RF(field="account", value="11")], [RA(action="tag_add", value="Sample")],
                    rule_id="500", apply_to_past=True)
    assert site.posts[0][1]["id"] == "500" and site.posts[0][1]["applyRule"] == "on"
    assert out.startswith("✅ Replaced rule 500. It was also applied")


def test_rule_input_errors():
    site = Site()
    assert "at least one filter" in site.call(tools.rules.save_rule, [], [RA(action="tag_add", value="Sample")])
    assert "No tag named" in site.call(tools.rules.save_rule, [RF(field="account", value="11")], [RA(action="tag_add", value="Nope")])
    assert "isn't one of Buxfer's choices" in site.call(tools.rules.save_rule, [RF(field="account", value="11")],
                                                        [RA(action="status_edit", value="Maybe")])
    assert "No rule with id 9" in site.call(tools.rules.save_rule, [RF(field="account", value="11")],
                                            [RA(action="tag_add", value="Sample")], rule_id="9")
    assert site.posts == []


def test_delete_rules(monkeypatch):
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "11")
    site = Site()
    assert site.call(tools.rules.delete_rules, "501").startswith("🔒")
    assert "No rule with id 9" in site.call(tools.rules.delete_rules, "500, 9")
    assert site.posts == []
    out = site.call(tools.rules.delete_rules, "500")
    assert site.posts == [("/w/rule/delete", {"id": "500"})] and out.startswith("🗑️ Deleted 1 rule")
