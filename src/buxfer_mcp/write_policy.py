"""Write policy: hard limits on Buxfer writes, set in environment variables the model can't change.

BUXFER_WRITES says which kinds of write are on: `on` or `all` for every kind, or a comma-separated
list of KINDS (e.g. `transactions, tags`). Unset, empty or `off`: none. BUXFER_WRITE_ACCOUNTS lists the
accounts writes may change, comma-separated: account ids, account names, or name patterns where
`*` matches any characters (e.g. `Loan *`). Names ignore case. Unset, `all` or `*` allows every
account. BUXFER_WRITE_TAGS does the same for tags (below). Set them in the `env` block of the Claude
config; changes apply after restarting Claude. A limit that is there but empty, or a misspelled
BUXFER_WRITE... name, stops every tool: see settings_problem.
"""
import os
import re

from .formatting import ident, quote

ALL = {"all", "*"}
ON = {"on", "all", "*"}
KINDS = ("transactions", "tags", "rules", "repeats", "budgets", "sync")
LIMITS = ("BUXFER_WRITE_ACCOUNTS", "BUXFER_WRITE_TAGS")
SETTINGS = ("BUXFER_WRITES", *LIMITS)
HOW_TO = "see the README, 'Allow writes'"


def settings_problem():
    """What is wrong with the write settings' names or empty limits; "" when nothing is. A limit the server
    doesn't see allows everything, so a mistake here must stop the server rather than pass unnoticed.
    Only names that start with BUXFER_WRITE are checked. The text never shows a setting's value."""
    unknown = [f"{quote(name)} isn't a setting (the write settings are {', '.join(SETTINGS)})"
               for name in sorted(os.environ)
               if name.strip().upper().startswith("BUXFER_WRITE") and name not in SETTINGS]
    problems = list(unknown)
    problems += [f"{name} is empty: list what writes may change, use `all`, or remove the setting to allow everything"
                 for name in LIMITS if name in os.environ and not os.environ[name].replace(",", " ").strip()]
    if not problems:
        return ""
    return (f"The Buxfer server's write settings have a mistake, so it does nothing until it's fixed: "
            f"{'; '.join(problems)}. The person has to correct the `env` block of the server's entry in the app's "
            f"config and restart the app ({HOW_TO})."
            + (" Correct a misspelled name rather than delete it: leaving out an account or tag limit allows "
               "every account or tag." if unknown else ""))


def writes_on(kind="transactions"):
    """Whether BUXFER_WRITES turns on this kind of write."""
    raw = os.environ.get("BUXFER_WRITES", "")
    entries = {e.strip().lower() for e in raw.split(",") if e.strip()}
    return bool(entries & ON) or kind in entries


def check_on(kind="transactions"):
    problem = settings_problem()
    if problem:
        raise PolicyError(problem)
    raw = os.environ.get("BUXFER_WRITES", "")
    unknown = sorted({e.strip().lower() for e in raw.split(",") if e.strip()} - ON - set(KINDS) - {"off"})
    if unknown:
        raise PolicyError(f"BUXFER_WRITES has {', '.join(repr(u) for u in unknown)}: use on, off or a list of "
                          f"{', '.join(KINDS)} ({HOW_TO}).")
    if not writes_on(kind):
        raise PolicyError(f"Buxfer {kind} writes are off: BUXFER_WRITES isn't on and doesn't list {kind} ({HOW_TO}).")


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
# budgets, so tag writes (and budgets, rules that add tags, and the tags put on or taken off a
# transaction) have their own limit: full tag names or `*` patterns, comma-separated, matched like account names: the whole name, case ignored,
# `*` for any characters (`Test` is only that tag; `Test, Test / *` adds the tags under it).
# Unset, `all` or `*` allows every tag.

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


def all_accounts_allowed():
    return allowed() is None
