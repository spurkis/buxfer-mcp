"""Rules: list_rules, save_rule and delete_rules."""
import json
import re
import unicodedata

from mcp.server.mcpserver import Context
from pydantic import Field

from .. import apix, audit, forms, inputs, listing, write_policy, writes
from ..app import READ_ONLY, WRITE, logger, tool
from ..formatting import Problem, answer, failure, ident, quote, word
from ..inputs import joined
from ..website import AMOUNT_MATCHES, MATCH_TYPES, find_by_name, with_note
from ..writes import DELETE_MAX, STATUS_NAMES, check_amount, check_policy, check_tags, split_refs, web_date

def format_rule(rule):
    """Format one rule from /apix/rules: its filters (all must match) and actions."""
    data = rule.get("data", {}) or {}
    filters = []
    for f in data.get("filters", []) or []:
        value = f.get("valueForDisplay", f.get("value", ""))
        filters.append(f"{word(f.get('filter'))} {word(f.get('matchType'))} {quote(value)}")
    actions = []
    for a in data.get("actions", []) or []:
        value = a.get("valueForDisplay")
        if value is None:
            raw = a.get("value")
            if isinstance(raw, list):
                value = ", ".join(str(v.get("name", v)) if isinstance(v, dict) else str(v) for v in raw)
            elif isinstance(raw, dict):
                value = raw.get("name", raw.get("id", ""))
            else:
                value = raw
        actions.append(f"{word(a.get('action'))} {quote(value)}")
    text = f"• Rule {ident(rule.get('id'))}\n"
    text += f"  If: {' AND '.join(filters) if filters else '(no filters)'}\n"
    text += f"  Then: {'; '.join(actions) if actions else '(no actions)'}"
    return text

def matches(rule, needle):
    """Whether the text (lower case) is in a rule's filters or actions."""
    return needle in json.dumps(rule.get("data", {}), ensure_ascii=False).lower()

@tool(name="list_rules", title="List rules", annotations=READ_ONLY)
async def list_rules(
        search: inputs.about(str, "Text in the filters or actions, such as a supplier or a tag, in any case") = "",
        start: inputs.Start = 1,
) -> str:
    """Get Buxfer's auto-categorisation rules: each rule's filters (description, account, amount, type, date; all must match) and actions (add tags, set description, type or status)."""
    logger.info("Fetching rules")
    if start < 1:
        return listing.BAD_START
    try:
        rules = await apix.fetch_rules()
    except apix.SessionError as e:
        return failure(e, "🔒")
    except Exception as e:
        return failure(e)
    return listing.whole("⚙️ **Buxfer Rules**", "rules", rules, format_rule, matches, search, start)

# === RULES: create, replace, delete (website) ===

RULE_ROWS = 5
RULE_FILTERS = {"description": None, "amount": "amount", "date": "amount", "account": "account", "transaction_type": "account"}
TRANSFER_ACTIONS = ("transfer_set_source", "transfer_set_destination")
RULE_ACTIONS = ("tag_add", "description_edit", "description_remove", "type_edit", "status_edit",
                *TRANSFER_ACTIONS)
EQUALITY = {"=": "equal", "equal": "equal", "is": "equal", "!=": "not_equal", "not_equal": "not_equal", "is not": "not_equal"}

class RuleFilter(inputs.Strict):
    field: inputs.RuleField = Field(description="description, amount, date, account or transaction_type")
    match: inputs.RuleMatch = Field(default="", description="description: any, phrase, exact, starts_with or wildcard; amount/date: =, >, >=, < or <=; account/transaction_type: = or !=")
    value: str = Field(description="The text, amount, date (YYYY-MM-DD), account name or id, or type")

class RuleAction(inputs.Strict):
    action: inputs.RuleActionKind = Field(description="tag_add, description_edit, description_remove, type_edit, status_edit, transfer_set_source or transfer_set_destination (these two also need a type_edit to transfer)")
    value: str = Field(default="", description="Full tag names (comma-separated) for tag_add; the words to remove for description_remove; the new text, type, status, or account name or id for the others")

def field_choices(options, field):
    """A dropdown's [(value, label)]. The form may list them on its first row only."""
    return options.get(field) or options.get(re.sub(r"-\d+$", "-0", field)) or []

