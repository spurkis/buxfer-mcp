"""Write policy: hard limits on Buxfer writes, set in environment variables the model can't change.

BUXFER_WRITES says which kinds of write are on: `on` or `all` for every kind, or a comma-separated
list of KINDS (e.g. `transactions, tags`). Unset, empty or `off`: none. BUXFER_WRITE_ACCOUNTS lists the
accounts writes may change, comma-separated: account ids, account names, or name patterns where
`*` matches any characters (e.g. `Loan *`). Names ignore case. Unset, empty, `all` or `*` allows
every account. Set both in the `env` block of the Claude config; changes apply after restarting Claude.
"""
import os
import re

from .formatting import ident, quote

ALL = {"all", "*"}
ON = {"on", "all", "*"}
KINDS = ("transactions", "tags", "rules", "repeats", "budgets", "sync")


def writes_on(kind="transactions"):
    """Whether BUXFER_WRITES turns on this kind of write."""
    raw = os.environ.get("BUXFER_WRITES", "")
    entries = {e.strip().lower() for e in raw.split(",") if e.strip()}
    return bool(entries & ON) or kind in entries


def check_on(kind="transactions"):
    raw = os.environ.get("BUXFER_WRITES", "")
    unknown = sorted({e.strip().lower() for e in raw.split(",") if e.strip()} - ON - set(KINDS) - {"off"})
    if unknown:
        raise PolicyError(f"BUXFER_WRITES has {', '.join(repr(u) for u in unknown)}: use on, off or a list of "
                          f"{', '.join(KINDS)} ({HOW_TO}).")
    if not writes_on(kind):
        raise PolicyError(f"Buxfer {kind} writes are off: BUXFER_WRITES isn't on and doesn't list {kind} ({HOW_TO}).")
HOW_TO = "see the README, 'Allow writes'"


class PolicyError(Exception):
    """A write the policy doesn't allow. rows: the names it's about, quoted (see formatting.explain)."""

    def __init__(self, text, rows=()):
        super().__init__(text)
        self.rows = list(rows)


def allowed():
    """The BUXFER_WRITE_ACCOUNTS entries; None means every account."""
    raw = os.environ.get("BUXFER_WRITE_ACCOUNTS", "")
    entries = [a.strip() for a in raw.split(",") if a.strip()]
    if not entries or ALL & {e.lower() for e in entries}:
        return None
    return entries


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

    accounts: {account id: account name or None}, or a set of ids.
    """
    check_on(kind)
    entries = allowed()
    if entries is None:
        return
    if not isinstance(accounts, dict):
        accounts = dict.fromkeys(accounts)
    blocked = sorted((ident(i), str(n or "")) for i, n in accounts.items()
                     if i not in (None, "", 0, "0") and not is_allowed(i, n, entries))
    if blocked:
        raise PolicyError(
            f"Writes to account {', '.join(i for i, _ in blocked)} aren't allowed: not in BUXFER_WRITE_ACCOUNTS ({HOW_TO}).",
            [f"Account {i}: {quote(n)}" for i, n in blocked if n])


# --- tags: BUXFER_WRITE_TAGS ---
# Tags belong to no account, and deleting one strips it from every transaction and deletes its
# budgets, so tag writes (and budgets, and rules that add tags) have their own limit: full tag
# names or `*` patterns, comma-separated, matched like account names: the whole name, case ignored,
# `*` for any characters (`Test` is only that tag; `Test, Test / *` adds the tags under it).
# Unset, empty, `all` or `*` allows every tag.

def allowed_tags():
    """The BUXFER_WRITE_TAGS entries; None means every tag."""
    raw = os.environ.get("BUXFER_WRITE_TAGS", "")
    entries = [t.strip() for t in raw.split(",") if t.strip()]
    if not entries or ALL & {e.lower() for e in entries}:
        return None
    return entries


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


def all_accounts_allowed():
    return allowed() is None
