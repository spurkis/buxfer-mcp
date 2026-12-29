"""The Claude Code hook that keeps agents working on this repo to test data (docs/testing.md, "The test-only server")."""
import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

from buxfer_mcp import write_policy

ROOT = pathlib.Path(__file__).parents[1]
SETTINGS = json.loads((ROOT / ".claude/settings.json").read_text("utf-8"))
SERVER = json.loads((ROOT / ".mcp.json").read_text("utf-8"))["mcpServers"]["buxfer-mcp-test"]
LIMITS = write_policy.LIMITS
HOOK = ".claude/hooks/buxfer_test_only.py"
PROJECT = {"mcp_server": {"name": "buxfer-mcp-test", "source": "project"}}


def run_hook(tool, root=ROOT, server=PROJECT):
    return subprocess.run([sys.executable, root / HOOK], text=True, capture_output=True,
                          input=json.dumps({"tool_name": tool, "tool_input": {}} | server))


@pytest.fixture
def with_env(tmp_path):
    """Runs the hook in a copy of the repo whose test server has other settings."""
    def run(env):
        (tmp_path / ".claude/hooks").mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / HOOK, tmp_path / HOOK)
        (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"buxfer-mcp-test": {"env": env}}}), "utf-8")
        return run_hook("mcp__buxfer-mcp-test__save_transaction", tmp_path)
    return run


def test_the_test_server_may_be_used():
    assert run_hook("mcp__buxfer-mcp-test__save_transaction").returncode == 0


@pytest.mark.parametrize("tool", ["mcp__buxfer__list_accounts", "mcp__buxfer-mcp__save_transaction", "mcp__Buxfer__sign_in",
                                  "mcp__remote-devices__buxfer-mcp__delete_transactions",
                                  "mcp__remote-devices__buxfer-mcp-test__list_accounts"])
def test_any_other_buxfer_server_is_refused(tool):
    [entry] = SETTINGS["hooks"]["PreToolUse"]
    assert re.search(entry["matcher"], tool)  # so Claude Code runs the hook for it
    assert entry["hooks"][0]["onFailure"] == "block"
    done = run_hook(tool)
    assert done.returncode == 2 and "only the `buxfer-mcp-test` server" in done.stderr


@pytest.mark.parametrize("server", [{}, {"mcp_server": None}, {"mcp_server": {"name": "buxfer-mcp-test"}},
                                    {"mcp_server": {"name": "buxfer-mcp-test", "source": "local"}},
                                    {"mcp_server": {"name": "buxfer-mcp-test", "source": "dynamic"}}])
def test_a_server_of_that_name_from_elsewhere_is_refused(server):
    done = run_hook("mcp__buxfer-mcp-test__save_transaction", server=server)
    assert done.returncode == 2 and "from .mcp.json" in done.stderr


def test_installing_adds_the_hook_and_limits_and_keeps_other_settings(tmp_path):
    (tmp_path / ".claude/hooks").mkdir(parents=True)
    for file in (HOOK, ".claude/settings.json"):
        shutil.copy(ROOT / file, tmp_path / file)
    path = tmp_path / ".claude/settings.local.json"
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "true"}]}
    path.write_text(json.dumps({"permissions": {"allow": ["Read"]}, "env": {"MINE": "1", "BUXFER_WRITE_ACCOUNTS": "all",
                                                                              "BUXFER_ALLOW_RECONCILE": "no"},
                                "hooks": {"PreToolUse": [other], "Stop": []}}), "utf-8")
    for _ in range(2):  # a second time changes nothing
        subprocess.run([sys.executable, tmp_path / HOOK, "--install"], check=True, capture_output=True)
        local = json.loads(path.read_text("utf-8"))
        assert local["permissions"] == {"allow": ["Read"]} and local["env"] == {"MINE": "1"} | SETTINGS["env"]
        [first, ours] = local["hooks"]["PreToolUse"]
        assert first == other and local["hooks"]["Stop"] == []
        assert ours["matcher"] == SETTINGS["hooks"]["PreToolUse"][0]["matcher"]
        assert ours["hooks"][0]["args"] == [str((tmp_path / HOOK).resolve())] and ours["hooks"][0]["onFailure"] == "block"


@pytest.mark.parametrize("name", LIMITS)
def test_a_limit_that_is_left_out_or_empty_is_refused(with_env, name):
    for env in ({k: v for k, v in SERVER["env"].items() if k != name}, SERVER["env"] | {name: " , "}):
        done = with_env(env)
        assert done.returncode == 2 and name in done.stderr


@pytest.mark.parametrize("name, value", [
    ("BUXFER_WRITE_ACCOUNTS", "all"), ("BUXFER_WRITE_ACCOUNTS", "Test *"), ("BUXFER_WRITE_ACCOUNTS", "Test Account A, Savings"),
    ("BUXFER_WRITE_TAGS", "*"), ("BUXFER_WRITE_TAGS", "Test*"), ("BUXFER_WRITE_TAGS", "Test, Food"),
    ("BUXFER_WRITE_REPEATS", "*"), ("BUXFER_WRITE_REPEATS", "Test *, Rent")])
def test_a_limit_that_allows_more_than_test_data_is_refused(with_env, name, value):
    done = with_env(SERVER["env"] | {name: value})
    assert done.returncode == 2 and name in done.stderr


def test_a_narrower_limit_is_fine(with_env):
    assert with_env(SERVER["env"] | {"BUXFER_WRITES": "transactions", "BUXFER_WRITE_ACCOUNTS": "Test Account A",
                                     "BUXFER_WRITE_TAGS": "Test / Run *"}).returncode == 0
    assert with_env(SERVER["env"] | {"BUXFER_WRITES": "off"}).returncode == 0


def test_scripts_start_with_the_same_limits(monkeypatch):
    """Claude Code gives settings.json's env to every command it runs in this repo."""
    env = SETTINGS["env"]
    assert set(write_policy.LIMITS) < set(env)
    assert env.items() <= SERVER["env"].items()
    for name, value in SERVER["env"].items():
        monkeypatch.setenv(name, value)
    assert write_policy.settings_problem() == ""
    for kind in write_policy.KINDS:  # sync too: it's refused unless every account that can sync is allowed
        write_policy.check({"1": "Test Account A", "2": "Test Account C"}, kind)
        with pytest.raises(write_policy.PolicyError):
            write_policy.check({"1": "Test Account A", "3": "Savings"}, kind)