def match_choice(options, field, value):
    """A dropdown's value for what the caller gave (a value or a label); unchanged when the form has no choices."""
    choices = field_choices(options, field)
    if not choices:
        return value
    low = str(value).strip().lower()
    for v, label in choices:
        if low in (str(v).lower(), str(label).strip().lower()):
            return v
    raise Problem(f"{value!r} isn't one of Buxfer's choices for {field}",
                  [f"Choices: {', '.join(quote(l or v) for v, l in choices)}"])

def may_reconcile(options, field, value):
    """Whether a status_edit value (as sent) sets Reconciled: anything that isn't plainly another status counts."""
    label = next((l for v, l in field_choices(options, field) if v == value), "") or STATUS_NAMES.get(value, value)
    return str(label).strip().lower() not in ("cleared", "pending")

def sets_transfer(options, field, value):
    """Whether a type_edit value (as sent) sets the type to transfer."""
    label = next((l for v, l in field_choices(options, field) if v == value), "") or value
    return str(label).strip().lower() == "transfer"

# The types whose transactions have one account each, so that an account filter says everything about where they are
ONE_ACCOUNT = ("expense", "income", "refund")
ONE_ACCOUNT_VALUES = {*ONE_ACCOUNT, *(str(apix.TYPE_CODES[t]) for t in ONE_ACCOUNT)}

def transfer_account(accounts, value):
    """(id, name) of a transfer's account, given either. Buxfer's rule form takes only the name, so a name that
    two accounts share is refused, even when the id was given: Buxfer could pick the other one, which
    BUXFER_WRITE_ACCOUNTS may not allow."""
    def plain(name):  # Buxfer may not tell accents, letter widths or invisible characters apart either
        letters = unicodedata.normalize("NFKD", str(name or "").casefold())
        return " ".join("".join(c for c in letters if unicodedata.category(c) not in ("Mn", "Cf")).split())
    name = value
    if value.isdigit():
        name = next((str(a.get("name") or "") for a in accounts if str(a.get("id")) == value), None)
        if name is None:
            raise Problem(f"No account with id {value} (see list_accounts)")
        if not plain(name):
            raise Problem(f"Account {value} has no name, and Buxfer needs one to set a transfer's account")
    same = {str(a.get("id")): str(a.get("name")) for a in accounts if plain(a.get("name")) == plain(name)}
    if not same:
        raise Problem(f"No account named {quote(name)} (see list_accounts)")
    if len(same) > 1:
        raise Problem("More than one account has this name, and a rule can only give Buxfer a transfer account's name, "
                      "so it could pick the wrong one. The person can rename one of them in Buxfer",
                      [f"Account {ident(i)}: {quote(n)}" for i, n in same.items()])
    return next(iter(same.items()))

