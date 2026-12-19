"""Write policy: hard limits on Buxfer writes, kept in a config file the model can't change.

Writes are off until the person turns them on, and then only reach the accounts
they allow. Run `python write_policy.py --help` for the commands.

File: ~/.config/buxfer-mcp/config.json (or the path in BUXFER_MCP_CONFIG).
"""
import argparse
import json
import os
import sys

DEFAULTS = {"writes": "off", "write_accounts": []}
ALL = "all"


class PolicyError(Exception):
    """A write the policy doesn't allow."""


def config_path():
    return os.environ.get("BUXFER_MCP_CONFIG") or os.path.join(
        os.path.expanduser("~"), ".config", "buxfer-mcp", "config.json")


def load():
    """The policy, with defaults for anything missing. A broken file counts as writes off."""
    try:
        with open(config_path(), encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError):
        return {**DEFAULTS, "error": f"{config_path()} couldn't be read, so writes are off"}
    return {**DEFAULTS, **data}


def save(policy):
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    clean = {k: policy[k] for k in DEFAULTS}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2)
        f.write("\n")


HOW_TO = "see the README, 'Allow writes'"


def check(account_ids):
    """Raise PolicyError unless writes are on and every account id is allowed."""
    policy = load()
    if policy.get("error"):
        raise PolicyError(f"{policy['error']} ({HOW_TO}).")
    if str(policy.get("writes")).lower() != "on":
        raise PolicyError(f"Buxfer writes are turned off in this server's config ({HOW_TO}).")
    allowed = {str(a) for a in policy.get("write_accounts") or []}
    if ALL in allowed:
        return
    blocked = sorted({str(a) for a in account_ids if a not in (None, "", 0, "0")} - allowed)
    if blocked:
        raise PolicyError(f"Writes to account {', '.join(blocked)} aren't allowed in this server's config ({HOW_TO}).")


def describe(policy=None):
    policy = policy or load()
    lines = [f"Config: {config_path()}"]
    if policy.get("error"):
        lines.append(f"⚠️ {policy['error']}")
    lines.append(f"Writes: {policy.get('writes')}")
    accounts = policy.get("write_accounts") or []
    lines.append(f"Accounts that writes may change: {', '.join(map(str, accounts)) if accounts else 'none'}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Buxfer MCP write policy (hard limits on writes).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="show the policy")
    w = sub.add_parser("writes", help="turn writes on or off")
    w.add_argument("state", choices=["on", "off"])
    a = sub.add_parser("allow", help="allow writes to accounts (ids from txAccounts, or 'all')")
    a.add_argument("accounts", nargs="+")
    d = sub.add_parser("disallow", help="stop writes to accounts (or 'all')")
    d.add_argument("accounts", nargs="+")
    args = parser.parse_args(argv)

    policy = load()
    policy.pop("error", None)
    accounts = [str(a) for a in policy.get("write_accounts") or []]
    if args.cmd == "writes":
        policy["writes"] = args.state
    elif args.cmd == "allow":
        for acct in args.accounts:
            if acct != ALL and not acct.isdigit():
                parser.error(f"'{acct}' isn't an account id (a number from txAccounts) or 'all'")
            if acct not in accounts:
                accounts.append(acct)
        policy["write_accounts"] = accounts
    elif args.cmd == "disallow":
        drop = set(args.accounts)
        policy["write_accounts"] = [] if ALL in drop else [a for a in accounts if a not in drop]
    if args.cmd != "show":
        save(policy)
    print(describe(policy))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
