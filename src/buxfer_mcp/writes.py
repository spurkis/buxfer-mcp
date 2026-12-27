"""Checks and helpers shared by the write tools: amounts, dates, tags, the write
policy, reading a write back, ids and confirmation dialogs."""
import asyncio
import contextvars
import datetime
import os

from mcp.types import ClientCapabilities, ElicitationCapability
from pydantic import BaseModel, Field

from . import apix, audit, pages, write_policy
from .app import logger
from .formatting import Problem, answer, explain_sent, ident, quote, quote_memo, word
from .website import signed_in

STATUS_CODES = {"cleared": "0", "pending": "1", "reconciled": "2"}
STATUS_NAMES = {v: k for k, v in STATUS_CODES.items()}
MEMO_MAX = 1000

# One save at a time, from its first read to its last. Buxfer's forms post every field, so of two saves at once the
# second would put back what the first changed; and each could find the other's new transaction, repeat or rule.
SAVING = asyncio.Lock()
MAX_QUEUE = 60  # seconds a save waits behind others. An app may stop waiting and send it again, so it mustn't run much later

class Turn:
    """One tool call's hold on SAVING. It can let go while a person answers a dialog, and take it again."""
    last = None  # the call that took it last

    def __init__(self):
        self.lock = None

    async def take(self):
        """Wait for the lock. Returns whether another call has had it since this one did. Raises
        Problem when that takes too long."""
        lock = SAVING
        try:
            async with asyncio.timeout(MAX_QUEUE):
                await lock.acquire()
        except TimeoutError:
            raise Problem("Another change to Buxfer is still running, so this one wasn't started and nothing was saved. "
                          "Wait a minute before trying again") from None
        self.lock, others, Turn.last = lock, Turn.last is not self, self
        return others

    def let_go(self):
        lock, self.lock = self.lock, None
        if lock:  # not when the call was cancelled while it waited: another one has the lock then
            lock.release()

_turn = contextvars.ContextVar("buxfer_saving_turn", default=None)

async def save(work, doing, nothing=""):
    """Run a tool's write: signed in, one at a time, and with what goes wrong turned into an answer (website.signed_in).
    Every write tool goes through here. work reads, checks and writes; the lock isn't re-entrant, so it can't call save."""
    async def alone():
        turn = Turn()
        await turn.take()
        token = _turn.set(turn)
        try:
            return await work()
        finally:
            _turn.reset(token)
            turn.let_go()
    return await signed_in(alone, doing, nothing)

