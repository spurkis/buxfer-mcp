"""Checks on a file from Buxfer's transactions export, before it is saved: that it is the format asked for, and holds
only the dates and accounts asked for. See docs/ADR/0007-transaction-download.md, "What is in the file"."""
import csv
import datetime
import io
import re
from collections import Counter
from typing import NamedTuple

from .formatting import Problem


class Contents(NamedTuple):
    rows: int = 0
    transactions: int = 0    # different transaction ids: a transfer's two halves share one (QIF has none: its rows)
    other_halves: int = 0    # of those, the other account's side of a transfer that was asked for
    formulas: int = 0        # CSV cells that a spreadsheet could run
    accounts: frozenset = frozenset()  # the accounts with rows: names in a CSV, ids in an OFX file
    other_balance: bool = False  # an OFX file gives the balance of an account that wasn't asked for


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
    halves are one Buxfer transaction, with one id. So an id may have one row elsewhere, and then only one in the
    accounts asked for. Any other row stops the save. allowed None: every account was asked for."""
    if allowed is None:
        return 0
    wanted = Counter(transaction for account, transaction in found if account in allowed and transaction)
    others = Counter(transaction for account, transaction in found if account not in allowed)
    if any(n > 1 or wanted[transaction] != 1 for transaction, n in others.items()):
        raise _bad("Buxfer's file has transactions from an account that wasn't asked for")
    return len(others)


def _different(found):
    """How many transactions the rows are."""
    return len({transaction for _, transaction in found})


FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r", "\n")
PLAIN_NUMBER = re.compile(r"[+-]?(\d[\d,]*(\.\d*)?|\.\d+)", re.ASCII)


def _like_formula(cell):
    """Whether a spreadsheet could run it. One that splits at semicolons makes a cell of what follows each."""
    return any(part.startswith(FORMULA_STARTS) and not PLAIN_NUMBER.fullmatch(part) for part in cell.split(";"))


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
    # Buxfer leaves out an empty IOU, the last column, with its comma
    lengths = {len(head), len(head) - 1} if head[-1] == "IOU" else {len(head)}
    if any(len(row) not in lengths for row in rows):
        raise _bad("Buxfer's file has a row that's cut short or has too many columns")
    at = {column: head.index(column) for column in ("ID", "Date", "Account")}
    for row in rows:
        _check_date(row[at["Date"]].strip(), start, end)
    found = [(row[at["Account"]].strip(), row[at["ID"]].strip()) for row in rows]
    formulas = sum(_like_formula(cell) for row in rows for cell in row)
    return Contents(len(rows), _different(found), _check_accounts(found, allowed), formulas, frozenset(a for a, _ in found))


# Buxfer writes OFX 1.x: a tag that holds a value isn't closed, one that holds other tags is
OFX_TAG = re.compile(r"<(/?[A-Z0-9.]+)>([^<\r\n]*)", re.I)


def check_ofx(data, start, end, allowed):
    """allowed: the ids of the accounts asked for."""
    text = data.decode("utf-8", "replace").strip()
    if not re.match(r"[^<]*(<\?[^<]*)*<OFX>", text, re.I):
        raise _bad("Buxfer didn't return an OFX file")
    if not text.upper().endswith("</OFX>"):
        raise _bad("Buxfer's file is cut short")
    account, record, found, named, balances = "", None, [], set(), set()
    for m in OFX_TAG.finditer(text):
        tag, value = m[1].upper(), m[2].strip()
        if tag.endswith("STMTRS") and tag.strip("/") not in ("STMTRS", "CCSTMTRS"):
            raise _bad("Buxfer's file has a kind of statement that can't be checked, such as one for investments. "
                       "Try csv instead")
        if tag == "STMTTRN" and record is not None:
            raise _bad("Buxfer's file has a transaction inside another, so it couldn't be checked")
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
            named.add(account)
        elif tag == "BALAMT":
            balances.add(account)
    if record is not None:
        raise _bad("Buxfer's file is cut short")
    others = _check_accounts(found, allowed)
    with_rows = frozenset(a for a, _ in found)
    if allowed is not None and named - set(allowed) - with_rows:
        raise _bad("Buxfer's file names an account that wasn't asked for")
    return Contents(len(found), _different(found), others, accounts=with_rows,
                    other_balance=allowed is not None and bool(balances - set(allowed)))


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
    return Contents(rows, rows)


CHECKS = {"csv": check_csv, "ofx": check_ofx, "qif": check_qif}
