"""Transactions: list_transactions, count_transactions and save_transaction."""
import asyncio
import calendar
import datetime

from .. import apix, audit, credentials, inputs, listing, public_api, transfers, write_policy, writes
from ..app import FAILED, READ_ONLY, WRITE, logger, tool
from ..formatting import Problem, answer, explain, failure, filters_line, ident, quote, word
from ..inputs import joined, number_text
from ..public_api import format_transaction
from ..website import AMOUNT_MATCHES, FALLBACK_NOTE, MATCH_TYPES, find_by_name, web_txn, website_or_public, with_note, with_source
from ..writes import MEMO_MAX, STATUS_CODES, check_amount, check_policy, check_tags, check_transactions, compare, date_note, diffs_note, parse_ids, readback, snapshot, web_date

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
    raise Problem(f"Couldn't read month {quote(text)}: use e.g. 'jan 2024' or '2024-01'")

def period(f):
    """(first day, last day) asked for, each "" when open. ValueError if the month can't be read."""
    if f["month"] and not (f["start_date"] or f["end_date"]):
        return month_range(f["month"])
    return f["start_date"], f["end_date"]

FUTURE_NOTE = ("ℹ️ Buxfer leaves transactions dated after today out unless you search by keyword, so some may be missing here. "
               "To find them, give a word from the description or memo as `keywords` (needs sign_in).")

def future_note(f):
    """FUTURE_NOTE, unless the filters f have keywords or end today or earlier."""
    if f["keywords"]:
        return ""
    try:
        _, end = period(f)
        if end and datetime.datetime.strptime(end.strip(), "%Y-%m-%d").date() <= datetime.date.today():
            return ""
    except ValueError:
        pass  # a date we can't read may be a future one
    return FUTURE_NOTE

def bad_keywords(f):
    """Why the keywords can't be searched for, or "". Buxfer finds nothing at all for a lone *, without an error, which
    would look as if there were no such transactions. A phrase or exact search can look for the symbol itself."""
    words = f["keywords"]
    literal = MATCH_TYPES.get((f["match_type"] or "any").lower()) in ("phrase", "exact_match")
    if not words or words.strip("* ") or (literal and words.strip()):
        return ""
    return "❌ Error: `*` alone finds nothing in Buxfer: give a word from the description or memo"

async def web_params(f):
    """Website filter parameters for the filters f (list_transactions' arguments, by name): (params, type_filter). ValueError if invalid."""
    params = {}
    if f["account_id"]:
        params["accountId"] = f["account_id"]
    elif f["account_name"]:
        params["accountId"] = find_by_name(await apix.fetch_items("accounts"), f["account_name"], "account")
    if f["untagged"]:
        if f["tag_name"]:
            raise Problem("Use tag_name or untagged, not both")
        params["tagId"] = 0
    elif f["tag_name"]:
        params["tagId"] = find_by_name(await apix.fetch_items("tags"), f["tag_name"], "tag", ("name", "relativeName"))
    start, end = period(f)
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
            raise Problem(f"match_type must be one of {', '.join(sorted(set(MATCH_TYPES)))}")
        params["keywords"] = f["keywords"]
        params["keywords-matchType"] = match
    if f["amount"]:
        match = AMOUNT_MATCHES.get((f["amount_match"] or "=").lower())
        if not match:
            raise Problem("amount_match must be one of =, >, >=, <, <=")
        params["amount"] = f["amount"]
        params["amount-matchType"] = match
    return params, type_filter

async def web_transactions(f, start, limit, raw, include_forecast, notes):
    """Website listing for the filters f."""
    params, type_filter = await web_params(f)

    async def fetch(position):
        return await apix.fetch_page(params, position)

    def keep(t):
        return ((include_forecast or not t.get("isForecastTransaction"))
                and (not type_filter or str(t.get("transactionType", "")).lower() == type_filter))

    used = {**params, **({"type": type_filter} if type_filter else {})}
    return await listing.transactions(fetch, start, limit, keep, lambda t: (web_txn(t), t), used, raw, notes)

STATUSES = ("pending", "cleared", "reconciled")

