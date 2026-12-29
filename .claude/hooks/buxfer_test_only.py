"""Claude Code hook: refuse every Buxfer tool in this repo except the test server's, and that one too unless .mcp.json
limits its writes to test data. See "The test-only server" in docs/testing.md.

It gets the tool call as JSON on stdin. Exit code 2 refuses the call and shows stderr to the agent; settings.json also
refuses it when this script fails (onFailure).

With --install, it copies the hook and limits of settings.json into this clone's settings.local.json, which Claude Code
also reads for a session started in a subfolder.
"""
import json
import pathlib
import sys

SERVER = "buxfer-mcp-test"
SCRIPT = pathlib.Path(__file__).resolve()
CONFIG = SCRIPT.parents[2] / ".mcp.json"
SETTINGS = SCRIPT.parents[1] / "settings.json"
NO = {"no", "off", "false"}
KINDS = {"transactions", "tags", "repeats", "budgets", "rules", *NO}  # not sync: it reaches real accounts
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
        "BUXFER_ALLOW_RECONCILE": lambda e: e in NO,
    }
    # An unset limit allows everything, so each one must be there
    return [name for name, ok in checks.items() if not entries(name) or not all(map(ok, entries(name)))]


def refusal(call):
    """Why this tool call may not run, or ""."""
    # A server of the same name from another place, such as `claude mcp add`, replaces the one in .mcp.json
    from_project = (call.get("mcp_server") or {}).get("source") == "project"
    if not call["tool_name"].startswith(f"mcp__{SERVER}__") or not from_project:
        return (f"Not run: in this repo, only the `{SERVER}` server from .mcp.json may be used, as any other Buxfer "
                "server may write to real data. Don't look for a way around this; if that server isn't there, tell "
                "the person. See 'The test-only server' in docs/testing.md.")
    wrong = problems(json.loads(CONFIG.read_text("utf-8"))["mcpServers"][SERVER]["env"])
    if wrong:
        return (f"Not run: in .mcp.json, {', '.join(wrong)} doesn't limit the `{SERVER}` server to test data. "
                "See 'The test-only server' in docs/testing.md.")
    return ""


def install():
    """Put settings.json's hook and limits in settings.local.json, and keep what else is there."""
    path = SETTINGS.with_name("settings.local.json")
    local = json.loads(path.read_text("utf-8")) if path.exists() else {}
    shared = json.loads(SETTINGS.read_text("utf-8"))
    local["env"] = local.get("env", {}) | shared["env"]
    [entry] = shared["hooks"]["PreToolUse"]
    entry["hooks"][0]["args"] = [str(SCRIPT)]  # a session in a subfolder has another project folder
    others = [e for e in local.get("hooks", {}).get("PreToolUse", []) if SCRIPT.name not in json.dumps(e)]
    local["hooks"] = local.get("hooks", {}) | {"PreToolUse": [*others, entry]}
    path.write_text(json.dumps(local, indent=2) + "\n", "utf-8")
    print(f"Saved {path}")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
        sys.exit()
    why = refusal(json.load(sys.stdin))
    if why:
        print(why, file=sys.stderr)
        sys.exit(2)
