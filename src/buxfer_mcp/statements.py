"""Statement files while accounts are limited: which ones can't name an account other than the one they're uploaded to."""
import re

from .write_policy import HOW_TO, PolicyError

ENDINGS = {".ofx": "ofx", ".qfx": "ofx", ".csv": "csv", ".qif": "qif", ".iif": "iif", ".json": "json"}
QIF_TYPES = ("!type:bank", "!type:cash", "!type:ccard")
QIF_FIELDS = "DTUPMNCAL^"  # date, amount (twice), payee, memo, number, cleared, address, category, end of the row
OFX_ACCOUNT_TAGS = {"BANKACCTFROM", "CCACCTFROM", "ACCTID", "ACCTTYPE", "ACCTKEY"}


def kind_of(name, kind):
    """The format to check a file as, and to tell Buxfer: never auto, or Buxfer could read it as another one."""
    return next(k for end, k in ENDINGS.items() if name.lower().endswith(end)) if kind == "auto" else kind


def check(kind, data, others):
    """Raise PolicyError unless nothing in this file can name another account. others: the names of the accounts it
    isn't uploaded to."""
    problem = "" if kind in CHECKS else f"{kind.upper()} files can name other accounts"
    if not problem:
        # Text in UTF-16 would pass the checks below unread. Any other encoding keeps the characters they look for
        problem = ("it isn't plain text in UTF-8 or a similar encoding" if b"\0" in data
                   else CHECKS[kind](data.decode("latin-1").removeprefix("\xef\xbb\xbf"), others))
    if problem:
        raise PolicyError(f"With BUXFER_WRITE_ACCOUNTS set, this file can't be uploaded: {problem}. Nothing was uploaded. "
                          f"The person can upload it on Buxfer's website ({HOW_TO}).")


def _lines(text):
    return [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]


def _csv(text, others):
    if any(line.startswith("!") for line in _lines(text)) or text.lstrip()[:1] in ("<", "{", "["):
        return "it doesn't look like a CSV"
    return ""


def _qif(text, others):
    lines = _lines(text)
    if not lines or lines[0].lower() not in QIF_TYPES:
        return "a QIF file must start with !Type:Bank, !Type:Cash or !Type:CCard"
    if any(line[0].upper() not in QIF_FIELDS for line in lines[1:]):
        return ("a QIF file may only have the lines D, T, U, P, M, N, C, A, L and ^, as others can name another account. "
                "Leaving out the split lines (S, E, $) makes it fit")
    names = {str(o).strip().lower() for o in others}
    categories = [line[1:].strip().lower() for line in lines[1:] if line[0].upper() == "L"]
    if any("[" in c or "]" in c or c in names for c in categories):
        return ("a category (L line) names an account, which makes the row a transfer. Without that line it's an ordinary "
                "expense or income, whose other account can be set with save_transaction")
    return ""


def _ofx(text, others):
    tags = [t.upper() for t in re.findall(r"<\s*([^\s<>/]+)", text)]
    if "OFX" not in tags or "!ENTITY" in tags:
        return "it doesn't look like an OFX file"
    if tags.count("ACCTID") > 1:
        return "it holds more than one account's statement. Upload one file for each account"
    if any("ACCT" in t and t not in OFX_ACCOUNT_TAGS for t in tags):
        return "it names another account, such as the other side of a transfer"
    return ""


CHECKS = {"csv": _csv, "qif": _qif, "ofx": _ofx}