async def rule_fields(filters, actions, options, accounts):
    """The rule form's filter-N/action-N fields, checked, then the rule's scope as rule_scope gives it."""
    if not filters or not actions:
        raise Problem("A rule needs at least one filter and one action")
    if len(filters) > RULE_ROWS or len(actions) > RULE_ROWS:
        raise Problem(f"A rule has at most {RULE_ROWS} filters and {RULE_ROWS} actions")
    out, account_filters, one_account, transfers, tag_names, types = {}, set(), False, set(), [], []
    for n, f in enumerate(filters):
        kind = f.field.strip().lower()
        if kind not in RULE_FILTERS:
            raise Problem(f"Filter field must be one of {', '.join(RULE_FILTERS)}")
        style = RULE_FILTERS[kind]
        if style is None:
            match = MATCH_TYPES.get((f.match or "any").strip().lower())
        elif style == "amount":
            match = AMOUNT_MATCHES.get((f.match or "=").strip().lower())
        else:
            match = EQUALITY.get((f.match or "=").strip().lower())
        if not match:
            raise Problem(f"Filter {n + 1}: {f.match!r} isn't a match type for {kind}")
        value = f.value.strip()
        if kind == "account":
            value = str(value if value.isdigit() else find_by_name(accounts, value, "account"))
            account_filters.add((value, match))
        elif kind == "date":
            value = web_date(value)
        elif kind == "amount":
            value = check_amount(value)
        out[f"filter-{n}"] = kind
        out[f"matchType-{kind}-filter-{n}"] = match_choice(options, f"matchType-{kind}-filter-{n}", match)
        out[f"value-{kind}-filter-{n}"] = match_choice(options, f"value-{kind}-filter-{n}", value) if kind != "account" else value
        if kind == "transaction_type" and match == "equal":
            sent = out[f"value-{kind}-filter-{n}"]
            label = next((l for v, l in field_choices(options, f"value-{kind}-filter-{n}") if v == sent), "") or sent
            # a name that isn't from the menu was sent as it is, and Buxfer takes only the menu's number
            one_account = one_account or (label != sent or str(sent).isdigit()) and str(label).strip().lower() in ONE_ACCOUNT_VALUES
    for n, a in enumerate(actions):
        kind = a.action.strip().lower()
        if kind not in RULE_ACTIONS:
            raise Problem(f"Action must be one of {', '.join(RULE_ACTIONS)}")
        value = a.value.strip()
        if kind == "tag_add":
            value = await check_tags(value)
            if not value:
                raise Problem("tag_add needs at least one tag")
            tag_names += value.split(",")
        elif not value:
            raise Problem(f"Action {kind} needs a value")
        elif kind in TRANSFER_ACTIONS:
            account_id, value = transfer_account(accounts, value)
            transfers.add((kind, account_id))
        out[f"action-{n}"] = kind
        out[f"value-{kind}-action-{n}"] = match_choice(options, f"value-{kind}-action-{n}", value) if kind in ("type_edit", "status_edit") else value
        if kind == "status_edit" and may_reconcile(options, f"value-{kind}-action-{n}", out[f"value-{kind}-action-{n}"]):
            write_policy.check_reconcile(kind="rules")
        if kind == "type_edit":
            types.append(sets_transfer(options, f"value-{kind}-action-{n}", out[f"value-{kind}-action-{n}"]))
    if transfers and not (types and all(types)):
        raise Problem("Buxfer only sets a transfer's source or destination in a rule that also sets the type to transfer: "
                      "add the action type_edit with the value transfer, and no other type")
    return out, account_filters, one_account, transfers, tag_names

def raw_ids(value):
    """The account ids in a rule's filter or action value, which may be an id, {id, name} or a list of either."""
    items = value if isinstance(value, list) else [value]
    return {str(v.get("id") if isinstance(v, dict) else v) for v in items or [None]}

def rule_scope(rule):
    """(account filters as (id, match), whether a type filter keeps it to ONE_ACCOUNT, transfer accounts it
    sets as (action, id), tag names it adds) from /apix/rules data."""
    data = rule.get("data") or {}
    filters = {(i, f.get("matchType")) for f in data.get("filters") or [] if f.get("filter") == "account"
               for i in raw_ids(f.get("value"))}
    one_account = any(f.get("filter") == "transaction_type" and f.get("matchType") == "equal"
                      and {str(i).strip().lower() for i in raw_ids(f.get("value"))} <= ONE_ACCOUNT_VALUES
                      for f in data.get("filters") or [])
    transfers, tags = set(), []
    for a in data.get("actions") or []:
        if a.get("action") in TRANSFER_ACTIONS:
            transfers |= {(a["action"], i) for i in raw_ids(a.get("value"))}
        elif a.get("action") == "tag_add":
            raw = a.get("value")
            items = raw if isinstance(raw, list) else [raw]
            tags += [str(v.get("name") if isinstance(v, dict) else v) for v in items if v]
    return filters, one_account, transfers, tags

async def check_rule_policy(account_filters, one_account, transfers, tag_names, rule_id=""):
    """A rule changes transactions in every account it reaches, so with a restricted
    BUXFER_WRITE_ACCOUNTS it must be limited to allowed accounts by an `account = <id>` filter,
    and to types with one account, as a transfer's other side may be anywhere. The accounts it moves transfers from or
    to must be allowed as well, but don't limit what it reaches. rule_id: for a rule as it is in Buxfer now."""
    write_policy.check_on("rules")
    if not write_policy.all_accounts_allowed() and not any(m == "equal" for _, m in account_filters):
        raise write_policy.PolicyError("With BUXFER_WRITE_ACCOUNTS set, a rule must have an 'account = ...' filter "
                                       f"for an allowed account ({write_policy.HOW_TO}).")
    ids = {i for i, _ in account_filters} | {i for _, i in transfers}
    # Anything but an id can't be checked, and 0 could mean any account
    if not write_policy.all_accounts_allowed() and any(not i.isdecimal() or not int(i) for i in ids):
        raise write_policy.PolicyError("An account in this rule couldn't be read, so it can't be checked against "
                                       f"BUXFER_WRITE_ACCOUNTS ({write_policy.HOW_TO}). Nothing was changed.")
    await check_policy(ids, kind="rules")
    if not write_policy.all_accounts_allowed() and not one_account:
        raise write_policy.PolicyError(
            (f"Rule {rule_id}, as it is now, may change transfers with accounts outside BUXFER_WRITE_ACCOUNTS, so this "
             "server can't replace or delete it. The person can do that on Buxfer's Rules page"
             if rule_id else
             "With BUXFER_WRITE_ACCOUNTS set, a rule must also have a 'transaction_type = ...' filter for "
             f"{', '.join(ONE_ACCOUNT[:-1])} or {ONE_ACCOUNT[-1]}, because a transfer's other account may not be allowed. "
             "For more than one of these types, save a rule for each")
            + f" ({write_policy.HOW_TO}). Nothing was changed.")
    if tag_names:
        write_policy.check_tags(tag_names, kind="rules")