async def web_counts(f, by_account=False):
    """Counts by status (and by account when asked), from the totals on Buxfer's list pages."""
    params, type_filter = await web_params(f)
    if type_filter:
        raise Problem(f"Buxfer can't count by type {quote(type_filter)} (only expense, income, transfer, refund)")
    statuses = [params["status"]] if params.get("status") else list(STATUSES)
    base = {k: v for k, v in params.items() if k != "status"}
    totals = {}
    for st in statuses:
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
                count = await apix.fetch_total({**base, "accountId": aid, "status": st})
                if count:
                    rows.setdefault(str(names.get(aid) or aid), {})[st] = count
    head = "📊 **Buxfer Transaction Counts**"
    if params:
        head += f"\n\n{filters_line(params)}"
    table = ["| Account | " + " | ".join(st.title() if st in STATUSES else quote(st) for st in statuses) + " | Total |",
             "|---" * (len(statuses) + 2) + "|"]
    for name in sorted(rows, key=str.lower):
        row = rows[name]
        table.append(f"| {quote(name)} | " + " | ".join(f"{row.get(st, 0):,}" for st in statuses)
                     + f" | {sum(row.values()):,} |")
    table.append("| **All** | " + " | ".join(f"{totals[st]:,}" for st in statuses) + f" | {sum(totals.values()):,} |")
    if rows:
        return answer(head, table, "A transfer between two accounts counts under each account, but once in All.",
                      future_note(f))
    # Without names, the table holds only our own words and counts
    return answer(head + "\n\n" + "\n".join(table), (), "" if by_account else "Add by_account=true for a row per account.",
                  future_note(f))

WEB_ONLY_FILTERS = ("keywords", "amount", "include_forecast")

@tool(name="list_transactions", title="Find transactions", annotations=READ_ONLY, removed={
    "summary": "is now the tool count_transactions",
    "by_account": "is now an argument of the tool count_transactions",
    "details": "is gone: the website's answers always have the memo, currency, split and attachment flags",
    "page": "is now `start`, the first record wanted (each answer gives the next one)"})
async def list_transactions(account_id: str = "", account_name: str = "", tag_name: str = "", start_date: str = "", end_date: str = "", month: str = "", status: inputs.Status = "", transaction_type: inputs.ListType = "", untagged: bool = False, keywords: str = "", match_type: inputs.TextMatch = "", amount: inputs.OptionalNumber = None, amount_match: inputs.AmountMatch = "", include_forecast: bool = False, limit: inputs.whole(DEFAULT_LIMIT) = DEFAULT_LIMIT, start: int = 1, raw: bool = False) -> str:
    """Find Buxfer transactions, one per line. Filters: account_id or account_name; tag_name (full name, e.g. 'Home / Repairs') or untagged=true; start_date and end_date (YYYY-MM-DD) or month (e.g. 'jan 2024'); status (cleared/pending/reconciled); transaction_type (expense/income/transfer/refund/...); keywords, searched in description and memo, with match_type any (default; any word), phrase, exact, starts_with or wildcard (* ends a word; alone it finds nothing); amount with amount_match =, >, >=, < or <= (on the absolute amount). Looks through up to limit transactions (default 50, max 500), fewer when the answer is full; when there may be more, it gives the start to ask for next (begin again at 1 if the answer's source changes). Buxfer's forecast (future repeats within 30 days) is left out unless include_forecast=true. Buxfer leaves saved transactions with a future date out, whatever the dates asked for: only keywords find them. raw=true returns Buxfer's JSON, which keeps a memo's line breaks. To count, use count_transactions. Uses the Buxfer website session (sign_in); without one, falls back to the public API, which has no keyword, amount or forecast options and no memo."""
    logger.info("Fetching transactions")
    f = dict(account_id=account_id, account_name=account_name, tag_name=tag_name, start_date=start_date,
             end_date=end_date, month=month, status=status, transaction_type=transaction_type,
             untagged=untagged, keywords=keywords, match_type=match_type, amount=number_text(amount),
             amount_match=amount_match)
    most = min(MAX_LIMIT, max(1, limit))
    if start < 1:
        return listing.BAD_START
    if "," in account_id:
        return "❌ Error: account_id takes one account when listing (count_transactions takes several)"
    if bad_keywords(f):
        return bad_keywords(f)
    notes = [future_note(f)]

    async def website():
        return await web_transactions(f, start, most, raw, include_forecast, notes)

    async def public():
        used = [k for k in WEB_ONLY_FILTERS if {**f, "include_forecast": include_forecast}[k]]
        if used:
            return f"🔒 {', '.join(used)} need Buxfer's website. {apix.SIGN_IN_MESSAGE}"
        return await public_api.public_tx_transactions(account_id, account_name, tag_name, start_date, end_date, month,
                                                       status, transaction_type, untagged, start, most, raw, notes)

    return await website_or_public(website, public, start)

