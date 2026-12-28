"""Write policy: hard limits on Buxfer writes, set in environment variables the model can't change.

BUXFER_WRITES says which kinds of write are on: `on`, `yes`, `true` or `all` for every kind, or a comma-separated
list of KINDS (e.g. `transactions, tags`). Unset, empty, `off`, `no` or `false`: none. BUXFER_WRITE_ACCOUNTS lists the
accounts writes may change, comma-separated: account ids, account names, or name patterns where
`*` matches any characters (e.g. `Loan *`). Names ignore case. Unset, or `all` or `*` by itself, allows every
account. BUXFER_WRITE_TAGS does the same for tags, and BUXFER_WRITE_REPEATS for repeating transactions (below). Set them in the `env` block of the Claude
config; changes apply after restarting Claude. BUXFER_ALLOW_RECONCILE and BUXFER_ALLOW_DELETE turn those
two off inside the kinds that are on (below). A limit that is there but empty, an unclear value or a
misspelled name stops every tool: see settings_problem.
"""
import contextlib
import contextvars
import os
import re

from .formatting import ident, quote

ALL = {"all", "*"}
YES, NO = {"yes", "true", "on"}, {"no", "false", "off"}
ON = YES | ALL
KINDS = ("transactions", "tags", "rules", "repeats", "budgets", "sync")
LIMITS = ("BUXFER_WRITE_ACCOUNTS", "BUXFER_WRITE_TAGS", "BUXFER_WRITE_REPEATS")
ALLOW_RECONCILE, ALLOW_DELETE = SWITCHES = ("BUXFER_ALLOW_RECONCILE", "BUXFER_ALLOW_DELETE")
SETTINGS = ("BUXFER_WRITES", *LIMITS, *SWITCHES)
PREFIXES = ("BUXFER_WRITE", "BUXFER_ALLOW")
KNOWN = (*SETTINGS, "BUXFER_BULK_MAX_WITHOUT_DIALOG", "BUXFER_AUDIT_LOG", "BUXFER_AUDIT_LOG_VALUES", "BUXFER_REQUEST_DELAY",
         "BUXFER_SESSION_COOKIE",
         "BUXFER_TOKEN")  # every setting of the server; BUXFER_TOKEN is no longer used, and main() and sign_in say so
TYPOS = 2  # letters added, left out or changed that still make a name a misspelled setting
HOW_TO = "see the README, 'Allow writes'"

# Whether a check has passed in this tool call: apix.py sends no write before that (must_have_checked)
_checked = contextvars.ContextVar("buxfer_write_checked", default=False)


@contextlib.contextmanager
def tool_call():
    """A check counts only for the tool call that made it."""
    token = _checked.set(False)
    try:
        yield
    finally:
        _checked.reset(token)


def must_have_checked():
    """Raise PolicyError if no check has passed in this tool call. It catches a tool that forgets the checks
    altogether; which accounts, tags and repeats to check is still up to each tool."""
    if not _checked.get():
        raise PolicyError("The server was about to change Buxfer without checking its write settings, so it stopped and "
                          "nothing was sent. This is a mistake in the server, not in the settings.")


def settings_problem():
    """What is wrong with the settings' names, the limits or the switches; "" when nothing is. A limit the server
    doesn't see allows everything, so a mistake here must stop the server rather than pass unnoticed. Names are
    checked that start with one of PREFIXES, or with BUXFER and are nearly a setting's. The text never shows a value."""
    problems, writes = [], False
    for name in sorted(os.environ):
        upper = name.strip().upper()
        if name in KNOWN or not upper.startswith("BUXFER"):
            continue
        meant = meant_setting(upper)
        about_writes = upper.startswith(PREFIXES) or meant in SETTINGS
        if not meant and not about_writes:
            continue
        hints = ([f"did you mean {meant}?"] if meant else []) + (
            [f"the write settings are {', '.join(SETTINGS)}"] if about_writes else [])
        problems.append(f"{quote(name)} isn't a setting ({'; '.join(hints)})")
        writes = writes or about_writes
    problems += [f"{name} is empty: list what writes may change, use `all`, or remove the setting to allow everything"
                 for name in LIMITS if name in os.environ and not os.environ[name].replace(",", " ").strip()]
    problems += [f"{name} has `all` or `*` beside other entries: use `all` by itself for everything, or remove it to allow "
                 "only the others" for name in LIMITS if len({_is_all(e) for e in _lower(name)}) == 2]
    problems += [f"{name} must be `yes` or `no` (true, on, false and off work too), or be removed, which means yes"
                 for name in SWITCHES if name in os.environ and _switch(name) not in YES | NO]
    if not problems:
        return ""
    return (f"The Buxfer server's settings have a mistake, so it does nothing until it's fixed: "
            f"{'; '.join(problems)}. The person has to correct the `env` block of the server's entry in the app's "
            f"config and restart the app ({HOW_TO})."
            + (" Correct a misspelled name rather than delete it: leaving out an account, tag or repeat "
               "limit allows every one of them, and leaving out a BUXFER_ALLOW setting allows what it's about." if writes else ""))


