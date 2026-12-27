"""Keep tests away from the real keyring and write policy: on a signed-in machine they hold a live
Buxfer session and the person's write settings."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from buxfer_mcp import credentials, pacing, write_policy, writes
from buxfer_mcp.tools import sync


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch):
    monkeypatch.setattr(credentials, "keyring", None)
    monkeypatch.delenv("BUXFER_SESSION_COOKIE", raising=False)
    monkeypatch.delenv("BUXFER_WRITES", raising=False)  # writes off
    monkeypatch.delenv("BUXFER_WRITE_ACCOUNTS", raising=False)
    monkeypatch.delenv("BUXFER_WRITE_TAGS", raising=False)
    monkeypatch.delenv("BUXFER_WRITE_REPEATS", raising=False)
    monkeypatch.delenv("BUXFER_ALLOW_RECONCILE", raising=False)
    monkeypatch.delenv("BUXFER_ALLOW_DELETE", raising=False)
    monkeypatch.delenv("BUXFER_BULK_MAX_WITHOUT_DIALOG", raising=False)
    monkeypatch.delenv("BUXFER_AUDIT_LOG_VALUES", raising=False)
    monkeypatch.setenv("BUXFER_AUDIT_LOG", "off")
    monkeypatch.setattr(writes, "FIND_WAITS", (0,) * len(writes.FIND_WAITS))  # no real waiting
    monkeypatch.setattr(sync, "WAITS", (0,) * len(sync.WAITS))
    monkeypatch.setattr(sync, "_unresolved", None)
    monkeypatch.delenv("BUXFER_REQUEST_DELAY", raising=False)
    monkeypatch.setattr(pacing, "READ_DELAY", 0)
    monkeypatch.setattr(pacing, "WRITE_DELAY", 0)
    monkeypatch.setattr(pacing, "gate", pacing.Gate())  # a lock belongs to one test's event loop


@pytest.fixture
def allow_writes(monkeypatch):
    """Writes on, to every account."""
    monkeypatch.setenv("BUXFER_WRITES", "on")
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "all")


@pytest.fixture
def write_checked():
    """As if the write policy had been checked, for tests that call the website client without a tool."""
    token = write_policy._checked.set(True)
    yield
    write_policy._checked.reset(token)
