"""Keep tests away from the real keyring and config: on a signed-in machine they hold a live
Buxfer session and the person's write policy."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import credentials


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch, tmp_path):
    monkeypatch.setattr(credentials, "keyring", None)
    monkeypatch.delenv("BUXFER_SESSION_COOKIE", raising=False)
    monkeypatch.setenv("BUXFER_MCP_CONFIG", str(tmp_path / "config.json"))  # no file: writes off


def write_config(path, **policy):
    with open(path, "w") as f:
        json.dump(policy, f)


@pytest.fixture
def allow_writes(tmp_path):
    """Writes on, to every account."""
    write_config(tmp_path / "config.json", writes="on", write_accounts=["all"])
