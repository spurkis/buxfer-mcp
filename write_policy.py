"""Write policy: hard limits on Buxfer writes, set in environment variables the model can't change.

BUXFER_WRITES=on turns writes on (they are off otherwise). BUXFER_WRITE_ACCOUNTS lists the
account ids writes may change, comma-separated, or `all`. Set both in the `env` block of the
Claude config; changes apply after restarting Claude.
"""
import os

ALL = "all"
HOW_TO = "see the README, 'Allow writes'"


class PolicyError(Exception):
    """A write the policy doesn't allow."""


def allowed_accounts():
    raw = os.environ.get("BUXFER_WRITE_ACCOUNTS", "")
    return {a.strip() for a in raw.split(",") if a.strip()}


def check(account_ids):
    """Raise PolicyError unless writes are on and every account id is allowed."""
    if os.environ.get("BUXFER_WRITES", "").strip().lower() != "on":
        raise PolicyError(f"Buxfer writes are off: BUXFER_WRITES isn't set to on ({HOW_TO}).")
    allowed = allowed_accounts()
    if ALL in allowed:
        return
    blocked = sorted({str(a) for a in account_ids if a not in (None, "", 0, "0")} - allowed)
    if blocked:
        raise PolicyError(
            f"Writes to account {', '.join(blocked)} aren't allowed: not in BUXFER_WRITE_ACCOUNTS ({HOW_TO}).")