async def website_save_rule(rule_id, filters, actions, apply_to_past):
    accounts = await apix.fetch_items("accounts")
    before = await apix.fetch_rules()
    old = None
    if rule_id:
        old = next((r for r in before if str(r.get("id")) == str(rule_id)), None)
        if not old:
            raise Problem(f"No rule with id {rule_id} (see list_rules)")
        await check_rule_policy(*rule_scope(old), rule_id=rule_id)
        token, action, fields, html = await apix.get_form_page("/rule/edit", {"id": rule_id})
        if str(fields.get("id")) != str(rule_id):
            raise apix.BuxferError("Buxfer's edit form is for a different rule; nothing was changed")
    else:
        token, action, fields, html = await apix.get_form_page("/rule/add")
    options = forms.parse_form_options(html)
    new, *scope = await rule_fields(filters, actions, options, accounts)
    await check_rule_policy(*scope)
    # start from the form, without its filter and action rows
    fields = {k: v for k, v in fields.items()
              if k and not re.match(r"(filter|action|matchType|value)-", k) and k != "applyRule"}
    fields.update(new)
    if apply_to_past:
        fields["applyRule"] = "on"
    audit.write([rule_id] if rule_id else [], ["filters", "actions"], before={rule_id: old.get("data")} if old else None,
                action="edit" if old else "create", apply_to_past=bool(apply_to_past))
    await apix.post_form(action, token, fields)
    look = f"Look for {'rule ' + rule_id if rule_id else 'the new rule'} with list_rules first."
    try:
        after = await apix.fetch_rules()
    except Exception as e:
        return writes.unchecked(e, look)
    if rule_id:
        got = next((r for r in after if str(r.get("id")) == str(rule_id)), None)
    else:
        known = {str(r.get("id")) for r in before}
        fresh = [r for r in after if str(r.get("id")) not in known]
        got = fresh[0] if len(fresh) == 1 else None
    if not got:
        return writes.unchecked(Problem("it doesn't read back as expected."), look)
    data = got.get("data") or {}
    matches = (len(data.get("filters") or []), len(data.get("actions") or [])) == (len(filters), len(actions))
    # by id: the form took the names, so make sure Buxfer picked the accounts that were checked, each on its side
    saved_filters, saved_one_account, saved, _ = rule_scope(got)
    asked = scope[2]
    right_accounts = asked == saved
    # with accounts limited, the filters that keep the rule inside the limit must be there as well
    right_filters = write_policy.all_accounts_allowed() or (saved_filters == scope[0] and saved_one_account)
    audit.done([got.get("id")], after={str(got.get("id")): data}, matches=matches and right_accounts and right_filters)
    past = " It was also applied to past transactions." if apply_to_past else ""
    if not right_accounts:
        def ids(transfers):
            return ", ".join(f"{word(a)} {ident(i)}" for a, i in sorted(transfers)) or "none"
        return answer("⚠️ Saved, but the rule's transfer source or destination isn't the account asked for (compare the "
                      f"ids). The rule is active now.{past} Tell the person: it has to be corrected or deleted. If this "
                      "server refuses to, because the saved account is outside BUXFER_WRITE_ACCOUNTS, they can do it on "
                      "Buxfer's Rules page.",
                      [format_rule(got), f"  Account ids asked for: {ids(asked)}", f"  Account ids saved: {ids(saved)}"])
    if not right_filters:
        return answer("⚠️ Saved, but the rule's account and type filters don't read back as asked, so it may reach accounts "
                      f"outside BUXFER_WRITE_ACCOUNTS. The rule is active now.{past} Tell the person: it has to be checked, "
                      "and corrected or deleted, on Buxfer's Rules page.", [format_rule(got)])
    if not matches:
        return answer("⚠️ Saved, but the rule reads back differently:", [format_rule(got)])
    verb = "Replaced" if rule_id else "Created"
    return answer(f"✅ {verb} the rule.{past}", [format_rule(got)])

