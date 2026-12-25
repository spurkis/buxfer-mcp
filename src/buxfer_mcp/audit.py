"""Audit log: one JSON line per write sent to Buxfer, and per file saved, in a local append-only file per month.

A line holds the time, the tool, the ids written, the names of the fields changed and the result.
It never holds amounts, descriptions, memos, tags or error text, unless BUXFER_AUDIT_LOG_VALUES=on
adds the values before and after. BUXFER_AUDIT_LOG sets another folder (a full path), or `off`.

Tools only say what they are doing: write() just before sending (or saving a file), done() once it's read back. The
wrapper in app.py opens the entry and saves it, whatever way the tool ends. Outside that wrapper
(e.g. a test calling a tool function) write() and done() do nothing.
"""
import contextlib
import contextvars
import datetime
import json
import logging
import os

import platformdirs

logger = logging.getLogger("buxfer-server")

_entry = contextvars.ContextVar("buxfer_audit_entry", default=None)


class Entry:
    def __init__(self, tool):
        self.tool = tool
        self.sent = False      # nothing is logged unless a write was sent
        self.ids, self.fields = [], []
        self.extra = {}        # other keys that hold no financial data (action, account, source, ...)
        self.before, self.after = {}, {}
        self.result = "ok"     # ok, check (didn't read back as asked), error, not sent or interrupted
        self.failure = "error"  # the result if the call fails
        self.reached = False   # a request went out since the last write()
        self.saved = True      # False when the line couldn't be written


def _add(entry, ids, fields, extra):
    for have, new in ((entry.ids, ids), (entry.fields, fields)):
        have.extend(str(x) for x in new if str(x) not in have)
    entry.extra.update(extra)


def write(ids=(), fields=(), before=None, **extra):
    """About to send a write for these ids. Call it just before the request, so a crash is logged too."""
    entry = _entry.get()
    if entry:
        entry.sent = True
        entry.reached, entry.failure = False, "error"
        _add(entry, ids, fields, extra)
        entry.before.update(before or {})


def done(ids=(), after=None, matches=True, **extra):
    """The write was read back; matches=False when it isn't as asked, or couldn't be found."""
    entry = _entry.get()
    if entry:
        _add(entry, ids, (), extra)
        entry.after.update(after or {})
        if not matches:
            entry.result = "check"


def sending():
    """pacing.py: a write is leaving for Buxfer."""
    entry = _entry.get()
    if entry:
        entry.reached = True


def held_back():
    """pacing.py: a write was given up on before it left. If nothing went out since write(), say so in the log."""
    entry = _entry.get()
    if entry and entry.sent and not entry.reached:
        entry.failure = "not sent"


def nothing_written():
    """Buxfer answered with a question instead of writing, so there's nothing to log."""
    entry = _entry.get()
    if entry:
        entry.sent = False


@contextlib.contextmanager
def recording(tool):
    """Collect one tool call's writes, and save the line when it ends."""
    entry = Entry(tool)
    token = _entry.set(entry)
    try:
        yield entry
    except BaseException:
        entry.result = "interrupted"
        raise
    finally:
        _entry.reset(token)
        if entry.sent:
            entry.saved = _save(entry)


def folder():
    """The log's folder, or None when it's off."""
    raw = os.environ.get("BUXFER_AUDIT_LOG", "").strip()
    if raw.lower() == "off":
        return None
    path = os.path.expanduser(raw)
    if raw and os.path.isabs(path):
        return path
    if raw and raw.lower() != "on":
        # A relative path would depend on where the app starts the server
        logger.warning("BUXFER_AUDIT_LOG isn't a full path or 'off'; using the default folder")
    return platformdirs.user_log_dir("buxfer-mcp", appauthor=False)


def values_on():
    return os.environ.get("BUXFER_AUDIT_LOG_VALUES", "").strip().lower() == "on"


def status_line():
    """One line for sign_in: where the log is, and how to turn it off."""
    path = folder()
    if not path:
        return "ℹ️ The log of writes is off (BUXFER_AUDIT_LOG)."
    holds = "with values before and after" if values_on() else "ids and field names, no amounts or descriptions"
    return f"ℹ️ Writes are logged on this computer in {path} ({holds}). BUXFER_AUDIT_LOG=off turns it off."


def _save(entry):
    """Append the entry. A log problem never hides a write's result: returns False instead of raising."""
    try:
        path = folder()
        if not path:
            return True
        now = datetime.datetime.now().astimezone()
        line = {"time": now.isoformat(timespec="seconds"), "tool": entry.tool, **entry.extra,
                "ids": entry.ids, "fields": entry.fields, "result": entry.result}
        if values_on():
            line.update(before=entry.before, after=entry.after)
        data = (json.dumps(line, ensure_ascii=False, default=str) + "\n").encode("utf-8", "replace")
        os.makedirs(path, mode=0o700, exist_ok=True)
        # Only this user can read it; O_APPEND keeps lines whole when two servers run at once
        fd = os.open(os.path.join(path, f"writes-{now:%Y-%m}.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "ab", buffering=0) as f:
            f.write(data)
        return True
    except Exception as e:
        logger.warning(f"Couldn't write the audit log: {type(e).__name__}")
        return False
