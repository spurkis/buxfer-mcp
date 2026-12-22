"""Transactions: list_transactions and save_transaction."""
import asyncio
import calendar
import datetime
import json

from .. import apix, audit, credentials, public_api, write_policy, writes
from ..app import FAILED, READ_ONLY, WRITE, logger, tool
from ..public_api import format_transaction
from ..website import AMOUNT_MATCHES, FALLBACK_NOTE, MATCH_TYPES, find_by_name, web_txn, website_or_public, with_note, with_source
from ..writes import MEMO_MAX, STATUS_CODES, check_amount, check_policy, check_tags, compare, date_note, readback, snapshot, txn_accounts, web_date

# --- transactions ---

DEFAULT_LIMIT, MAX_LIMIT = 50, 500

def month_range(text, today=None):
    """'jan 2024', 'January', '2024-01' -> (first day, last day) as YYYY-MM-DD; ValueError if unreadable."""
    today = today or datetime.date.today()
    text = text.strip()
    for fmt in ("%b %Y", "%B %Y", "%Y-%m", "%b", "%B"):
        try:
            d = datetime.datetime.strptime(text.title(), fmt)
        except ValueError:
            continue
        year = d.year if "%Y" in fmt else today.year
        last = calendar.monthrange(year, d.month)[1]
        return f"{year}-{d.month:02d}-01", f"{year}-{d.month:02d}-{last:02d}"
    raise ValueError(f"Couldn't read month '{text}': use e.g. 'jan 2024' or '2024-01'")

async def web_params(f):
    """Website filter parameters for list_transactions' arguments f: (params, type_filter). ValueError if invalid."""
    params = {}
    if f["account_id"]:
        params["accountId"] = f["account_id"]
    elif f["account_name"]:
        params["accountId"] = find_by_name(await apix.fetch_items("accounts"), f["account_name"], "account")
    if f["untagged"]:
        if f["tag_name"]:
            raise ValueError("Use tag_name or untagged, not both")
        params["tagId"] = 0
    elif f["tag_name"]:
        params["tagId"] = find_by_name(await apix.fetch_items("tags"), f["tag_name"], "tag", ("name", "relativeName"))
    start, end = f["start_date"], f["end_date"]
    if f["month"] and not (start or end):
        start, end = month_range(f["month"])
    if start:
        params["startDate"] = start
    if end:
        params["endDate"] = end
    if f["status"]:
        params["status"] = f["status"].lower()
    type_filter = ""
    if f["transaction_type"]:
        code = apix.TYPE_CODES.get(f["transaction_type"].lower())
        if code:
            params["transactionType"] = code
        else:
            type_filter = f["transaction_type"].lower()  # filtered here, after fetching
    if f["keywords"]:
        match = MATCH_TYPES.get((f["match_type"] or "any").lower())
        if not match:
            raise ValueError(f"match_type must be one of {', '.join(sorted(set(MATCH_TYPES)))}")
        params["keywords"] = f["keywords"]
        params["keywords-matchType"] = match
    if f["amount"]:
        match = AMOUNT_MATCHES.get((f["amount_match"] or "=").lower())
        if not match:
            raise ValueError("amount_match must be one of =, >, >=, <, <=")
        params["amount"] = f["amount"]
        params["amount-matchType"] = match
    return params, type_filter

