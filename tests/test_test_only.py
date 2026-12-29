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
SERVER = json.loads((ROOT / ".mcp.json").read_text("utf-8"))["mcpServers"]["buxfer-test"]
LIMITS = [*write_policy.LIMITS, "BUXFER_WRITES"]


def run_hook(tool, root=ROOT):
    return subprocess.run([sys.executable, root / ".claude/hooks/buxfer_test_only.py"], text=True, capture_output=True,
                          input=json.dumps({"tool_name": tool, "tool_input": {}}))


@pytest.fixture
def with_env(tmp_path):
    """Runs the hook in a copy of the repo whose test server has other settings."""
    def run(env):
        (tmp_path / ".claude/hooks").mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / ".claude/hooks/buxfer_test_only.py", tmp_path / ".claude/hooks")
        (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"buxfer-test": {"env": env}}}), "utf-8")
        return run_hook("mcp__buxfer-test__save_transaction", tmp_path)
    return run


def test_the_test_server_may_be_used():
    assert run_hook("mcp__buxfer-test__save_transaction").returncode == 0


@pytest.mark.parametrize("tool", ["mcp__buxfer__list_accounts", "mcp__buxfer-mcp__save_transaction", "mcp__Buxfer__sign_in",
                                  "mcp__remote-devices__buxfer-mcp__delete_transactions",
                                  "mcp__remote-devices__buxfer-test__list_accounts"])
def test_any_other_buxfer_server_is_refused(tool):
    [entry] = SETTINGS["hooks"]["PreToolUse"]
    assert re.search(entry["matcher"], tool)  # so Claude Code runs the hook for it
    assert entry["hooks"][0]["onFailure"] == "block"
    done = run_hook(tool)
    assert done.returncode == 2 and "only the `buxfer-test` server" in done.stderr


@pytest.mark.parametrize("name", LIMITS)
def test_a_limit_that_is_left_out_or_empty_is_refused(with_env, name):
    for env in ({k: v for k, v in SERVER["env"].items() if k != name}, SERVER["env"] | {name: " , "}):
        done = with_env(env)
        assert done.returncode == 2 and name in done.stderr


@pytest.mark.parametrize("name, value", [
    ("BUXFER_WRITES", "on"), ("BUXFER_WRITES", "transactions, sync"),
    ("BUXFER_WRITE_ACCOUNTS", "all"), ("BUXFER_WRITE_ACCOUNTS", "Test *"), ("BUXFER_WRITE_ACCOUNTS", "Test Account A, Savings"),
    ("BUXFER_WRITE_TAGS", "*"), ("BUXFER_WRITE_TAGS", "Test*"), ("BUXFER_WRITE_TAGS", "Test, Food"),
    ("BUXFER_WRITE_REPEATS", "*"), ("BUXFER_WRITE_REPEATS", "Test *, Rent")])
def test_a_limit_that_allows_more_than_test_data_is_refused(with_env, name, value):
    done = with_env(SERVER["env"] | {name: value})
    assert done.returncode == 2 and name in done.stderr


def test_a_narrower_limit_is_fine(with_env):
    assert with_env(SERVER["env"] | {"BUXFER_WRITES": "transactions", "BUXFER_WRITE_ACCOUNTS": "Test Account A",
                                     "BUXFER_WRITE_TAGS": "Test / Run *"}).returncode == 0


def test_scripts_start_with_the_same_limits_and_writes_off(monkeypatch):
    """Claude Code gives settings.json's env to every command it runs in this repo."""
    env = SETTINGS["env"]
    assert "BUXFER_WRITES" not in env and set(write_policy.LIMITS) < set(env)
    assert env.items() <= SERVER["env"].items()
    for name, value in SERVER["env"].items():
        monkeypatch.setenv(name, value)
    assert write_policy.settings_problem() == ""
    write_policy.check({"1": "Test Account A"})
    with pytest.raises(write_policy.PolicyError):
        write_policy.check({"2": "Savings"})
