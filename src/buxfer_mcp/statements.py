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
    problem = f"{kind.upper()} files can name other accounts"
    if kind in CHECKS:
        text = _text(data)
        # NUL: text in UTF-16, which the checks would pass unread. The others may end a line for Buxfer, but not here
        problem = ("it has characters that a plain text file doesn't have" if HIDDEN & set(text)
                   else CHECKS[kind](text, others))
    if problem:
        raise PolicyError(f"With BUXFER_WRITE_ACCOUNTS set, this file can't be uploaded: {problem}. Nothing was uploaded. "
                          f"The person can upload it on Buxfer's website ({HOW_TO}).")


HIDDEN = {chr(c) for c in range(32)} - set("\t\r\n") | set("\x85\u2028\u2029")


def _text(data):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1").replace("\xef\xbb\xbf", "\ufeff")
    return text.lstrip("\ufeff \t\r\n").removesuffix("\x1a")  # old programs end a file with Ctrl-Z


def _lines(text):
    return [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]


def _csv(text, others):
    if (text[:1] in ("<", "{", "[") or re.search("ofxheader|<ofx", text, re.I)
            or any(line.startswith("!") or line == "^" for line in _lines(text))):
        return "it doesn't look like a CSV"
    return ""


def _qif(text, others):
    lines = _lines(text)
    headers = [line.replace(" ", "").lower() in QIF_TYPES for line in lines]
    if not any(headers[:1]):
        return "a QIF file must start with !Type:Bank, !Type:Cash or !Type:CCard"
    rows = [line for line, header in zip(lines, headers) if not header]
    if any(line[0].upper() not in QIF_FIELDS or "^" in line and line != "^" for line in rows):
        return ("a QIF file may only have the lines D, T, U, P, M, N, C, A, L and ^, as others can name another account, "
                "and ^ only on a line of its own. Leave out split lines (S, E, $)")
    names = {str(o).strip().lower() for o in others}
    if "[" in text or "]" in text or any(line[0].upper() == "L" and line[1:].strip().lower() in names for line in rows):
        return ("a QIF file may not have a category (L line) with the name of an account, nor square brackets anywhere, as "
                "both can make a row a transfer. Without them it's an ordinary expense or income")
    return ""


def _ofx(text, others):
    tags = [t.upper() for t in re.findall(r"<\s*([^\s<>/]+)", text)]
    if not re.match(r"ofxheader|<\?xml|<\?ofx|<ofx>", text, re.I) or "OFX" not in tags or "!ENTITY" in tags:
        return "it doesn't look like an OFX file"
    if tags.count("ACCTID") > 1:
        return "it holds more than one account's statement. Upload one file for each account"
    if any("ACCT" in t and t not in OFX_ACCOUNT_TAGS for t in tags):
        return "it names another account, such as the other side of a transfer"
    return ""


CHECKS = {"csv": _csv, "qif": _qif, "ofx": _ofx}
