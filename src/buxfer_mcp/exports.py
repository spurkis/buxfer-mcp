"""Checks on a file from Buxfer's transactions export, before it is saved: that it is the format asked for, and holds
only the dates and accounts asked for. See docs/ADR/0007-transaction-download.md, "What is in the file"."""
import csv
import datetime
import io
import re
from typing import NamedTuple

from .formatting import Problem


class Contents(NamedTuple):
    rows: int = 0            # transactions in the file
    other_halves: int = 0    # of those, the other account's side of a transfer that was asked for
    formulas: int = 0        # CSV cells that a spreadsheet could run
    accounts: frozenset = frozenset()  # the accounts it names: names in a CSV, ids in an OFX file


def _bad(why):
    return Problem(f"{why}. No file was saved")


def _check_date(text, start, end):
    """start and end: YYYY-MM-DD."""
    try:
        day = datetime.datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError:
        raise _bad("Buxfer's file has a date that couldn't be read, so the period couldn't be checked") from None
    if not start <= day <= end:
        raise _bad("Buxfer's file has a transaction outside the period asked for")


def _check_accounts(found, allowed):
    """How many of found, (account, transaction) pairs, are the other half of a transfer in an allowed account: both
    halves are one Buxfer transaction, with one id. Any other row from another account stops the save. allowed None:
    every account was asked for."""
    if allowed is None:
        return 0
    wanted = {transaction for account, transaction in found if account in allowed and transaction}
    others = [transaction for account, transaction in found if account not in allowed]
    if any(t not in wanted for t in others):
        raise _bad("Buxfer's file has transactions from an account that wasn't asked for")
    return len(others)


FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
PLAIN_NUMBER = re.compile(r"[+-]?(\d[\d,]*(\.\d*)?|\.\d+)", re.ASCII)


def check_csv(data, start, end, allowed):
    """allowed: the names of the accounts asked for."""
    try:
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig", "replace"), newline=""), strict=True))
    except csv.Error:
        raise _bad("Buxfer's file isn't a complete CSV") from None
    head = rows[0] if rows else []
    if any(column not in head for column in ("ID", "Date", "Amount", "Account")):
        raise _bad("Buxfer didn't return a CSV of transactions")
    rows = [row for row in rows[1:] if row]
    if any(len(row) != len(head) for row in rows):
        raise _bad("Buxfer's file has a row that's cut short or has too many columns")
    at = {column: head.index(column) for column in ("ID", "Date", "Account")}
    for row in rows:
        _check_date(row[at["Date"]].strip(), start, end)
    found = [(row[at["Account"]].strip(), row[at["ID"]].strip()) for row in rows]
    formulas = sum(cell.startswith(FORMULA_STARTS) and not PLAIN_NUMBER.fullmatch(cell) for row in rows for cell in row)
    return Contents(len(rows), _check_accounts(found, allowed), formulas, frozenset(a for a, _ in found))


# Buxfer writes OFX 1.x: a tag that holds a value isn't closed, one that holds other tags is
OFX_TAG = re.compile(r"<(/?[A-Z0-9.]+)>([^<\r\n]*)", re.I)


def check_ofx(data, start, end, allowed):
    """allowed: the ids of the accounts asked for."""
    text = data.decode("utf-8", "replace").strip()
    if not re.match(r"[^<]*(<\?[^<]*)*<OFX>", text, re.I):
        raise _bad("Buxfer didn't return an OFX file")
    if not text.upper().endswith("</OFX>"):
        raise _bad("Buxfer's file is cut short")
    account, record, found = "", None, []
    for m in OFX_TAG.finditer(text):
        tag, value = m[1].upper(), m[2].strip()
        if tag in ("STMTRS", "CCSTMTRS"):
            account = ""
        elif tag == "STMTTRN":
            record = {}
        elif tag == "/STMTTRN" and record is not None:
            day = record.get("DTPOSTED", "")[:8]  # then a time, and an offset that varies
            _check_date(f"{day[:4]}-{day[4:6]}-{day[6:]}", start, end)
            found.append((account, record.get("FITID", "")))
            record = None
        elif record is not None:
            record.setdefault(tag, value)
        elif tag == "ACCTID":
            account = value
    return Contents(len(found), _check_accounts(found, allowed), accounts=frozenset(a for a, _ in found))


def check_qif(data, start, end, allowed):
    """It names no accounts, so allowed can't be checked."""
    lines = data.decode("utf-8", "replace").splitlines()
    if not lines or not lines[0].startswith("!Type"):
        raise _bad("Buxfer didn't return a QIF file")
    rows, record = 0, []
    for line in lines[1:]:
        if line.strip() != "^":
            record.append(line)
            continue
        # The first D line only: a memo's own line break could start another
        _check_date(next((x[1:].strip() for x in record if x.startswith("D")), ""), start, end)
        rows, record = rows + 1, []
    if any(x.strip() for x in record):
        raise _bad("Buxfer's file is cut short")
    return Contents(rows)


CHECKS = {"csv": check_csv, "ofx": check_ofx, "qif": check_qif}