@tool(name="count_transactions", title="Count transactions", annotations=READ_ONLY)
async def count_transactions(account_id: inputs.Names = [], account_name: str = "", tag_name: str = "", start_date: str = "", end_date: str = "", month: str = "", status: inputs.Status = "", transaction_type: inputs.CountType = "", untagged: bool = False, keywords: str = "", match_type: inputs.TextMatch = "", amount: inputs.OptionalNumber = None, amount_match: inputs.AmountMatch = "", by_account: bool = False) -> str:
    """Count Buxfer transactions by status (pending, cleared, reconciled), e.g. how many need reconciling. Takes the filters of list_transactions, in the same form, except that account_id is a list and may hold several ids, and transaction_type only expense, income, transfer or refund. by_account=true adds a row per account; it is slower, with up to three more requests for each account. The forecast isn't counted. Needs the Buxfer website session (sign_in)."""
    logger.info("Counting transactions")
    f = dict(account_id=joined(account_id), account_name=account_name, tag_name=tag_name, start_date=start_date,
             end_date=end_date, month=month, status=status, transaction_type=transaction_type,
             untagged=untagged, keywords=keywords, match_type=match_type, amount=number_text(amount),
             amount_match=amount_match)
    if bad_keywords(f):
        return bad_keywords(f)
    try:
        return with_source(await web_counts(f, by_account), "website")
    except apix.SessionError as e:
        return failure(e, "🔒")
    except Exception as e:
        logger.error(f"Error counting transactions: {type(e).__name__}")
        return failure(e)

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

def transfer_sides(t):
    """(from, to) ids of a website transaction: what it keeps as a transfer on a side that isn't passed. Taken from the
    record, whose accounts have passed the write limits, and never from the edit form, which may hold others."""
    kind = t.get("transactionType")
    if kind == "transfer":
        return transfers.side_id(t, "fromAccount"), transfers.side_id(t, "toAccount")
    account = transfers.side_id(t, "account")  # on the side the money goes
    return ("", account) if kind in ("income", "refund") else (account, "")

