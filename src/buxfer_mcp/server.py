#!/usr/bin/env python3
"""
Simple Buxfer MCP Server - Manage your Buxfer transactions and accounts
"""
import asyncio
import json
import os
import re
import sys

from mcp.server.mcpserver import Context
from pydantic import BaseModel, Field

from . import apix, credentials, public_api, tools, write_policy, writes
from .app import READ_ONLY, SIGN_IN, WRITE, logger, mcp
from .website import AMOUNT_MATCHES, MATCH_TYPES, find_by_name, with_source
from .version import __version__
from .writes import DELETE_MAX, check_amount, check_policy, check_tags, confirm_items, split_refs, web_date

# Importing tools registers every tool with mcp.
__all__ = ["main", "mcp", "tools"]


# Configuration
LOGIN_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "login.py")
LOGIN_TIMEOUT = 330  # seconds; the script itself gives up after 300

# === WEBSITE SESSION (website API) ===

def format_rule(rule):
    """Format one rule from /apix/rules: its filters (all must match) and actions."""
    data = rule.get("data", {}) or {}
    filters = []
    for f in data.get("filters", []) or []:
        value = f.get("valueForDisplay", f.get("value", ""))
        filters.append(f"{f.get('filter', '?')} {f.get('matchType', '?')} \"{value}\"")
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
        actions.append(f"{a.get('action', '?')} \"{value}\"")
    text = f"• Rule {rule.get('id', 'N/A')}\n"
    text += f"  If: {' AND '.join(filters) if filters else '(no filters)'}\n"
    text += f"  Then: {'; '.join(actions) if actions else '(no actions)'}"
    return text

@mcp.tool(name="list_rules", title="List rules", annotations=READ_ONLY)
async def list_rules(search: str = "") -> str:
    """Get Buxfer's auto-categorisation rules: each rule's filters (description, account, amount, type, date; all must match) and actions (add tags, set description, type or status). search keeps rules whose filters or actions contain the text, case-insensitive (e.g. a supplier name or a tag). Read-only; needs a Buxfer website session from sign_in."""
    logger.info("Fetching rules")
    try:
        rules = await apix.fetch_rules()
    except apix.SessionError as e:
        return f"🔒 {e}"
    except Exception as e:
        logger.error(f"Error listing rules: {e}")
        return f"❌ Error: {str(e)}"

    total = len(rules)
    if search:
        needle = search.lower()
        rules = [r for r in rules if needle in json.dumps(r.get("data", {}), ensure_ascii=False).lower()]
    if not rules:
        return f"ℹ️ No rules found{' matching ' + repr(search) if search else ''} ({total} rules in total)"

    heading = f"⚙️ **Buxfer Rules** ({len(rules)} of {total}" + (f" matching '{search}'" if search else "") + ")\n\n"
    return heading + "\n\n".join(format_rule(r) for r in rules)

# === RULES: create, replace, delete (website) ===

RULE_ROWS = 5
RULE_FILTERS = {"description": None, "amount": "amount", "date": "amount", "account": "account", "transaction_type": "account"}
RULE_ACTIONS = ("tag_add", "description_edit", "description_remove", "type_edit", "status_edit",
                "transfer_set_source", "transfer_set_destination")
EQUALITY = {"=": "equal", "equal": "equal", "is": "equal", "!=": "not_equal", "not_equal": "not_equal", "is not": "not_equal"}

class RuleFilter(BaseModel):
    field: str = Field(description="description, amount, date, account or transaction_type")
    match: str = Field(default="", description="description: any, phrase, exact, starts_with or wildcard; amount/date: =, >, >=, < or <=; account/transaction_type: = or !=")
    value: str = Field(description="The text, amount, date (YYYY-MM-DD), account name or id, or type")

class RuleAction(BaseModel):
    action: str = Field(description="tag_add, description_edit, description_remove, type_edit, status_edit, transfer_set_source or transfer_set_destination")
    value: str = Field(default="", description="Full tag names (comma-separated) for tag_add; the new text, type, status or account for the others")

def match_choice(options, field, value):
    """A dropdown's value for what the caller gave (a value or a label); unchanged when the form has no choices."""
    # the form may list a dropdown's choices on its first row only
    choices = options.get(field) or options.get(re.sub(r"-\d+$", "-0", field)) or []
    if not choices:
        return value
    low = str(value).strip().lower()
    for v, label in choices:
        if low in (str(v).lower(), str(label).strip().lower()):
            return v
    raise ValueError(f"{value!r} isn't one of Buxfer's choices for {field}: {', '.join(l or v for v, l in choices)}")