def meant_setting(name):
    """The setting that a name is at most TYPOS letters away from, or ""."""
    away, nearest = min((_distance(name, known), known) for known in KNOWN)
    return nearest if away <= TYPOS else ""


def _distance(a, b):
    """How many letters to add, leave out or change to make a into b."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row = row, [i]
        for j, y in enumerate(b, 1):
            row.append(min(last[j] + 1, row[-1] + 1, last[j - 1] + (x != y)))
    return row[-1]


def _lower(setting):
    """A list setting's entries, in lower case."""
    return {e.strip().lower() for e in os.environ.get(setting, "").split(",") if e.strip()}


def _is_all(entry):
    """Whether a limit's entry stands for everything: `all`, or nothing but `*`."""
    return entry.lower() in ALL or not entry.strip("*")


def _switch(name):
    return os.environ.get(name, "yes").strip().lower()


def writes_on(kind="transactions"):
    """Whether BUXFER_WRITES turns on this kind of write."""
    entries = _kinds()
    return not entries & NO and (bool(entries & ON) or kind in entries)


def _kinds():
    """The BUXFER_WRITES entries, in lower case."""
    return _lower("BUXFER_WRITES")


def check_on(kind="transactions"):
    problem = settings_problem()
    if problem:
        raise PolicyError(problem)
    entries = _kinds()
    unknown = sorted(entries - ON - NO - set(KINDS))
    if unknown:
        raise PolicyError(f"BUXFER_WRITES has {', '.join(repr(u) for u in unknown)}: use on, off or a list of "
                          f"{', '.join(KINDS)} ({HOW_TO}).")
    if entries & NO and entries - NO:
        raise PolicyError(f"BUXFER_WRITES says both no and something else, so no write is allowed: use on, off or a "
                          f"list of {', '.join(KINDS)} ({HOW_TO}).")
    if not writes_on(kind):
        raise PolicyError(f"Buxfer {kind} writes are off: BUXFER_WRITES isn't on and doesn't list {kind} ({HOW_TO}).")
    _checked.set(True)


class PolicyError(Exception):
    """A write the policy doesn't allow. rows: the names it's about, quoted (see formatting.explain)."""

    def __init__(self, text, rows=()):
        super().__init__(text)
        self.rows = list(rows)


def _entries(setting):
    """A limit's entries; None means everything."""
    entries = [e.strip() for e in os.environ.get(setting, "").split(",") if e.strip()]
    if all(map(_is_all, entries)):  # beside other entries it's a mistake: see settings_problem
        return None
    return entries


def allowed():
    """The BUXFER_WRITE_ACCOUNTS entries; None means every account."""
    return _entries("BUXFER_WRITE_ACCOUNTS")


def needs_names():
    """True when an entry is a name or pattern, so the caller must look up account names."""
    entries = allowed()
    return bool(entries) and any(not e.isdigit() for e in entries)


def _matches(entry, name):
    pattern = ".*".join(re.escape(part) for part in entry.lower().split("*"))
    return re.fullmatch(pattern, name.strip().lower()) is not None


def is_allowed(account_id, name=None, entries=None):
    entries = allowed() if entries is None else entries
    if entries is None:
        return True
    if str(account_id) in entries:
        return True
    return bool(name) and any(_matches(e, name) for e in entries if not e.isdigit())


def check(accounts, kind="transactions"):
    """Raise PolicyError unless this kind of write is on and every account is allowed.

    accounts: {account id: account name or None}, or a set of ids. With accounts limited, an empty id or 0 is refused,
    as it can't be checked; the caller must see to it that there is at least one.
    """
    check_on(kind)
    entries = allowed()
    if entries is None:
        return
    if not isinstance(accounts, dict):
        accounts = dict.fromkeys(accounts)
    if any(i in (None, "", 0, "0") for i in accounts):
        raise PolicyError(f"This names no account, so it can't be checked against BUXFER_WRITE_ACCOUNTS ({HOW_TO}). "
                          "Nothing was changed.")
    blocked = sorted((ident(i), str(n or "")) for i, n in accounts.items() if not is_allowed(i, n, entries))
    if blocked:
        raise PolicyError(
            f"Writes to account {', '.join(i for i, _ in blocked)} aren't allowed: not in BUXFER_WRITE_ACCOUNTS ({HOW_TO}).",
            [f"Account {i}: {quote(n)}" for i, n in blocked if n])


# --- tags: BUXFER_WRITE_TAGS ---
# Tags belong to no account, and deleting one strips it from every transaction and deletes its
# budgets, so tag writes (and budgets, rules that add tags, and the tags put on or taken off a
# transaction) have their own limit: full tag names or `*` patterns, comma-separated, matched like account names: the whole name, case ignored,
# `*` for any characters (`Test` is only that tag; `Test, Test / *` adds the tags under it).
# Unset, `all` or `*` allows every tag.