async def website_set_transaction(a, not_duplicates=()):
    """Create or change a transaction on the website. a: the tool's arguments. not_duplicates: ids that the caller
    has seen and says aren't copies of this transfer."""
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
            return answer("❌ Error: this server can't edit this type of transaction yet", [f"Type: {word(ttype)}"])
        if before.get("isSplit") or before.get("canEdit") is False:
            return "❌ Error: this transaction is split (or part of a split), which this server can't edit yet"
        if ttype == "transfer" and account_id:
            return ("❌ Error: account_id doesn't say which side of the transfer it is, so nothing was changed: use "
                    "from_account_id or to_account_id. The side you don't pass stays as it is")
        new_accounts = {x for x in (account_id, a["from_account_id"], a["to_account_id"]) if x}
        await check_transactions([before], new_accounts)
        if wanted.get("status") == "reconciled":
            write_policy.check_reconcile([before.get("status")])
        if not wanted and not new_accounts:
            return "❌ Error: Provide at least one field to change"
        token, action, fields = await apix.get_form("/transaction/edit", {"id": tid})
        if str(fields.get("parentTid")) != str(tid):
            raise apix.BuxferError("Buxfer's edit form is for a different transaction; nothing was changed")
        if "tags" in wanted:  # both sources, in case one stops giving the tags
            old_tags = [*(before.get("tagNames") or []), *fields.get("tagNames", "").split(",")]
            write_policy.check_transaction_tags([(old_tags, wanted["tags"].split(","))])
    else:
        ttype = wanted.get("type", "expense")
        if not wanted.get("description"):
            return "❌ Error: Description is required"
        if not wanted.get("amount"):
            return "❌ Error: Amount is required"
        if ttype == "transfer":
            if not (a["from_account_id"] or a["to_account_id"] or account_id):
                return "❌ Error: A transfer needs from_account_id and/or to_account_id"
            if account_id and a["from_account_id"]:
                return "❌ Error: Give a transfer's source once: as from_account_id, or as account_id or account_name"
        elif not account_id or a["from_account_id"] or a["to_account_id"]:
            return "❌ Error: Give account_id or account_name (from_account_id/to_account_id are only for transfers)"
        accounts = {x for x in (account_id, a["from_account_id"], a["to_account_id"]) if x}
        await check_policy(accounts)
        if wanted.get("status") == "reconciled":
            write_policy.check_reconcile()
        write_policy.check_transaction_tags([((), wanted.get("tags", "").split(","))])
        query = {"accountId": a["from_account_id"] or a["to_account_id"] or account_id,
                 "startDate": wanted.get("date") or datetime.date.today().isoformat()}
        query["endDate"] = query["startDate"]
        by_date, by_keyword = new_queries(query, wanted["description"])
        existing = {t.get("id") for t in (await apix.fetch_transactions(by_date, 200))[0]}
        queries = (by_date, by_keyword)
        try:
            existing |= {t.get("id") for t in (await apix.fetch_transactions(by_keyword, 200))[0]}
        except ValueError as e:
            text, rows = explain(e)
            if query["startDate"] > datetime.date.today().isoformat():
                raise apix.BuxferError(f"Buxfer couldn't search for this description, and a future transaction can't be "
                                       f"checked without that, so nothing was saved. Try again, or change the "
                                       f"description. ({text})", rows) from None
            queries = (by_date,)  # enough up to today
        token, action, fields = await apix.get_form(
            "/transaction/add", {"amountType": "paid", "accountId": query["accountId"]})

    missing = [f for f in FORM_FIELDS if f not in fields]
    if missing:
        raise apix.BuxferError(f"Buxfer's form is missing {', '.join(missing)}; nothing was changed")
    if "periodUnit" in fields:
        fields["periodUnit"] = "never"  # any other value makes a repeating transaction

    old_url, copies_note, accounts = fields["url"], "", kept_accounts(before) if tid else {}
    fields["transType"] = str(apix.TYPE_CODES[ttype])
    if wanted.get("type") or account_id or a["from_account_id"] or a["to_account_id"]:
        from_id, to_id = a["from_account_id"], a["to_account_id"]
        old_sides = transfer_sides(before) if tid else ("", "")
        if tid and ttype == "transfer":
            from_id, to_id = from_id or old_sides[0], to_id or old_sides[1]
        elif tid and not (account_id or from_id or to_id):
            source, target = old_sides  # from the record: the form can have 0 for an empty side
            account_id = (target or source) if ttype in ("income", "refund") else (source or target)
            if not account_id:
                raise apix.BuxferError("Buxfer doesn't say which account this transaction is in; nothing was changed")
        place_accounts(fields, ttype, account_id, from_id, to_id)
        accounts = {"from account": fields["fromAccountId"], "to account": fields["toAccountId"]} if ttype == "transfer" \
            else {"account": fields["accountId"]}
        if ttype == "transfer":
            sides = (fields["fromAccountId"], fields["toAccountId"])
            if sides[0] == sides[1]:
                return ("❌ Error: A transfer needs two different accounts, so nothing was saved"
                        + (". To turn it round, pass both from_account_id and to_account_id" if tid else ""))
            refusal, copies_note = await transfers.check_copies(
                tid, sides, old_sides, wanted.get("amount") or readback(before, None)["amount"],
                wanted.get("date") or (before["date"] if tid else datetime.date.today().isoformat()),
                wanted.get("description") or before.get("description") or "", not_duplicates)
            if refusal:
                return refusal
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
    look = f"Look for transaction {tid} in Buxfer first." if tid else how_to_find(query, wanted["description"], queries)
    try:
        await apix.post_form(action, token, fields)
    except apix.UnsureError as e:
        raise apix.BuxferError(f"{e} {look}", e.rows) from None
    try:
        return await read_saved(tid, wanted, accounts, *((before,) if tid else (None, query, existing, queries))) + copies_note
    except Exception as e:  # whatever went wrong, it's saved: never a failure, nor a public-API fallback
        return writes.unchecked(e, look) + date_note(wanted.get("date")) + copies_note

