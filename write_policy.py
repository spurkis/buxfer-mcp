"""Write policy: hard limits on Buxfer writes, set in environment variables the model can't change.

BUXFER_WRITES=on turns writes on (they are off otherwise). BUXFER_WRITE_ACCOUNTS lists the
accounts writes may change, comma-separated: account ids, account names, or name patterns where
`*` matches any characters (e.g. `Loan *`). Names ignore case. Unset, empty, `all` or `*` allows
every account. Set both in the `env` block of the Claude config; changes apply after restarting Claude.
"""
import os
import re

ALL = {"all", "*"}
HOW_TO = "see the README, 'Allow writes'"


class PolicyError(Exception):
    """A write the policy doesn't allow."""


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


def check(accounts):
    """Raise PolicyError unless writes are on and every account is allowed.

    accounts: {account id: account name or None}, or a set of ids.
    """
    if os.environ.get("BUXFER_WRITES", "").strip().lower() != "on":
        raise PolicyError(f"Buxfer writes are off: BUXFER_WRITES isn't set to on ({HOW_TO}).")
    entries = allowed()
    if entries is None:
        return
    if not isinstance(accounts, dict):
        accounts = dict.fromkeys(accounts)
    blocked = sorted(
        f"{i} ({n})" if n else str(i)
        for i, n in accounts.items()
        if i not in (None, "", 0, "0") and not is_allowed(i, n, entries))
    if blocked:
        raise PolicyError(
            f"Writes to account {', '.join(blocked)} aren't allowed: not in BUXFER_WRITE_ACCOUNTS ({HOW_TO}).")


# --- tags: BUXFER_WRITE_TAGS ---
# Tags belong to no account, and deleting one strips it from every transaction and deletes its
# budgets, so tag writes (and budgets, and rules that add tags) have their own limit: full tag
# names or `*` patterns, comma-separated (e.g. `Test`). An entry also covers the tags under it
# (`Test` covers `Test / Sub`). Unset, empty, `all` or `*` allows every tag.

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
        if _matches(e, name) or name.startswith(e + " / "):
            return True
    return False


def check_tags(names):
    """Raise PolicyError unless writes are on and every tag name is allowed."""
    if os.environ.get("BUXFER_WRITES", "").strip().lower() != "on":
        raise PolicyError(f"Buxfer writes are off: BUXFER_WRITES isn't set to on ({HOW_TO}).")
    entries = allowed_tags()
    if entries is None:
        return
    blocked = sorted({str(n) for n in names if n and not tag_allowed(n, entries)})
    if blocked:
        raise PolicyError(f"Writes to tag {', '.join(repr(b) for b in blocked)} aren't allowed: "
                          f"not in BUXFER_WRITE_TAGS ({HOW_TO}).")


def all_accounts_allowed():
    return allowed() is None