@tool(name="save_rule", title="Add or replace a rule", annotations=WRITE)
async def save_rule(
        filters: inputs.about(list[RuleFilter], "Up to 5; all must match"),
        actions: inputs.about(list[RuleAction], "Up to 5"),
        rule_id: inputs.about(str, "The one to replace, from list_rules") = "",
        apply_to_past: inputs.about(bool, "true also runs it on existing transactions") = False,
) -> str:
    """Create a Buxfer rule or, with rule_id, replace one as a whole: filters and actions you leave out are gone. When the server's config limits accounts, the rule needs an 'account =' filter for an allowed one and a 'transaction_type =' filter for expense, income or refund. Use apply_to_past, which changes existing transactions, only when the person asked for that."""
    logger.info("Saving a rule")
    if rule_id and not str(rule_id).strip().isdigit():  # a blank one too: it was meant to replace a rule
        return "❌ Error: rule_id is a number from list_rules"
    return await writes.save(lambda: website_save_rule(str(rule_id).strip(), filters, actions, apply_to_past),
                             "saving a rule")

async def check_deletable(ids):
    """The rules with these ids, read and checked."""
    write_policy.check_delete("rules")
    rules = {str(r.get("id")): r for r in await apix.fetch_rules()}
    missing = [i for i in ids if i not in rules]
    if missing:
        raise Problem(f"No rule with id {', '.join(missing)} (see list_rules); nothing was deleted")
    for i in ids:
        await check_rule_policy(*rule_scope(rules[i]), rule_id=i)
    return [rules[i] for i in ids]

async def website_delete_rules(ids, ctx):
    found, note, stop = await writes.confirmed(
        ctx, lambda: check_deletable(ids), format_rule,
        lambda rules: f"Delete these {len(rules)} Buxfer rules? This can't be undone.", "deleted")
    if stop:
        return stop
    lines = [format_rule(r) for r in found]
    for n, i in enumerate(ids):
        try:
            token, action, fields = await apix.get_form("/rule/delete", {"id": i})
            if str(fields.get("id")) != i or "all" in str(action).lower():
                raise apix.BuxferError(f"Buxfer's delete form isn't for rule {i}; it wasn't deleted")
            audit.write([i], before={i: found[n].get("data")})
            await apix.post_form(action, token, fields)
        except Exception as e:
            return with_note(note, writes.stopped(len(ids), lines[n], e, lines[:n]))
    done = (f"🗑️ Deleted {len(ids)} rule{'s' if len(ids) != 1 else ''} (this can't be undone; "
            "tags they already added stay):")
    try:
        left = [r for r in await apix.fetch_rules() if str(r.get("id")) in ids]
    except Exception as e:
        return note + writes.unchecked(e, f"Look with list_rules first.\n\n{done}", lines)
    if left:
        raise apix.BuxferError(f"Buxfer still shows rule {', '.join(str(r.get('id')) for r in left)} after the delete",
                               ["Asked to delete:", *lines])
    return note + answer(done, lines)

@tool(name="delete_rules", title="Delete rules", annotations=WRITE)
async def delete_rules(
        rule_ids: inputs.about(inputs.Names, "Up to 50, from list_rules"),
        ctx: Context = None,
) -> str:
    """Delete Buxfer rules. Can't be undone; tags they already added stay. Each is checked first: if any is missing or not allowed, nothing is deleted. More than one needs the person's OK in the app's own dialog; in an app without one, a call takes at most 5 (the server's config can change that)."""
    logger.info("Deleting rules")
    ids = split_refs(joined(rule_ids))
    bad = [i for i in ids if not i.isdigit()]
    if bad or not ids:
        return f"❌ Error: Give rule ids (numbers from list_rules){': ' + repr(bad[0]) if bad else ''}"
    if len(ids) > DELETE_MAX:
        return f"❌ Error: At most {DELETE_MAX} rules per call"
    return await writes.save(lambda: website_delete_rules(ids, ctx), "deleting rules")
