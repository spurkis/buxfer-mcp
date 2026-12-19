"""Keep tests away from the real keyring: on a signed-in machine it holds a live Buxfer session."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import credentials


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch):
    monkeypatch.setattr(credentials, "keyring", None)
    monkeypatch.delenv("BUXFER_SESSION_COOKIE", raising=False)