async def web_transactions(f):
    """Website listing for the filters f (a dict of list_transactions' arguments)."""
    try:
        params, type_filter = await web_params(f)
    except ValueError as e:
        return f"❌ Error: {e}"
    if "," in str(params.get("accountId", "")) and not f.get("summary"):
        return "❌ Error: account_id takes one account when listing (several only with summary=true)"
    if f.get("summary"):
        if type_filter:
            return f"❌ Error: summary can't filter by type '{type_filter}' (only expense, income, transfer, refund)"
        return await web_summary(params, f.get("by_account"))

    try:
        limit = int(f["limit"] or DEFAULT_LIMIT)
        page = max(1, int(f["page"] or 1))
    except ValueError:
        return "❌ Error: limit and page must be whole numbers"
    limit = min(MAX_LIMIT, max(1, limit))
    page_span = -(-limit // apix.PAGE_SIZE) * apix.PAGE_SIZE  # whole website pages
    items, more = await apix.fetch_transactions(params, limit, start=(page - 1) * page_span + 1)

    if not f["include_forecast"]:
        items = [t for t in items if not t.get("isForecastTransaction")]
    if type_filter:
        items = [t for t in items if str(t.get("transactionType", "")).lower() == type_filter]
    if not items:
        return "ℹ️ No transactions found matching your criteria" + (
            f" on page {page}" if page > 1 else "")

    if f["raw"]:
        return json.dumps({"page": page, "returned": len(items), "more": more, "transactions": items},
                          indent=2, ensure_ascii=False)

    text = f"📋 **Buxfer Transactions** (page {page}, {len(items)} shown)\n\n"
    filters = [f"{k}={v}" for k, v in params.items()]
    if filters:
        text += f"**Filters:** {', '.join(filters)}\n\n"
    if type_filter:
        text += f"ℹ️ Type '{type_filter}' was filtered after fetching, so a page can hold fewer than {limit}.\n\n"
    text += "\n\n".join(format_transaction(web_txn(t), t) for t in items)
    if more:
        text += f"\n\n**More transactions match:** ask for page={page + 1}"
    return text

STATUSES = ("pending", "cleared", "reconciled")

async def web_summary(params, by_account=False):
    """Counts by status (and by account when asked), from the totals on Buxfer's list pages."""
    statuses = [params["status"]] if params.get("status") else list(STATUSES)
    base = {k: v for k, v in params.items() if k != "status"}
    totals = {}
    for n, st in enumerate(statuses):
        if n:
            await asyncio.sleep(apix.PAGE_DELAY)
        totals[st] = await apix.fetch_total({**base, "status": st})
    rows = {}
    if by_account:
        accounts = await apix.fetch_items("accounts")
        names = {str(a.get("id")): a.get("name") for a in accounts}
        given = [i.strip() for i in str(base.get("accountId") or "").split(",") if i.strip()]
        ids = given or list(names)
        for st in statuses:
            if not totals[st]:
                continue
            for aid in ids:
                await asyncio.sleep(apix.PAGE_DELAY)
                count = await apix.fetch_total({**base, "accountId": aid, "status": st})
                if count:
                    rows.setdefault(names.get(aid, aid), {})[st] = count
    text = "📊 **Buxfer Transactions summary**\n\n"
    filters = [f"{k}={v}" for k, v in params.items()]
    if filters:
        text += f"**Filters:** {', '.join(filters)}\n\n"
    text += "| Account | " + " | ".join(st.title() for st in statuses) + " | Total |\n"
    text += "|---" * (len(statuses) + 2) + "|\n"
    for name in sorted(rows, key=str.lower):
        row = rows[name]
        text += f"| {name} | " + " | ".join(f"{row.get(st, 0):,}" for st in statuses) + f" | {sum(row.values()):,} |\n"
    text += "| **All** | " + " | ".join(f"{totals[st]:,}" for st in statuses) + f" | {sum(totals.values()):,} |\n"
    if rows:
        text += "\nA transfer between two accounts counts under each account, but once in All."
    elif not by_account:
        text += "\nAdd by_account=true for a row per account."
    return text

WEB_ONLY_FILTERS = ("keywords", "amount", "include_forecast", "summary")

@tool(name="list_transactions", title="Find transactions", annotations=READ_ONLY)
async def list_transactions(account_id: str = "", account_name: str = "", tag_name: str = "", start_date: str = "", end_date: str = "", month: str = "", status: str = "", transaction_type: str = "", untagged: bool = False, keywords: str = "", match_type: str = "", amount: str = "", amount_match: str = "", include_forecast: bool = False, limit: str = "", page: str = "1", raw: bool = False, details: bool = False, summary: bool = False, by_account: bool = False) -> str:
    """Find Buxfer transactions. Filters: account_id or account_name; tag_name (full name, e.g. 'Home / Repairs') or untagged=true; start_date and end_date (YYYY-MM-DD) or month (e.g. 'jan 2024'); status (cleared/pending/reconciled); transaction_type (expense/income/transfer/refund/...); keywords, searched in description and memo, with match_type any (default; any word), phrase, exact, starts_with or wildcard (* per word); amount with amount_match =, >, >=, < or <= (on the absolute amount). Each result includes memo, currency, split and attachment flags. Returns up to limit transactions (default 50, max 500) per page; ask for page=2 and on when more match. Buxfer's forecast (future repeats within 30 days) is left out unless include_forecast=true. Buxfer leaves saved transactions with a future date out of a list by date: give keywords to find them. raw=true returns Buxfer's JSON. summary=true returns counts by status (pending, cleared, reconciled) instead of the list, e.g. how many need reconciling; add by_account=true for a row per account (slower: one request per account). Uses the Buxfer website session (sign_in); without one, falls back to the public API, which has no keyword, amount, forecast or summary options and no memo unless details=true."""
    logger.info("Fetching transactions")
    f = dict(account_id=account_id, account_name=account_name, tag_name=tag_name, start_date=start_date,
             end_date=end_date, month=month, status=status, transaction_type=transaction_type,
             untagged=untagged, keywords=keywords, match_type=match_type, amount=amount,
             amount_match=amount_match, include_forecast=include_forecast, limit=limit, page=page, raw=raw,
             summary=summary, by_account=by_account)

    async def website():
        return await web_transactions(f)

    async def public():
        used = [k for k in WEB_ONLY_FILTERS if f[k]]
        if used:
            return f"🔒 {', '.join(used)} need Buxfer's website. {apix.SIGN_IN_MESSAGE}"
        return await public_api.public_tx_transactions(account_id, account_name, tag_name, start_date, end_date, month,
                                            status, transaction_type, untagged, page, raw, details)

    return await website_or_public(website, public)

# === WRITES: transactions on the website, public API as the fallback ===

# Fields the add/edit form must carry, or the write stops (fail closed: the website may have changed).
FORM_FIELDS = ("transType", "description", "amount", "accountId", "fromAccountId", "toAccountId",
               "tagNames", "date", "memo", "url", "status")

ACCOUNT_ARGS = ("account_id", "account_name", "from_account_id", "to_account_id")

def place_accounts(fields, ttype, account_id, from_id, to_id):
    """Put the account ids where the form expects them for this type."""
    if ttype == "transfer":
        fields["fromAccountId"], fields["toAccountId"] = from_id or account_id or "", to_id or ""
        fields["accountId"] = fields["fromAccountId"] or fields["toAccountId"]
    elif ttype in ("income", "refund"):
        fields["accountId"] = fields["toAccountId"] = account_id
        fields["fromAccountId"] = ""
    else:
        fields["accountId"] = fields["fromAccountId"] = account_id
        fields["toAccountId"] = ""

# One save at a time: two at once with the same description could each find the other's transaction
SAVING = asyncio.Lock()

async def website_set_transaction(a):
    """Create or change a transaction on the website. a: the tool's arguments."""
    tid = a["transaction_id"]
    wanted = {}
    if a["description"].strip():
        wanted["description"] = a["description"].strip()
    if a["amount"]:
        wanted["amount"] = check_amount(a["amount"])
    if a["date"]:
        web_date(a["date"])
        wanted["date"] = datetime.datetime.strptime(a["date"].strip(), "%Y-%m-%d").date().isoformat()  # '2026-1-5' too
    if a["transaction_type"]:
        if a["transaction_type"].lower() not in apix.TYPE_CODES:
            return f"❌ Error: transaction_type must be one of {', '.join(apix.TYPE_CODES)}"
        wanted["type"] = a["transaction_type"].lower()
    if a["status"]:
        if a["status"].lower() not in STATUS_CODES:
            return "❌ Error: status must be cleared, pending or reconciled"
        wanted["status"] = a["status"].lower()
    if a["memo"]:
        if len(a["memo"]) > MEMO_MAX:
            return f"❌ Error: memo is {len(a['memo'])} characters; Buxfer keeps at most {MEMO_MAX}"
        wanted["memo"] = a["memo"]
    if a["url"]:
        wanted["url"] = a["url"]
    if a["tags"]:
        wanted["tags"] = await check_tags(a["tags"])

    account_id = a["account_id"]
    if a["account_name"]:
        if tid:
            return "❌ Error: account_name only applies when creating; pass account_id to move a transaction"
        account_id = str(find_by_name(await apix.fetch_items("accounts"), a["account_name"], "account"))

    if tid:
        before = await apix.fetch_transaction(tid)
        ttype = wanted.get("type") or before.get("transactionType")
        if ttype not in apix.TYPE_CODES:
            return f"❌ Error: this server can't edit '{ttype}' transactions yet"
        if before.get("isSplit") or before.get("canEdit") is False:
            return "❌ Error: this transaction is split (or part of a split), which this server can't edit yet"
        new_accounts = {x for x in (account_id, a["from_account_id"], a["to_account_id"]) if x}
        await check_policy(txn_accounts(before) | new_accounts)
        if not wanted and not new_accounts:
            return "❌ Error: Provide at least one field to change"
        token, action, fields = await apix.get_form("/transaction/edit", {"id": tid})
        if str(fields.get("parentTid")) != str(tid):
            raise apix.BuxferError("Buxfer's edit form is for a different transaction; nothing was changed")
    else:
        ttype = wanted.get("type", "expense")
        if not wanted.get("description"):
            return "❌ Error: Description is required"
        if not wanted.get("amount"):
            return "❌ Error: Amount is required"
        if ttype == "transfer":
            if not (a["from_account_id"] or a["to_account_id"] or account_id):
                return "❌ Error: A transfer needs from_account_id and/or to_account_id"
        elif not account_id or a["from_account_id"] or a["to_account_id"]:
            return "❌ Error: Give account_id or account_name (from_account_id/to_account_id are only for transfers)"
        accounts = {x for x in (account_id, a["from_account_id"], a["to_account_id"]) if x}
        await check_policy(accounts)
        query = {"accountId": a["from_account_id"] or a["to_account_id"] or account_id,
                 "startDate": wanted.get("date") or datetime.date.today().isoformat()}
        query["endDate"] = query["startDate"]
        by_date, by_keyword = new_queries(query, wanted["description"])
        existing = {t.get("id") for t in (await apix.fetch_transactions(by_date, 200))[0]}
        await asyncio.sleep(apix.PAGE_DELAY)
        queries = (by_date, by_keyword)
        try:
            existing |= {t.get("id") for t in (await apix.fetch_transactions(by_keyword, 200))[0]}
        except ValueError as e:
            if query["startDate"] > datetime.date.today().isoformat():
                raise apix.BuxferError(f"Buxfer couldn't search for this description, and a future transaction can't be "
                                       f"checked without that, so nothing was saved. Try again, or change the "
                                       f"description. ({e})") from None
            queries = (by_date,)  # enough up to today
        token, action, fields = await apix.get_form(
            "/transaction/add", {"amountType": "paid", "accountId": query["accountId"]})

    missing = [f for f in FORM_FIELDS if f not in fields]
    if missing:
        raise apix.BuxferError(f"Buxfer's form is missing {', '.join(missing)}; nothing was changed")
    if "periodUnit" in fields:
        fields["periodUnit"] = "never"  # any other value makes a repeating transaction

    old_url = fields["url"]
    fields["transType"] = str(apix.TYPE_CODES[ttype])
    if wanted.get("type") or account_id or a["from_account_id"] or a["to_account_id"]:
        if tid and not (account_id or a["from_account_id"] or a["to_account_id"]):
            account_id = fields.get("accountId") or fields.get("fromAccountId") or fields.get("toAccountId")
        place_accounts(fields, ttype, account_id, a["from_account_id"], a["to_account_id"])
    for field, form_field in (("description", "description"), ("amount", "amount"), ("memo", "memo"),
                              ("url", "url"), ("tags", "tagNames")):
        if field in wanted:
            fields[form_field] = wanted[field]
    if "status" in wanted:
        fields["status"] = STATUS_CODES[wanted["status"]]
    # Always send the full date: the form shows this year's dates without a year
    fields["date"] = web_date(wanted.get("date") or (before.get("date") if tid else datetime.date.today().isoformat()))

    changed = list(wanted) + [k for k in ACCOUNT_ARGS if a[k]]
    audit.write([tid] if tid else [], changed, before=snapshot(before, old_url) if tid else None,
                action="edit" if tid else "create", source="website")
    look = f"Look for transaction {tid} in Buxfer first." if tid else how_to_find(query, wanted["description"])
    try:
        await apix.post_form(action, token, fields)
    except apix.UnsureError as e:
        raise apix.BuxferError(f"{e} {look}") from None
    try:
        return await read_saved(tid, wanted, *((before,) if tid else (None, query, existing, queries)))
    except Exception as e:  # whatever went wrong, it's saved: never a failure, nor a public-API fallback
        return writes.unchecked(e, look) + date_note(wanted.get("date"))

def how_to_find(query, description):
    """How to look for a new transaction that couldn't be checked. Listing its date alone isn't enough: Buxfer
    leaves future dates out, so it would look unsaved."""
    return (f"Look for it first, with list_transactions (keywords '{description[:200]}', start_date and end_date "
            f"{query['startDate']}). Give the keywords: a list by date alone leaves out future transactions.")

def new_queries(query, description):
    """The two lists a new transaction can be in. Buxfer leaves future dates out of a list by date, but not
    out of a keyword search. Any word may match, as find_new compares the whole description; the start of a
    long one will do, and keeps the address short."""
    return query, {**query, "keywords": description[:200], "keywords-matchType": "contains_text"}

async def find_new(queries, existing, wanted, date):
    """The transactions like the one saved that weren't there before. Looks again for a few seconds, as
    Buxfer's keyword search lags behind a save. Only reads: the save is never sent again.

    The amount and date must match too: because of the lag, one saved elsewhere just before (the web app,
    another copy of this server) can turn up now with the same description."""
    asked = {"description": wanted["description"], "amount": wanted["amount"], "date": date}
    for wait in writes.FIND_WAITS:
        await asyncio.sleep(wait)
        for q in queries:
            found, _ = await apix.fetch_transactions(q, 200)
            new = [t for t in found if t.get("id") not in existing and not compare(asked, readback(t, None))]
            if new:
                return new
            await asyncio.sleep(apix.PAGE_DELAY)
    return []

async def read_saved(tid, wanted, before, query=None, existing=(), queries=()):
    """Read a saved transaction back, and say what was saved and what didn't save as asked."""
    if tid:
        after = await apix.fetch_transaction(tid)
        heading = "✅ Transaction updated (website)"
        status_line = f"Status: {before.get('status')} → {after.get('status')}"
    else:
        new = await find_new(queries, existing, wanted, query["startDate"])
        if len(new) != 1:
            audit.done(matches=False)
            return ("⚠️ Buxfer accepted the new transaction, but it couldn't be found to check it "
                    f"({len(new)} matches). Don't save it again. {how_to_find(query, wanted['description'])}")
        after = await apix.fetch_transaction(new[0]["id"])
        heading = "✅ Transaction added (website)"
        status_line = ""
    url = await writes.read_url(after.get("id")) if ("url" in wanted or not tid) else None
    got = readback(after, url)
    diffs = compare(wanted, got)
    audit.done([after.get("id")], after=snapshot(after, url), matches=not diffs)
    text = f"{heading}\n\n{format_transaction(web_txn(after), after)}"
    if status_line:
        text += f"\n  {status_line}"
    if url:
        text += f"\n  URL: {url}"
    if diffs:
        text += "\n\n" + "\n".join(diffs)
    return text + date_note(wanted.get("date"))

@tool(name="save_transaction", title="Add or edit a transaction", annotations=WRITE)
async def save_transaction(transaction_id: str = "", description: str = "", amount: str = "", account_id: str = "", account_name: str = "", date: str = "", tags: str = "", transaction_type: str = "", status: str = "", memo: str = "", url: str = "", from_account_id: str = "", to_account_id: str = "") -> str:
    """Create or change a Buxfer transaction; transaction_id decides. With transaction_id, only the fields you pass change (account_name isn't accepted there; use account_id). Without it, a new transaction is made: description, amount (more than 0) and account_id or account_name are required; transaction_type is expense (default), income, refund or transfer; status is cleared (default), pending or reconciled. tags: comma-separated full names of existing tags (e.g. 'Home / Repairs'). memo (up to 1,000 characters) and url hold notes and links. Date is YYYY-MM-DD. For a transfer pass from_account_id and/or to_account_id. The answer shows the saved transaction as Buxfer reads it back, the status before and after, and any field that didn't save as asked. Only works when the server's config allows writes to that account."""
    logger.info("Saving a transaction")
    a = dict(transaction_id=transaction_id, description=description, amount=amount, account_id=account_id,
             account_name=account_name, date=date, tags=tags, transaction_type=transaction_type,
             status=status, memo=memo, url=url, from_account_id=from_account_id, to_account_id=to_account_id)
    try:
        if credentials.get_session():
            try:
                async with SAVING:
                    return with_source(await website_set_transaction(a), "website")
            except apix.SessionError as e:
                if not credentials.get_token():
                    return f"🔒 {e}"
                note = FALLBACK_NOTE
        elif credentials.get_token():
            note = ""
        else:
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        # Public API fallback: fewer fields
        if memo or url or status.lower() == "reconciled":
            return f"🔒 memo, url and reconciled status need Buxfer's website. {apix.SIGN_IN_MESSAGE}"
        if date:
            web_date(date)
        accounts = {x for x in (account_id, from_account_id, to_account_id) if x}
        if transaction_id:
            accounts |= {"unknown"}  # the public API can't say which account it's in
        await check_policy(accounts, public=True)
        if account_name and not write_policy.is_allowed("", account_name):
            raise write_policy.PolicyError(
                f"Writes to account '{account_name}' aren't allowed: not in BUXFER_WRITE_ACCOUNTS ({write_policy.HOW_TO}).")
        changed = [{"transaction_type": "type"}.get(k, k) for k, v in a.items() if v and k != "transaction_id"]
        audit.write([transaction_id] if transaction_id else [], changed, source="public API",
                    action="edit" if transaction_id else "create")
        text = await public_api.public_set_transaction(
            transaction_id, description, amount, account_id, account_name, date, tags, transaction_type,
            status, from_account_id, to_account_id)
        if not text.startswith(FAILED):
            text += date_note(date)
        return with_source(with_note(note, text), "public API")
    except write_policy.PolicyError as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error setting transaction: {e}")
        return f"❌ Error: {str(e)}"
