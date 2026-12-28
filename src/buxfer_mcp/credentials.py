"""The Buxfer website session: the cookie header, kept in the OS keyring (service "buxfer-mcp", entry "web-session"),
or else in BUXFER_SESSION_COOKIE. The password is never stored or read here.
"""
import logging
import os
import re

logger = logging.getLogger("buxfer-mcp")
_warned = set()  # plain-text warnings already logged (credentials are read on every call)


def _env_get(name):
    value = os.environ.get(name, "")
    if value and name not in _warned:
        _warned.add(name)
        logger.warning(f"Using {name} from the environment (stored in plain text)")
    return value

SERVICE = "buxfer-mcp"
SESSION_ENTRY = "web-session"
SESSION_ENV = "BUXFER_SESSION_COOKIE"
OLD_TOKEN_ENV = "BUXFER_TOKEN"  # the API token that older versions read: no longer used, only looked for to say so

try:  # keyring is optional: without it we behave exactly as before (env only)
    import keyring
    from keyring.errors import KeyringError
except ImportError:  # pragma: no cover - depends on install
    keyring = None

    class KeyringError(Exception):
        pass


def _keyring_get(entry):
    if keyring is None:
        return ""
    try:
        return keyring.get_password(SERVICE, entry) or ""
    except Exception as e:  # no backend, locked keychain, etc.
        logger.warning(f"Keyring unavailable ({type(e).__name__}); using environment variables")
        return ""


def _keyring_set(entry, value):
    if keyring is None:
        return False
    try:
        keyring.set_password(SERVICE, entry, value)
        return True
    except Exception as e:
        logger.warning(f"Could not save to keyring ({type(e).__name__})")
        return False


def _keyring_delete(entry):
    if keyring is None:
        return False
    try:
        keyring.delete_password(SERVICE, entry)
        return True
    except Exception:
        return False


def keyring_available():
    if keyring is None:
        return False
    try:
        backend = keyring.get_keyring()
        # The "fail" backend means no usable OS keyring.
        return "fail" not in type(backend).__module__
    except Exception:
        return False


def _sendable(cookie):
    """The cookie, or "" when it can't go in a request's header (a line break or a curly quote in it, say): it then
    counts as no session, so that signing in replaces it."""
    if not cookie or re.fullmatch(r"[!-~]([ -~\t]*[!-~])?", cookie):
        return cookie
    if SESSION_ENTRY not in _warned:
        _warned.add(SESSION_ENTRY)
        logger.warning("A saved Buxfer session has characters that can't be sent, so it isn't used")
    return ""


def get_session():
    return _sendable(_keyring_get(SESSION_ENTRY)) or _sendable(_env_get(SESSION_ENV))


def set_session(cookie_header):
    return _keyring_set(SESSION_ENTRY, cookie_header)


def clear_session():
    """Remove the saved session: "removed", "none" when there was none, or "failed" when it's still there or that can't
    be told. One in the environment stays: see session_in_env."""
    if not keyring_available():
        return "none"
    try:
        if not keyring.get_password(SERVICE, SESSION_ENTRY):
            return "none"
        _keyring_delete(SESSION_ENTRY)
        return "failed" if keyring.get_password(SERVICE, SESSION_ENTRY) else "removed"
    except Exception as e:  # locked, or access denied
        logger.warning(f"Could not clear the session from the keyring ({type(e).__name__})")
        return "failed"


def session_in_env():
    return bool(_sendable(os.environ.get(SESSION_ENV, "")))


def session_source():
    """Where the session in use comes from: "keyring", "config" (environment) or ""."""
    if _sendable(_keyring_get(SESSION_ENTRY)):
        return "keyring"
    return "config" if session_in_env() else ""