def how_to_find(query, description, queries):
    """How to look for a new transaction that couldn't be checked. Listing its date alone isn't enough: Buxfer
    leaves future dates out without keywords, so it would look unsaved. But when Buxfer couldn't search for the description (then
    queries has no such search, and the date isn't a future one), the date is the way."""
    if not any("keywords" in q for q in queries):
        return (f"Look for it first, with list_transactions (account_id {quote(query['accountId'])}, start_date and "
                f"end_date {query['startDate']}): Buxfer couldn't search for its description.")
    return (f"Look for it first, with list_transactions (keywords {quote(description[:200])}, start_date and end_date "
            f"{query['startDate']}). Give the keywords: without them, a list leaves out future transactions.")

def new_queries(query, description):
    """The two lists a new transaction can be in. Buxfer leaves future dates out of a list, but not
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
    return []

def kept_accounts(t):
    """A transaction's accounts as account_diffs takes them, for an edit that isn't meant to change them."""
    source, target = transfer_sides(t)
    return {"from account": source, "to account": target} if t.get("transactionType") == "transfer" else {"account": source or target}

def account_diffs(asked, t):
    """{field: line} for each account that didn't read back as posted. Buxfer can answer OK to an edit and still leave
    a transfer's new account out. asked: {field: account id, "" for an empty side}."""
    diffs = {}
    for field, want in asked.items():
        if field == "account":
            have = next((i for i in (transfers.side_id(t, k) for k in ("account", "fromAccount", "toAccount")) if i), "")
        else:
            have = transfers.side_id(t, "fromAccount" if field == "from account" else "toAccount")
        if have != str(want):
            diffs[field] = f"{field}: asked for {ident(want) if want else 'none'}, Buxfer has {ident(have) if have else 'none'}"
    return diffs

async def read_saved(tid, wanted, accounts, before, query=None, existing=(), queries=()):
    """Read a saved transaction back, and say what was saved and what didn't save as asked."""
    if tid:
        after = await apix.fetch_transaction(tid)
        heading = "✅ Transaction updated (website)"
        status_line = writes.status_change(before, after)
    else:
        new = await find_new(queries, existing, wanted, query["startDate"])
        if len(new) != 1:
            audit.done(matches=False)
            return ("⚠️ Buxfer accepted the new transaction, but it couldn't be found to check it "
                    f"({len(new)} matches). Don't save it again. {how_to_find(query, wanted['description'], queries)}")
        after = await apix.fetch_transaction(new[0]["id"])
        heading = "✅ Transaction added (website)"
        status_line = ""
    url = await writes.read_url(after.get("id")) if ("url" in wanted or not tid) else None
    got = readback(after, url)
    wrong_accounts = account_diffs(accounts, after)
    diffs = {**compare(wanted, got), **wrong_accounts}
    if wrong_accounts:  # a wrong balance, so not a ✅ with a warning further down
        heading = f"⚠️ Transaction {'updated' if tid else 'added'}, but not with the accounts asked for (website)"
    audit.done([after.get("id")], after=snapshot(after, url), matches=not diffs)
    rows = [format_transaction(web_txn(after), after)]
    if status_line:
        rows.append(f"  {status_line}")
    if url:
        rows.append(f"  URL: {quote(url)}")
    rows += [f"  ⚠️ {line}" for line in diffs.values()]
    left_out = transfers.LEFT_OUT if wrong_accounts and after.get("transactionType") == "transfer" else ""
    return answer(heading, rows, diffs_note(diffs), left_out, date_note(wanted.get("date")))

