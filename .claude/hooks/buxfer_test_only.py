"""Claude Code hook: refuse every Buxfer tool in this repo except the test server's, and that one too unless .mcp.json
limits its writes to test data. See "The test-only server" in docs/testing.md.

It gets the tool call as JSON on stdin. Exit code 2 refuses the call and shows stderr to the agent; settings.json also
refuses it when this script fails (onFailure).
"""
import json
import pathlib
import sys

SERVER = "buxfer-test"
CONFIG = pathlib.Path(__file__).resolve().parents[2] / ".mcp.json"
KINDS = {"transactions", "tags", "repeats", "budgets", "rules"}  # not sync: it reaches real accounts
ACCOUNTS = {"test account a", "test account b"}


def is_test_name(name):
    """Whether a limit's entry only matches names in the test tag, `Test` or `Test / …`."""
    return name == "test" or name.startswith("test / ")


def problems(env):
    """What in the test server's settings could let it write outside test data."""
    def entries(name):
        return [e.strip().lower() for e in env.get(name, "").split(",") if e.strip()]
    checks = {
        "BUXFER_WRITES": lambda e: e in KINDS,
        "BUXFER_WRITE_ACCOUNTS": lambda e: e in ACCOUNTS,
        "BUXFER_WRITE_TAGS": is_test_name,
        "BUXFER_WRITE_REPEATS": lambda e: e.startswith("test "),
    }
    # An unset limit allows everything, so each one must be there
    return [name for name, ok in checks.items() if not entries(name) or not all(map(ok, entries(name)))]


def refusal(tool):
    """Why this tool may not run, or ""."""
    if not tool.startswith(f"mcp__{SERVER}__"):
        return (f"Not run: in this repo, only the `{SERVER}` server from .mcp.json may be used, as any other Buxfer "
                "server may write to real data. Don't look for a way around this; if that server isn't there, tell "
                "the person. See 'The test-only server' in docs/testing.md.")
    wrong = problems(json.loads(CONFIG.read_text("utf-8"))["mcpServers"][SERVER]["env"])
    if wrong:
        return (f"Not run: in .mcp.json, {', '.join(wrong)} doesn't limit the `{SERVER}` server to test data. "
                "See 'The test-only server' in docs/testing.md.")
    return ""


if __name__ == "__main__":
    why = refusal(json.load(sys.stdin)["tool_name"])
    if why:
        print(why, file=sys.stderr)
        sys.exit(2)