def allowed_tags():
    """The BUXFER_WRITE_TAGS entries; None means every tag."""
    return _entries("BUXFER_WRITE_TAGS")


def tag_allowed(name, entries=None):
    entries = allowed_tags() if entries is None else entries
    if entries is None:
        return True
    name = " / ".join(p.strip() for p in str(name).split("/")).lower()
    for e in entries:
        e = " / ".join(p.strip() for p in e.split("/")).lower()
        if _matches(e, name):
            return True
    return False


def check_tags(names, kind="tags"):
    """Raise PolicyError unless this kind of write is on and every tag name is allowed."""
    check_on(kind)
    entries = allowed_tags()
    if entries is None:
        return
    blocked = sorted({str(n) for n in names if n and not tag_allowed(n, entries)})
    if blocked:
        raise PolicyError(f"Writes to {'this tag' if len(blocked) == 1 else 'these tags'} aren't allowed: "
                          f"not in BUXFER_WRITE_TAGS ({HOW_TO}).", [f"Tag: {quote(b)}" for b in blocked])


def check_transaction_tags(changes):
    """Raise PolicyError if a transaction would gain or lose a tag that isn't allowed. A tag that stays as it
    is isn't a change, so other fields of a transaction with such a tag can still be edited.

    changes: [(tag names before, tag names after)], one pair per transaction or piece.
    """
    check_on("transactions")
    entries = allowed_tags()
    if entries is None:
        return
    rows = set()
    for before, after in changes:
        before, after = ({str(n).strip().lower(): str(n).strip() for n in names if str(n).strip()}
                         for names in (before, after))
        rows |= {f"Would add: {quote(n)}" for k, n in after.items() if k not in before and not tag_allowed(n, entries)}
        rows |= {f"Would remove: {quote(n)}" for k, n in before.items() if k not in after and not tag_allowed(n, entries)}
    if rows:
        raise PolicyError("Adding or removing these tags on a transaction isn't allowed: not in BUXFER_WRITE_TAGS "
                          f"({HOW_TO}). Nothing was changed. A tag outside the limit can stay on a transaction: "
                          "when replacing its tags, give that one again too.", sorted(rows))


# --- repeating transactions: BUXFER_WRITE_REPEATS ---
# Names, `*` patterns or ids, matched like accounts. An entry of digits only is an id, never a name. Names aren't
# unique, so a name allows every repeat that has it.

def check_repeat(repeat_id, names):
    """Raise PolicyError unless writes to repeats are on and this one is allowed: by its id, or by every name in
    names. repeat_id: "" for a new one."""
    check_on("repeats")
    entries = _entries("BUXFER_WRITE_REPEATS")
    if entries is None or (repeat_id and str(repeat_id) in entries):
        return
    names = list(names) or [""]
    if all(is_allowed("", n, entries) for n in names):
        return
    why = ""
    if not repeat_id and all(e.isdigit() for e in entries):
        why = " It lists only ids, and a new one has no id yet: a new one needs its name or a pattern there."
    raise PolicyError(f"Writes to this repeating transaction aren't allowed: not in BUXFER_WRITE_REPEATS ({HOW_TO})."
                      f"{why} Nothing was changed.",
                      [f"Repeat{' ' + ident(repeat_id) if repeat_id else ''}: {quote(n)}" for n in names])


def repeats_limited():
    """Whether any limit depends on what a repeat holds."""
    return any(_entries(name) is not None for name in LIMITS)


def all_accounts_allowed():
    return allowed() is None


# --- BUXFER_ALLOW_RECONCILE and BUXFER_ALLOW_DELETE ---
# Unset means yes. They only take away from what BUXFER_WRITES turns on. An unclear value never gets here:
# check_on refuses it (settings_problem).

def check_delete(kind="transactions"):
    """Raise PolicyError unless this kind of write is on and deletes are allowed. Call it before anything that
    removes a record from Buxfer, whatever the tool is called: a split's pieces are transactions too."""
    check_on(kind)
    if _switch(ALLOW_DELETE) in NO:
        raise PolicyError(f"Deleting anything in Buxfer is turned off: {ALLOW_DELETE} is no ({HOW_TO}). "
                          "Nothing was changed.")


def reconcile_allowed():
    return _switch(ALLOW_RECONCILE) not in NO


def check_reconcile(statuses=("",), kind="transactions"):
    """Raise PolicyError if a write would make something Reconciled and that isn't allowed. One that is Reconciled
    already may stay so. statuses: the status now of each transaction to be set to Reconciled."""
    check_on(kind)
    if not reconcile_allowed() and any(str(s or "").lower() != "reconciled" for s in statuses):
        raise PolicyError(f"Setting a status to Reconciled is turned off: {ALLOW_RECONCILE} is no ({HOW_TO}). "
                          "Nothing was changed. The person can reconcile in Buxfer.")