async def rule_fields(filters, actions, options, accounts):
    """The rule form's filter-N/action-N fields, checked."""
    if not filters or not actions:
        raise ValueError("A rule needs at least one filter and one action")
    if len(filters) > RULE_ROWS or len(actions) > RULE_ROWS:
        raise ValueError(f"A rule has at most {RULE_ROWS} filters and {RULE_ROWS} actions")
    out, account_ids, tag_names = {}, set(), []
    for n, f in enumerate(filters):
        kind = f.field.strip().lower()
        if kind not in RULE_FILTERS:
            raise ValueError(f"Filter field must be one of {', '.join(RULE_FILTERS)}")
        style = RULE_FILTERS[kind]
        if style is None:
            match = MATCH_TYPES.get((f.match or "any").strip().lower())
        elif style == "amount":
            match = AMOUNT_MATCHES.get((f.match or "=").strip().lower())
        else:
            match = EQUALITY.get((f.match or "=").strip().lower())
        if not match:
            raise ValueError(f"Filter {n + 1}: {f.match!r} isn't a match type for {kind}")
        value = f.value.strip()
        if kind == "account":
            value = str(value if value.isdigit() else find_by_name(accounts, value, "account"))
            account_ids.add((value, match))
        elif kind == "date":
            value = web_date(value)
        elif kind == "amount":
            value = check_amount(value)
        out[f"filter-{n}"] = kind
        out[f"matchType-{kind}-filter-{n}"] = match_choice(options, f"matchType-{kind}-filter-{n}", match)
        out[f"value-{kind}-filter-{n}"] = match_choice(options, f"value-{kind}-filter-{n}", value) if kind != "account" else value
    for n, a in enumerate(actions):
        kind = a.action.strip().lower()
        if kind not in RULE_ACTIONS:
            raise ValueError(f"Action must be one of {', '.join(RULE_ACTIONS)}")
        value = a.value.strip()
        if kind == "tag_add":
            value = await check_tags(value)
            if not value:
                raise ValueError("tag_add needs at least one tag")
            tag_names += value.split(",")
        elif kind in ("transfer_set_source", "transfer_set_destination"):
            value = str(value if value.isdigit() else find_by_name(accounts, value, "account"))
            account_ids.add((value, "equal"))
        elif kind != "description_remove" and not value:
            raise ValueError(f"Action {kind} needs a value")
        out[f"action-{n}"] = kind
        if kind != "description_remove":
            out[f"value-{kind}-action-{n}"] = match_choice(options, f"value-{kind}-action-{n}", value) if kind in ("type_edit", "status_edit") else value
    return out, account_ids, tag_names

def rule_scope(rule):
    """(account ids a rule is limited to, tag names it adds) from /apix/rules data."""
    data = rule.get("data") or {}
    accounts = {(str(f.get("value")), f.get("matchType")) for f in data.get("filters") or [] if f.get("filter") == "account"}
    tags = []
    for a in data.get("actions") or []:
        if a.get("action") == "tag_add":
            raw = a.get("value")
            items = raw if isinstance(raw, list) else [raw]
            tags += [str(v.get("name") if isinstance(v, dict) else v) for v in items if v]
    return accounts, tags

async def check_rule_policy(account_ids, tag_names):
    """A rule changes transactions in every account it reaches, so with a restricted
    BUXFER_WRITE_ACCOUNTS it must be limited to allowed accounts by an `account = <id>` filter."""
    write_policy.check_on("rules")
    limited = {i for i, m in account_ids if m == "equal"}
    if not write_policy.all_accounts_allowed() and not limited:
        raise write_policy.PolicyError("With BUXFER_WRITE_ACCOUNTS set, a rule must have an 'account = ...' filter "
                                       f"for an allowed account ({write_policy.HOW_TO}).")
    await check_policy({i for i, _ in account_ids} or set(), kind="rules")
    if tag_names:
        write_policy.check_tags(tag_names, kind="rules")

