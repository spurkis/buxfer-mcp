"""Checks and helpers shared by the write tools: amounts, dates, tags, the write
policy, reading a write back, ids and confirmation dialogs."""
import datetime

from mcp.types import ClientCapabilities, ElicitationCapability
from pydantic import BaseModel, Field

from . import apix, public_api, write_policy

STATUS_CODES = {"cleared": "0", "pending": "1", "reconciled": "2"}
STATUS_NAMES = {v: k for k, v in STATUS_CODES.items()}
MEMO_MAX = 1000

def web_date(iso):
    """YYYY-MM-DD -> the form's '15 Jun 2025'; ValueError outside 1980-2999 (Buxfer drops or refuses those)."""
    d = datetime.datetime.strptime(iso.strip(), "%Y-%m-%d").date()
    if not 1980 <= d.year <= 2999:
        raise ValueError(f"Date {iso} is outside what Buxfer keeps (1980 to 2999)")
    return d.strftime("%d %b %Y")

def check_amount(amount):
    try:
        value = float(str(amount).replace(",", ""))
    except ValueError:
        raise ValueError(f"Amount '{amount}' isn't a number") from None
    if value <= 0:
        raise ValueError("Amount must be more than 0 (the type sets the direction)")
    return f"{value:.2f}"

async def check_tags(tags):
    """Comma-separated full tag names -> the same, after checking every tag exists (no accidental new tags)."""
    names = [t.strip() for t in tags.split(",") if t.strip()]
    if not names:
        return ""
    known = {t.get("name", "").lower(): t.get("name") for t in await apix.fetch_items("tags")}
    missing = [n for n in names if n.lower() not in known]
    if missing:
        raise ValueError(f"No tag named {', '.join(repr(m) for m in missing)} (see list_tags; give full names such as 'Parent / Child')")
    return ",".join(known[n.lower()] for n in names)

async def check_policy(ids, public=False, kind="transactions"):
    """write_policy.check with account names looked up, when the policy names accounts."""
    names = {}
    if write_policy.needs_names():
        if public:
            result = await public_api.make_buxfer_request("GET", "accounts")
            items = (result.get("response") or {}).get("accounts") or []
        else:
            items = await apix.fetch_items("accounts")
        names = {str(i.get("id")): i.get("name") for i in items}
    write_policy.check({str(i): names.get(str(i)) for i in ids}, kind)

def txn_accounts(t):
    """Account ids a website transaction touches."""
    ids = {(t.get(k) or {}).get("id") for k in ("account", "fromAccount", "toAccount")}
    return {i for i in ids if i}

def compare(wanted, got):
    """Lines for each requested field that didn't read back as asked."""
    diffs = []
    for field, want in wanted.items():
        have = got.get(field)
        if field == "amount":
            try:
                same = abs(float(have) - float(want)) < 0.005
            except (TypeError, ValueError):
                same = False
        elif field == "tags":
            same = sorted(x.lower() for x in have or []) == sorted(x.strip().lower() for x in want.split(",") if x.strip())
        else:
            same = str(have or "") == str(want or "")
        if not same:
            diffs.append(f"⚠️ {field}: asked for {want!r}, Buxfer has {have!r}")
    return diffs

def readback(t, url):
    """The fields we compare, from a website transaction (and its edit form's url)."""
    return {"description": t.get("description"), "amount": abs(float(t.get("totalAmount", t.get("amount", 0)) or 0)),
            "date": t.get("date"), "type": t.get("transactionType"), "status": t.get("status"),
            "memo": t.get("memo") or "", "url": url, "tags": t.get("tagNames") or []}

async def read_url(transaction_id):
    _, _, fields = await apix.get_form("/transaction/edit", {"id": transaction_id})
    return fields.get("url", "")

DELETE_MAX = BULK_MAX = 50     # per call
WRITE_DELAY = 1.0 / 2   # 0.5 s between write requests (2 a second, one at a time): a respectful Buxfer client

def parse_ids(text):
    ids = [i.strip() for i in str(text).split(",") if i.strip()]
    bad = [i for i in ids if not i.isdigit()]
    if bad:
        raise ValueError(f"'{bad[0]}' isn't a transaction id (a number from list_transactions)")
    return list(dict.fromkeys(ids))

class ConfirmGo(BaseModel):
    confirm: bool = Field(description="Go ahead? This can't be undone.")

async def confirm_items(ctx, heading, lines):
    """confirm_bulk for things other than transactions. Returns (go_ahead, note)."""
    session = ctx.request_context.session if ctx else None
    if not session or not session.check_client_capability(ClientCapabilities(elicitation=ElicitationCapability())):
        return True, ("ℹ️ This app can't show a confirmation dialog (MCP elicitation), so this relied on "
                      "its tool approval alone.\n\n")
    result = await ctx.elicit(heading + "\n" + "\n".join(lines), ConfirmGo)
    return result.action == "accept" and result.data.confirm, ""

def split_refs(text):
    return list(dict.fromkeys(r.strip() for r in str(text).split(",") if r.strip()))