def web_date(iso):
    """YYYY-MM-DD -> the form's '15 Jun 2025'; ValueError outside 1980-2999 (Buxfer drops or refuses those)."""
    try:
        d = datetime.datetime.strptime(iso.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise Problem("A date isn't a real one written as YYYY-MM-DD", [f"Date: {quote(iso)}"]) from None
    if not 1980 <= d.year <= 2999:
        raise Problem(f"Date {d} is outside what Buxfer keeps (1980 to 2999)")
    return d.strftime("%d %b %Y")

FAR_AHEAD = 30  # days: a later date is more likely a mistake, so a write says so

def date_note(iso):
    """A line to add to a write's answer when its date is far ahead."""
    if not iso:
        return ""
    day = datetime.datetime.strptime(iso.strip(), "%Y-%m-%d").date()
    if (day - datetime.date.today()).days <= FAR_AHEAD:
        return ""
    return (f"\n\n⚠️ {day} is more than {FAR_AHEAD} days ahead: check the date is right. Buxfer leaves future dates out "
            "of lists, so search for it with keywords (list_transactions).")

def check_amount(amount):
    try:
        value = float(str(amount).replace(",", ""))
    except ValueError:
        raise Problem(f"Amount {quote(amount)} isn't a number") from None
    rounded = f"{value:.2f}"
    if not float(rounded) > 0:
        raise Problem("Amount must be more than 0, and at least 0.01 (the type sets the direction)")
    return rounded

async def check_tags(tags):
    """Comma-separated full tag names -> the same, after checking every tag exists (no accidental new tags)."""
    names = [t.strip() for t in tags.split(",") if t.strip()]
    if not names:
        return ""
    known = {t.get("name", "").lower(): t.get("name") for t in await apix.fetch_items("tags")}
    missing = [n for n in names if n.lower() not in known]
    if missing:
        raise Problem(f"No tag named {', '.join(quote(m) for m in missing)} (see list_tags; give full names such as 'Parent / Child')")
    return ",".join(known[n.lower()] for n in names)

async def check_policy(ids, kind="transactions"):
    """write_policy.check with account names looked up, when the policy names accounts."""
    names = {}
    if write_policy.needs_names():
        names = {str(i.get("id")): i.get("name") for i in await apix.fetch_items("accounts")}
    write_policy.check({str(i): names.get(str(i)) for i in ids}, kind)

async def check_transactions(found, new_accounts=()):
    """The account limit for transactions that are in Buxfer, as they are now. new_accounts: ids a change would put them
    in. With accounts limited, each one's own accounts must be readable: one that can't be checked is refused."""
    write_policy.check_on("transactions")
    unread = [] if write_policy.all_accounts_allowed() else [t for t in found if not accounts_known(t)]
    if unread:
        raise write_policy.PolicyError(
            "Buxfer doesn't say which account this is in, so it can't be checked against BUXFER_WRITE_ACCOUNTS "
            f"({write_policy.HOW_TO}). Nothing was changed.",
            [f"Transaction {ident(t.get('id'))}: {quote(t.get('description'))}" for t in unread])
    await check_policy(set(new_accounts).union(*map(txn_accounts, found)))

async def is_deleted(tid):
    """Whether Buxfer says the transaction is deleted: only its edit form does, as the record is still there. Any other
    error is raised."""
    try:
        await apix.get_form("/transaction/edit", {"id": tid})
    except apix.BuxferError as e:
        if "deleted" in e.says.lower():
            return True
        raise
    return False

async def why_locked(t):
    """Why this transaction, as read, can't be changed or deleted, or "" when it can."""
    piece = "part of a split (remove it with unsplit_transaction first)"
    if t.get("isSplit"):
        return piece
    if t.get("canEdit") is not False:
        return ""
    try:
        if await is_deleted(str(t.get("id"))):
            return "already deleted (the person can restore it in Buxfer within 45 days)"
    except apix.BuxferError:
        pass  # it's locked either way, so go by the record
    if t.get("canSplit") is True:  # a piece of a split has it false
        return "Buxfer doesn't let it be changed, and doesn't say why"
    return piece

DELETES_BUDGET = "Deleting a tag deletes its budget too"
RENAMES_BUDGET = "Renaming a tag renames it on its budget too"

async def check_tag_budgets(tags, why=DELETES_BUDGET):
    """Before tags are deleted or renamed, which reaches their budgets too: with accounts limited, every budget entry must
    name an allowed account."""
    if write_policy.all_accounts_allowed():
        return
    listed = {str(b.get("id")) for b in (await apix.fetch_budgets())[0]}
    names = {str(a.get("id")): a.get("name") for a in await apix.fetch_items("accounts")} if write_policy.needs_names() else {}
    for tag in tags:
        row = [f"Tag: {quote(tag.get('name'))}"]
        entries = await pages.budgets.fetch_budget_entries(tag.get("id"))
        if entries is None:  # a general error, so two more signs must agree that there's no budget
            if str(tag.get("id")) in listed or not await pages.budgets.offers_new_budget(tag.get("name")):
                raise Problem(f"{why}, and Buxfer's pages don't agree on whether this tag has one.", row)
            continue
        for entry in entries:
            account = (await pages.budgets.fetch_budget_details(entry, tag.get("id")))["account_id"]
            if account == "0":
                raise write_policy.PolicyError(
                    f"{why}. This tag's budget names no account, so it's for all accounts, "
                    f"and BUXFER_WRITE_ACCOUNTS allows only some ({write_policy.HOW_TO}). Nothing was changed.", row)
            try:
                write_policy.check({account: names.get(account)}, "tags")
            except write_policy.PolicyError as e:
                raise write_policy.PolicyError(f"{why}, and nothing was changed. {e}",
                                               [*row, *e.rows]) from None

SIDES = ("account", "fromAccount", "toAccount")

def side_ids(r, side):
    """The account ids a repeat or transaction has on one side, from the account itself and the id beside it."""
    account = r.get(side)
    found = (account.get("id") if isinstance(account, dict) else None, r.get(f"{side}Id"))
    return {str(i) for i in found if i not in (None, "", 0, "0")}

def txn_accounts(t):
    """Account ids a website transaction touches."""
    return set().union(*(side_ids(t, side) for side in SIDES))

def accounts_known(t):
    """Whether a website transaction says which accounts it touches: at least one, and an id for each side it has. The
    empty side of a transfer may be left out, or be an account of id 0 without a name or named "None"."""
    def unread(side):
        account = t.get(side)
        empty = not account or (isinstance(account, dict) and str(account.get("id")) == "0"
                                and account.get("name") in (None, "", "None"))
        return not empty and not side_ids(t, side)
    return bool(txn_accounts(t)) and not any(map(unread, SIDES))

# quote() can make two different texts look the same
HIDDEN_DIFFERENCE = "they differ only in line breaks, tabs, invisible characters or a part that was cut off"

def compare(wanted, got):
    """{field: line} for each requested field that didn't read back as asked. The lines go in the block."""
    diffs = {}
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
            have = ", ".join(map(str, have)) if isinstance(have, list) else "" if have is None else have
            show = quote_memo if field == "memo" else quote
            diffs[field] = (f"{field}: asked for {show(want)}, Buxfer has {show(have)}"
                            + (f" ({HIDDEN_DIFFERENCE})" if quote(want) == quote(have) else ""))
    return diffs

def diffs_note(fields):
    """Our warning about fields that didn't read back as asked; the values are in the block."""
    return f"⚠️ Not saved as asked: {', '.join(fields)}. The data above has what was asked for and what Buxfer has." if fields else ""

def status_change(before, after):
    """'Status: old → new' when a write changed a transaction's status, asked for or not; "" when it didn't."""
    old, new = word(before.get("status")), word(after.get("status"))
    return f"Status: {old} → {new}" if old != new else ""

def readback(t, url):
    """The fields we compare, from a website transaction (and its edit form's url)."""
    return {"description": t.get("description"), "amount": abs(float(t.get("totalAmount", t.get("amount", 0)) or 0)),
            "date": t.get("date"), "type": t.get("transactionType"), "status": t.get("status"),
            "memo": t.get("memo") or "", "url": url, "tags": t.get("tagNames") or []}

def snapshot(t, url=None):
    """A transaction's values for the audit log, by id (kept only with BUXFER_AUDIT_LOG_VALUES=on)."""
    values = readback(t, url)
    if url is None:  # not read: only the edit form has it
        del values["url"]
    return {str(t.get("id")): {**values, "accounts": sorted(str(i) for i in txn_accounts(t))}}

async def read_url(transaction_id):
    _, _, fields = await apix.get_form("/transaction/edit", {"id": transaction_id})
    return fields.get("url", "")

DELETE_MAX = BULK_MAX = 50     # per call
FIND_WAITS = (0, 1, 2, 4)  # seconds before each look for a new transaction: Buxfer's keyword search lags about 1 s

def ids_of(text, most):
    """parse_ids for a call that takes 1 to most ids."""
    ids = parse_ids(text)
    if not ids or most == 1 and len(ids) > 1:
        raise Problem("Give one transaction id" if most == 1 else "Give at least one transaction id")
    if len(ids) > most:
        raise Problem(f"At most {most} transactions per call")
    return ids

def parse_ids(text):
    ids = [i.strip() for i in str(text).split(",") if i.strip()]
    bad = [i for i in ids if not i.isdigit()]
    if bad:
        raise Problem(f"{quote(bad[0])} isn't a transaction id (a number from list_transactions)")
    return list(dict.fromkeys(ids))

class ConfirmGo(BaseModel):
    confirm: bool = Field(description="Go ahead? This can't be undone.")

BULK_WITHOUT_DIALOG = 5  # default for BUXFER_BULK_MAX_WITHOUT_DIALOG

def max_without_dialog():
    """How many items one call may change when the app can't show a confirmation dialog."""
    raw = os.environ.get("BUXFER_BULK_MAX_WITHOUT_DIALOG", "").strip()
    if not raw:
        return BULK_WITHOUT_DIALOG
    if not raw.isdecimal():
        logger.warning(f"BUXFER_BULK_MAX_WITHOUT_DIALOG isn't a whole number; using {BULK_WITHOUT_DIALOG}")
        return BULK_WITHOUT_DIALOG
    return int(raw)

async def confirm_items(ctx, heading, lines, schema=ConfirmGo):
    """Ask the person in the app's own dialog (MCP elicitation) before a bulk write. Returns (go_ahead, note, others):
    others is whether another save ran meanwhile, as they don't wait for the person. Without a dialog the app's tool approval is the only yes, so a larger bulk write is refused."""
    session = ctx.request_context.session if ctx else None
    if not session or not session.check_client_capability(ClientCapabilities(elicitation=ElicitationCapability())):
        most = max_without_dialog()
        if len(lines) > most:
            how = f"at most {most} items per call" if most > 1 else "one item per call"
            raise Problem(f"This app can't show a confirmation dialog (MCP elicitation), so the server takes {how} "
                          f"and this has {len(lines)}. Nothing was changed. Make several smaller calls, so the "
                          "person can approve each one (limit: BUXFER_BULK_MAX_WITHOUT_DIALOG).")
        return True, ("ℹ️ This app can't show a confirmation dialog (MCP elicitation), so this relied on "
                      "its tool approval alone.\n\n"), False
    turn = _turn.get()
    if turn:
        turn.let_go()
    result = await ctx.elicit(heading + "\n" + "\n".join(lines), schema)
    go = result.action == "accept" and result.data.confirm
    others = await turn.take() if go and turn else False
    return go, "", others

async def confirmed(ctx, read, line, question, done, schema=ConfirmGo):
    """Read and check the records of a bulk write and, when there are several, ask the person: (records, note, stop).
    When stop isn't empty, nothing may be written, and it's the tool's answer.
    read: coroutine function giving the records, checked, or the answer that refuses them. It runs again when another
    save ran during the dialog. line and question: a record's line, and the question about all of them. done: 'deleted'."""
    found = await read()
    if isinstance(found, str):
        return [], "", found
    if len(found) < 2:
        return found, "", ""
    asked = question(found), [line(r) for r in found]
    go, note, others = await confirm_items(ctx, *asked, schema)
    if not go:
        return [], "", f"🛑 Not confirmed, so nothing was {done}."
    if others:
        found = await read()
        if isinstance(found, str):
            return [], "", found
        if (question(found), [line(r) for r in found]) != asked:
            raise Problem("Another save changed some of these while the person was being asked, so they aren't as shown "
                          f"in the dialog any more. Nothing was {done}. Make the same call again, so the person sees them as they are now")
    return found, note, ""

def unchecked(error, look, rows=(), *notes):
    """The answer when Buxfer accepted a write but reading it back failed. A warning, not a failure:
    an agent that takes it for a failure would send the write again. rows: more lines for the block."""
    audit.done(matches=False)
    logger.warning(f"Read-back failed: {type(error).__name__}")
    text, own = explain_sent(error)
    return answer(f"⚠️ Buxfer accepted this, but it couldn't be checked: {text}\n\nDon't send it again. {look}",
                  [*own, *rows], *notes)

def stopped(total, line, error, deleted):
    """The answer when a bulk delete stops part-way. deleted: what was said of the ones already deleted."""
    count = len(deleted)
    text, own = explain_sent(error)
    left = total - count - 1
    return answer(f"❌ Stopped after deleting {count} of {total}: {text}",
                  ["Stopped at:", line, *own, *(["Already deleted:", *deleted] if deleted else [])],
                  f"{left} more {'was' if left == 1 else 'were'} not tried." if left else "")

def split_refs(text):
    return list(dict.fromkeys(r.strip() for r in str(text).split(",") if r.strip()))