@tool(name="save_transaction", title="Add or edit a transaction", annotations=WRITE)
async def save_transaction(transaction_id: str = "", description: str = "", amount: inputs.OptionalNumber = None, account_id: str = "", account_name: str = "", date: str = "", tags: inputs.Names = [], transaction_type: inputs.SaveType = "", status: inputs.Status = "", memo: str = "", url: str = "", from_account_id: str = "", to_account_id: str = "", not_duplicates: inputs.Names = []) -> str:
    """Create or change a Buxfer transaction; transaction_id decides. With transaction_id, only the fields you pass change (account_name isn't accepted there; use account_id). Without it, a new transaction is made: description, amount (more than 0) and account_id or account_name are required; transaction_type is expense (default), income, refund or transfer; status is cleared (default), pending or reconciled. tags: a list of full names of existing tags (e.g. ['Home / Repairs']); it replaces the transaction's tags, and an empty list changes nothing. memo (up to 1,000 characters) and url hold notes and links. Date is YYYY-MM-DD. For a transfer pass from_account_id and/or to_account_id; when changing one, a side you leave out stays as it is, and account_id isn't accepted. Buxfer doesn't join the two sides of a transfer into one, so when a transfer gets an account that may already have its own copy, nothing is saved and the answer lists the likely copies and what to do: usually delete the extra one. not_duplicates (a list of their ids) is only for different transfers, and works for a new transfer; on a change, Buxfer itself can leave the account out. The answer shows the saved transaction as Buxfer reads it back, the status before if it changed, and any field that didn't save as asked. Only works when the server's config allows writes to that account, and any tags added or removed."""
    logger.info("Saving a transaction")
    amount, tags = number_text(amount), joined(tags)
    account_id, from_account_id, to_account_id = account_id.strip(), from_account_id.strip(), to_account_id.strip()
    a = dict(transaction_id=transaction_id, description=description, amount=amount, account_id=account_id,
             account_name=account_name, date=date, tags=tags, transaction_type=transaction_type,
             status=status, memo=memo, url=url, from_account_id=from_account_id, to_account_id=to_account_id)
    try:
        if credentials.get_session():
            try:
                async with writes.SAVING:
                    return with_source(await website_set_transaction(a, parse_ids(joined(not_duplicates))), "website")
            except apix.SessionError as e:
                if not credentials.get_token():
                    return failure(e, "🔒")
                note = FALLBACK_NOTE
        elif credentials.get_token():
            note = ""
        else:
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        # Public API fallback: fewer fields
        if status and status.lower() not in STATUS_CODES:  # or " reconciled" would get past the next check
            return "❌ Error: status must be cleared, pending or reconciled"
        if memo or url or status.lower() == "reconciled":
            return f"🔒 memo, url and reconciled status need Buxfer's website. {apix.SIGN_IN_MESSAGE}"
        if date:
            web_date(date)
        accounts = {x for x in (account_id, from_account_id, to_account_id) if x}
        if transaction_id:
            accounts |= {"unknown"}  # the public API can't say which account it's in
        if accounts:
            await check_policy(accounts, public=True)
        write_policy.check_on("transactions")  # with only account_name there's no id to check, just the name
        if account_name and not write_policy.is_allowed("", account_name):
            raise write_policy.PolicyError(
                f"Writes to account {quote(account_name)} aren't allowed: not in BUXFER_WRITE_ACCOUNTS ({write_policy.HOW_TO}).")
        if tags and transaction_id and write_policy.allowed_tags() is not None:
            raise write_policy.PolicyError(  # the public API can't say which tags this would replace
                "With BUXFER_WRITE_TAGS set, changing a transaction's tags needs Buxfer's website "
                f"({write_policy.HOW_TO}). {apix.SIGN_IN_MESSAGE}")
        write_policy.check_transaction_tags([((), tags.split(","))])
        changed = [{"transaction_type": "type"}.get(k, k) for k, v in a.items() if v and k != "transaction_id"]
        audit.write([transaction_id] if transaction_id else [], changed, source="public API",
                    action="edit" if transaction_id else "create")
        text = await public_api.public_set_transaction(
            transaction_id, description, amount, account_id, account_name, date, tags, transaction_type,
            status, from_account_id, to_account_id)
        if not text.startswith(FAILED):
            text += date_note(date)
            if (from_account_id or to_account_id) and (transaction_id or (to_account_id and (from_account_id or account_id))):
                text += transfers.UNCHECKED
        return with_source(with_note(note, text), "public API")
    except write_policy.PolicyError as e:
        return failure(e, "🔒")
    except (ValueError, apix.BuxferError) as e:
        return failure(e)
    except Exception as e:
        logger.error(f"Error setting transaction: {e}")
        return failure(e)