async def website_save_rule(rule_id, filters, actions, apply_to_past):
    accounts = await apix.fetch_items("accounts")
    before = await apix.fetch_rules()
    old = None
    if rule_id:
        old = next((r for r in before if str(r.get("id")) == str(rule_id)), None)
        if not old:
            raise ValueError(f"No rule with id {rule_id} (see list_rules)")
        await check_rule_policy(*rule_scope(old))
        token, action, fields, html = await apix.get_form_page("/rule/edit", {"id": rule_id})
        if str(fields.get("id")) != str(rule_id):
            raise apix.BuxferError("Buxfer's edit form is for a different rule; nothing was changed")
    else:
        token, action, fields, html = await apix.get_form_page("/rule/add")
    options = apix.parse_form_options(html)
    new, account_ids, tag_names = await rule_fields(filters, actions, options, accounts)
    await check_rule_policy(account_ids, tag_names)
    # start from the form, without its filter and action rows
    fields = {k: v for k, v in fields.items()
              if k and not re.match(r"(filter|action|matchType|value)-", k) and k != "applyRule"}
    fields.update(new)
    if apply_to_past:
        fields["applyRule"] = "on"
    await apix.post_form(action, token, fields)
    await asyncio.sleep(writes.WRITE_DELAY)
    after = await apix.fetch_rules()
    if rule_id:
        got = next((r for r in after if str(r.get("id")) == str(rule_id)), None)
    else:
        known = {str(r.get("id")) for r in before}
        fresh = [r for r in after if str(r.get("id")) not in known]
        got = fresh[0] if len(fresh) == 1 else None
    if not got:
        raise apix.BuxferError("Buxfer accepted the rule, but it doesn't read back as expected; check list_rules")
    data = got.get("data") or {}
    if len(data.get("filters") or []) != len(filters) or len(data.get("actions") or []) != len(actions):
        return "⚠️ Saved, but the rule reads back differently:\n" + format_rule(got)
    verb = "Replaced" if rule_id else "Created"
    past = " It was also applied to past transactions." if apply_to_past else ""
    return f"✅ {verb} rule {got.get('id')}.{past}\n" + format_rule(got)

@mcp.tool(name="save_rule", title="Add or replace a rule", annotations=WRITE)
async def save_rule(filters: list[RuleFilter], actions: list[RuleAction], rule_id: str = "", apply_to_past: bool = False) -> str:
    """Create a Buxfer rule, or replace one as a whole (give rule_id from list_rules). filters (all must match, up to 5): field description, amount, date, account or transaction_type, with match and value. actions (up to 5): tag_add (full tag names, comma-separated; tags must exist), description_edit, description_remove, type_edit, status_edit, transfer_set_source or transfer_set_destination. apply_to_past=true also runs it on existing transactions. When the server's config limits accounts (BUXFER_WRITE_ACCOUNTS), the rule needs an 'account =' filter for an allowed account, and replacing a rule needs the same of the old one; tags it adds must be allowed by BUXFER_WRITE_TAGS. Needs the Buxfer website session (sign_in)."""
    logger.info("Saving a rule")
    try:
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        if rule_id and not str(rule_id).strip().isdigit():
            return "❌ Error: rule_id is a number from list_rules"
        return with_source(await website_save_rule(str(rule_id).strip(), filters, actions, apply_to_past), "website")
    except (apix.SessionError, write_policy.PolicyError) as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error saving a rule: {e}")
        return f"❌ Error: {str(e)}"

async def website_delete_rules(ids, ctx):
    rules = {str(r.get("id")): r for r in await apix.fetch_rules()}
    missing = [i for i in ids if i not in rules]
    if missing:
        raise ValueError(f"No rule with id {', '.join(missing)} (see list_rules); nothing was deleted")
    for i in ids:
        await check_rule_policy(*rule_scope(rules[i]))
    lines = [format_rule(rules[i]) for i in ids]
    note = ""
    if len(ids) > 1:
        go, note = await confirm_items(ctx, f"Delete these {len(ids)} Buxfer rules? This can't be undone.", lines)
        if not go:
            return "🛑 Not confirmed, so nothing was deleted."
    for n, i in enumerate(ids):
        if n:
            await asyncio.sleep(writes.WRITE_DELAY)
        token, action, fields = await apix.get_form("/rule/delete", {"id": i})
        if str(fields.get("id")) != i or "all" in str(action).lower():
            raise apix.BuxferError(f"Buxfer's delete form isn't for rule {i}; stopped")
        await apix.post_form(action, token, fields)
    await asyncio.sleep(writes.WRITE_DELAY)
    left = [r for r in await apix.fetch_rules() if str(r.get("id")) in ids]
    if left:
        raise apix.BuxferError(f"Buxfer still shows rule {', '.join(str(r.get('id')) for r in left)} after the delete")
    return (note + f"🗑️ Deleted {len(ids)} rule{'s' if len(ids) != 1 else ''} (this can't be undone; "
            "tags they already added stay):\n" + "\n".join(lines))

