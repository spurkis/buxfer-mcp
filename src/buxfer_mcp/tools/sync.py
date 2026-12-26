"""Syncing accounts with the banks: sync_accounts and check_sync. See docs/ADR/0006-sync-accounts.md."""
import asyncio
import math
import re
import time

from .. import apix, audit, credentials, pacing, write_policy, writes
from ..app import READ_ONLY, WRITE, logger, tool
from ..formatting import Problem, answer, explain, failure, ident, quote
from ..website import with_source

WAITS = (0, 2, 3, 5)   # seconds before each look for the new sync in the progress
UNRESOLVED = 600       # seconds that a start which hasn't shown blocks the next one

clock = time.monotonic  # tests replace it

# A start that was sent, until the progress shows its sync for certain: (when, the syncEventIds from before it), or
# None. The sync may only be slow to show, so another start could make it two.
_unresolved = None

LATER = "It takes minutes: use check_sync in a few minutes, not again and again."
STALLED = ("If the counts haven't moved for a long time, the person should look at the sync, or cancel it, in Buxfer: "
           "no other can start while it runs.")
BY_HAND = "The person has to sync these in Buxfer, where the bank may ask them to sign in. This server can't do it."


def counts(p):
    return (f"{p.syncing} syncing, {p.synced} synced and {p.failed} failed, of {p.total} accounts. "
            f"Transactions downloaded: {p.transactions}.")


def is_new(p, before):
    """Whether the progress shows for certain a sync that wasn't there before: running, or over with new event ids. One
    that is over may have no ids (seen live), and then it looks like the one before it."""
    return p.status == apix.SYNC_RUNNING or (p.status != apix.SYNC_INACTIVE and bool(p.events - before))


# --- sync_accounts ---

def syncable(accounts):
    """The accounts that Buxfer's Sync All covers. It takes no list, so they must be known for certain."""
    if any(not isinstance(a, dict) or not isinstance(a.get("canSync"), bool) for a in accounts):
        raise Problem("Buxfer didn't say plainly for every account whether it can sync, so what a sync would touch "
                      "isn't known. Nothing was started. The website may have changed")
    found = [a for a in accounts if a["canSync"]]
    if not found:
        raise Problem("No account in Buxfer can sync: none is linked to a bank. Nothing was started")
    return found


ALL_OR_NONE = "A sync covers every account that Buxfer can sync and can't leave any out, so nothing was started."


def check_limits(accounts):
    """Raise PolicyError unless every one of these accounts is allowed."""
    if not write_policy.all_accounts_allowed():
        unread = [a for a in accounts if not re.fullmatch(r"[1-9]\d{0,19}", str(a.get("id")), re.ASCII)]
        if unread:
            raise write_policy.PolicyError(
                f"The id of {len(unread)} of the accounts that can sync couldn't be read, so it can't be checked against "
                f"BUXFER_WRITE_ACCOUNTS ({write_policy.HOW_TO}). {ALL_OR_NONE}")
    try:
        write_policy.check({str(a.get("id")): a.get("name") for a in accounts}, "sync")
    except write_policy.PolicyError as e:
        text = str(e)
        outside = sum(not write_policy.is_allowed(a.get("id"), a.get("name")) for a in accounts)
        if outside and outside == len(e.rows):  # each is named in the rows; there can be many, so the text only counts them
            text = (f"{outside} of the {len(accounts)} accounts that Buxfer would sync aren't allowed: not in "
                    f"BUXFER_WRITE_ACCOUNTS ({write_policy.HOW_TO}).")
        raise write_policy.PolicyError(f"{text} {ALL_OR_NONE}", e.rows) from None


def check_total(p, accounts):
    """With accounts limited, Buxfer mustn't count more accounts than the ones that were checked."""
    if not write_policy.all_accounts_allowed() and p.total > len(accounts):
        raise write_policy.PolicyError(
            f"Buxfer counts {p.total} accounts to sync, but only {len(accounts)} could be found and checked against "
            f"BUXFER_WRITE_ACCOUNTS ({write_policy.HOW_TO}). {ALL_OR_NONE} The count may be left from an earlier sync, "
            "if an account was unlinked since: then a sync on Buxfer's website should clear it.")


