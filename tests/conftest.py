"""Keep tests away from the real keyring, session and write settings: on a signed-in machine they are the person's own."""
import asyncio
import functools
import json
import os
import ssl
from unittest.mock import patch

import httpx
import pytest

from buxfer_mcp import credentials, pacing, write_policy, writes
from buxfer_mcp.tools import sync


@pytest.fixture(scope="session", autouse=True)
def certificates_loaded_once():
    """Every HTTP client loads the TLS certificates, which took most of the suite's time. No test opens a connection."""
    with patch.object(ssl, "create_default_context", functools.cache(ssl.create_default_context)):
        yield


@pytest.fixture(autouse=True)
def no_real_requests(monkeypatch):
    async def refuse(_transport, request):
        pytest.fail(f"The test let a request out: {request.method} {request.url.path}")

    def refuse_sync(_transport, request):
        pytest.fail(f"The test let a request out: {request.method} {request.url.path}")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse_sync)


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch):
    monkeypatch.setattr(credentials, "keyring", None)
    for name in list(os.environ):
        if name.startswith("BUXFER_"):  # without BUXFER_WRITES, writes are off
            monkeypatch.delenv(name)
    monkeypatch.setenv("BUXFER_AUDIT_LOG", "off")
    monkeypatch.setattr(writes, "FIND_WAITS", (0,) * len(writes.FIND_WAITS))  # no real waiting
    monkeypatch.setattr(sync, "WAITS", (0,) * len(sync.WAITS))
    monkeypatch.setattr(sync, "_unresolved", None)
    monkeypatch.setattr(pacing, "READ_DELAY", 0)
    monkeypatch.setattr(pacing, "WRITE_DELAY", 0)
    # A lock belongs to one test's event loop
    monkeypatch.setattr(pacing, "gate", pacing.Gate())
    monkeypatch.setattr(writes, "SAVING", asyncio.Lock())


@pytest.fixture
def allow_writes(monkeypatch):
    """Writes on, to every account."""
    monkeypatch.setenv("BUXFER_WRITES", "on")
    monkeypatch.setenv("BUXFER_WRITE_ACCOUNTS", "all")


@pytest.fixture
def api_token(monkeypatch):
    """A token for the public API, which reads fall back to without a website session."""
    monkeypatch.setenv("BUXFER_TOKEN", "test-token")


@pytest.fixture
def write_checked():
    """As if the write policy had been checked, for tests that call the website client without a tool."""
    token = write_policy._checked.set(True)
    yield
    write_policy._checked.reset(token)


@pytest.fixture
def log(monkeypatch, tmp_path):
    """Turns the audit log on. log() gives its lines, and log.folder is where it is."""
    folder = tmp_path / "log"
    monkeypatch.setenv("BUXFER_AUDIT_LOG", str(folder))

    def lines():
        return [json.loads(l) for f in sorted(folder.glob("*")) for l in f.read_text("utf-8").splitlines()]
    lines.folder = folder
    return lines