@mcp.tool(name="delete_rules", title="Delete rules", annotations=WRITE)
async def delete_rules(rule_ids: str, ctx: Context = None) -> str:
    """Delete Buxfer rules by id (comma-separated, up to 50; ids from list_rules). Can't be undone; tags they already added stay. Every rule is checked first, and nothing is deleted if any id is missing or outside what the server's config allows (with BUXFER_WRITE_ACCOUNTS set, each rule must have an 'account =' filter for an allowed account). Deleting more than one asks the person to confirm in the app's own dialog where the app supports it. Needs the Buxfer website session (sign_in)."""
    logger.info("Deleting rules")
    try:
        ids = split_refs(rule_ids)
        bad = [i for i in ids if not i.isdigit()]
        if bad or not ids:
            return f"❌ Error: Give rule ids (numbers from list_rules){': ' + repr(bad[0]) if bad else ''}"
        if len(ids) > DELETE_MAX:
            return f"❌ Error: At most {DELETE_MAX} rules per call"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_delete_rules(ids, ctx), "website")
    except (apix.SessionError, write_policy.PolicyError) as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error deleting rules: {e}")
        return f"❌ Error: {str(e)}"

async def run_login_script():
    """Run login.py in its own process; returns (ok, message)."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, LOGIN_SCRIPT,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=LOGIN_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        return False, "The sign-in window didn't finish in time."
    lines = [l for l in out.decode(errors="replace").splitlines() if l.strip()]
    try:
        status = json.loads(lines[-1])
        return bool(status.get("ok")), str(status.get("message", ""))
    except (IndexError, ValueError):
        return False, f"The sign-in helper stopped unexpectedly (exit code {proc.returncode})."

@mcp.tool(name="sign_in", title="Sign in to Buxfer", annotations=SIGN_IN)
async def sign_in(clear: bool = False) -> str:
    """Sign in to Buxfer's website so the rules and transaction-detail tools work. Opens a browser window on the person's computer at Buxfer's login page; the person signs in there themselves (Claude never sees the password), and the session is saved in the OS keyring. Takes up to 5 minutes while waiting for the person. With clear=true, removes the saved session instead. Also checks the API token used by the other tools and reports whether it works."""
    if clear:
        credentials.clear_session()
        return "✅ Buxfer website session removed from the keyring."

    session_text = None
    if credentials.get_session():
        try:
            await apix.session_user()
            session_text = "✅ Already signed in to Buxfer's website."
        except apix.SessionError:
            pass  # expired: sign in again
        except Exception as e:
            logger.warning(f"Session check failed: {e}")

    if session_text is None:
        logger.info("Opening Buxfer sign-in window")
        ok, message = await run_login_script()
        session_text = ("✅ " if ok else "❌ ") + message

    return session_text + "\n" + await token_status()

TOKEN_HELP = "see the README, 'Save your API token'"

async def token_status():
    """One line on the API token (the public-API fallback): present, where from, and valid."""
    source = credentials.token_source()
    if not source:
        return ("ℹ️ No Buxfer API token. That's fine while you're signed in: every tool uses the website session. "
                f"The token is only a fallback for when the session has expired ({TOKEN_HELP}).")
    try:
        await public_api.make_buxfer_request("GET", "tags")
    except Exception:
        return f"⚠️ The Buxfer API token was refused or couldn't be checked ({TOKEN_HELP})."
    if source == "keyring":
        return "✅ API token OK (from the OS keyring)."
    return f"✅ API token OK, but it's in the Claude config as plain text ({TOKEN_HELP})."

# === SERVER STARTUP ===
def main():
    """Run the server on stdio (Claude Desktop starts it this way)."""
    logger.info(f"Starting Buxfer MCP server {__version__}...")
    
    credentials.migrate_token_from_env()
    if not credentials.get_token():
        logger.info("No Buxfer API token - tools need the website session (no public-API fallback)")
    if not credentials.get_session():
        logger.info("No Buxfer website session - reads fall back to the public API; writes need sign_in")
    
    try:
        mcp.run(transport='stdio')
    except Exception as e:
        logger.error(f"Server error: {e}", exc_info=True)
        sys.exit(1)

if __name__ == "__main__":
    main()