def check_unresolved(p):
    """Raise Problem while an earlier start may still show."""
    global _unresolved
    if not _unresolved:
        return
    when, before = _unresolved
    left = UNRESOLVED - (clock() - when)
    if left <= 0 or is_new(p, before):
        _unresolved = None
        return
    raise Problem("A sync was asked for a few minutes ago, and Buxfer doesn't show for certain what became of it, so "
                  "another could make it two. Nothing was started. Use check_sync, or tell the person to look in Buxfer. "
                  f"A new one can be started in {math.ceil(left / 60)} min")


async def look(before):
    """Read the progress until the new sync shows or the looks run out: (progress or None, whether it shows, error)."""
    p = error = None
    for wait in WAITS:
        await asyncio.sleep(wait)
        try:
            p, error = await apix.fetch_sync_progress(), None
        except (apix.SessionError, pacing.BusyError) as e:
            return p, False, e
        except Exception as e:
            error = e
            continue
        if is_new(p, before):
            return p, True, None
    return p, False, error


async def start():
    global _unresolved
    accounts = syncable(await apix.fetch_items("accounts"))
    check_limits(accounts)
    p = await apix.fetch_sync_progress()
    check_unresolved(p)
    if p.status == apix.SYNC_RUNNING:
        return answer(f"ℹ️ A sync is running already, so nothing was started: {counts(p)}", (), LATER, STALLED)
    check_total(p, accounts)
    token = await apix.sync_token()

    # From here on, whatever way the call ends (cancelled too), the start counts as unresolved until it's shown to be
    # refused, unsent or running
    before = p.events
    _unresolved = (clock(), before)
    audit.write(accounts=len(accounts))
    trouble, rows, first, begun, replied = "", [], None, False, True
    try:
        first = await apix.start_sync(token)
        # None was running just before, so this is the new one
        begun = bool(first) and first.status == apix.SYNC_RUNNING
    except apix.UnsureError as e:
        trouble, rows = explain(e)
    except (apix.BuxferError, pacing.BusyError):  # refused, or never sent
        _unresolved = None
        raise
    if not trouble:
        try:
            replied = await apix.continue_sync(token)
        except Exception as e:  # the start was accepted, so this is never a plain failure
            text, rows = explain(e)
            trouble = f"Buxfer accepted the start, but its second step (continue) didn't go through clearly: {text}"

    p, shows, error = await look(before)
    certain = shows  # whether p is about the new sync
    if shows:
        _unresolved = None
    elif begun and not error and p.status in (apix.SYNC_COMPLETED, apix.SYNC_CANCELLED):
        shows = True  # begun by Buxfer's own reply, and none runs now. The block stays, in case the progress is late
    notes = []
    total = max(p.total if shows else 0, first.total if begun else 0)
    if not write_policy.all_accounts_allowed() and total > len(accounts):
        notes.append(f"⚠️ Buxfer counts {total} accounts in this sync, but only {len(accounts)} were checked against "
                     "BUXFER_WRITE_ACCOUNTS: one outside the limit may be included. Tell the person.")
    running = shows and p.status == apix.SYNC_RUNNING
    if shows and not running:
        end = "cancelled" if p.status == apix.SYNC_CANCELLED else "completed"
        over = (f"Buxfer shows a new sync that was {end}: {counts(p)}" if certain else
                f"Buxfer shows none running now. The last result it shows may still be from the sync before this one: "
                f"{end}, {counts(p)}")
    if shows and not trouble and not notes:
        audit.done()
        if not running:
            return answer(f"✅ The sync was started. {over}", (), "check_sync lists the accounts that need the person.")
        slow = "" if replied else ("Buxfer hasn't answered the second step yet. It was seen to do that while it syncs. "
                                   "check_sync shows whether the counts move.")
        return answer(f"✅ The sync has started: {counts(p)}", (), slow, LATER, STALLED)
    audit.done(matches=False)
    if shows:
        state = f"Buxfer shows a sync running: {counts(p)}" if running else over
    elif error:
        text, more = explain(error)
        rows = [*rows, *more]
        state = f"Buxfer's sync progress couldn't be read afterwards: {text}"
    else:
        state = "Buxfer's progress doesn't show a new sync yet."
    if not replied:
        state += " Its second step (continue) wasn't answered in time."
    head = ("The sync was started, but may not go on." if begun and trouble else
            "The sync may or may not have started." if trouble or not shows else "The sync has started.")
    return answer("⚠️ " + " ".join(t for t in (head, trouble, state) if t), rows, *notes,
                  f"Don't start it again. {LATER}", STALLED if running else "")


async def reading(work):
    """Run work signed in to the website, and turn what goes wrong into an answer."""
    try:
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await work(), "website")
    except (apix.SessionError, write_policy.PolicyError) as e:
        return failure(e, "🔒")
    except Exception as e:
        logger.error(f"Sync tool failed: {type(e).__name__}")
        return failure(e)


@tool(name="sync_accounts", title="Sync accounts", annotations=WRITE)
async def sync_accounts() -> str:
    """Start Buxfer's Sync All, which fetches new transactions from the banks for every linked account, real ones included; none can be left out. Call it only when the person asks for a sync, and only once: each sync signs in to their banks. It returns within a minute, while the sync takes minutes; use check_sync later for progress. It can't be undone, and Buxfer never matches the two sides of a transfer, so it can bring in duplicates. After a ⚠️ don't call it again. Needs `sync` in BUXFER_WRITES and, if BUXFER_WRITE_ACCOUNTS is set, every account that can sync in it."""
    async def work():
        async with writes.SAVING:
            return await start()
    try:
        write_policy.check_on("sync")
    except write_policy.PolicyError as e:
        return failure(e, "🔒")
    return await reading(work)


# --- check_sync ---

def last_day(account):
    """The day an account last synced. Buxfer gives a time without its zone, so the time is left out."""
    m = re.match(r"\d{4}-\d\d-\d\d(?=[T ]|$)", str(account.get("lastSynced") or ""), re.ASCII)
    return m[0] if m else ""


async def problem_rows(sync_status, expected, what, days):
    """(rows for the accounts with this result, a note when the list can't be relied on)."""
    try:
        found = await apix.fetch_sync_accounts(sync_status)
    except ValueError as e:
        text, rows = explain(e)
        return rows, f"⚠️ The list of accounts {what} couldn't be read, so some may be missing here: {text}"
    rows = [f"• {quote(name) if name else 'Unknown'} (ID {ident(i)}), last synced {days.get(i) or 'unknown'}: "
            f"{quote(error) if error else 'no error given'}" for i, (name, error) in found.items()]
    note = "" if len(found) == expected else (
        f"⚠️ Buxfer counts {expected} accounts {what}, but its list has {len(found)}. Tell the person to check in Buxfer.")
    return rows, note


HEADS = {apix.SYNC_INACTIVE: "ℹ️ No sync is running", apix.SYNC_RUNNING: "🔄 **A sync is running**",
         apix.SYNC_COMPLETED: "ℹ️ No sync is running. The last one completed",
         apix.SYNC_CANCELLED: "ℹ️ No sync is running. The last one was cancelled"}


async def progress():
    p = await apix.fetch_sync_progress()
    accounts = [a for a in await apix.fetch_items("accounts") if isinstance(a, dict)]
    days = {str(a.get("id")): last_day(a) for a in accounts}
    failed, failed_note = await problem_rows(apix.SYNC_FAILED, p.failed, "that failed", days)
    waiting, waiting_note = await problem_rows(apix.SYNC_NEEDS_ANSWER, p.needs_answer, "where the bank wants an answer", days)
    rows = (["Failed:", *failed] if failed else []) + (["The bank wants an answer:", *waiting] if waiting else [])
    running = p.status == apix.SYNC_RUNNING
    notes = [f"Latest day any account synced: {max(days.values(), default='') or 'unknown'}. Buxfer doesn't say when its last sync was."]
    if rows:
        notes.append(BY_HAND)
    elif not (failed_note or waiting_note):
        notes.append("No account needs the person" + (" so far." if running else "."))
    notes += [failed_note, waiting_note]
    if running:
        notes += [LATER, STALLED]
    else:
        notes.append("list_transactions shows what came in.")
        if _unresolved and clock() - _unresolved[0] < UNRESOLVED and not is_new(p, _unresolved[1]):
            notes.append("⚠️ A sync was asked for a few minutes ago, and Buxfer doesn't show for certain what became of it: "
                         "this may be the one before it.")
    return answer(f"{HEADS[p.status]}: {counts(p)}", rows, *notes)


@tool(name="check_sync", title="Check sync", annotations=READ_ONLY)
async def check_sync() -> str:
    """See whether a sync with the banks is running, how far it is or how the last one ended, and which accounts need the person to sync them in Buxfer, with Buxfer's error. It only reads and never starts a sync. A sync takes minutes, so leave a few minutes between calls."""
    return await reading(progress)
