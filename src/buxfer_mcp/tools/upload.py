"""Statements: upload_statement."""
import os
import re

from .. import apix, audit, forms, inputs, pages, statements, write_policy, writes
from ..app import WRITE, logger, tool
from ..formatting import Problem, answer, explain_sent, quote, word
from ..inputs import joined
from ..website import find_by_name
from ..writes import check_policy

# === UPLOAD: a statement file into one account, on the website ===

UPLOAD_TYPES = ("auto", "ofx", "qfx", "csv", "qif", "iif", "json")
UPLOAD_ENDINGS = (".ofx", ".qfx", ".csv", ".qif", ".iif", ".json")
UPLOAD_MAX = 5 * 1024 * 1024
CSV_COLUMNS = {"date": "1", "description": "2", "amount": "3", "tags": "4", "debit": "5", "credit": "6",
               "balance": "7", "type": "8", "memo": "9", "ignore": "-1", "": "-1"}
CSV_NAMES = {v: k for k, v in CSV_COLUMNS.items() if k}

def check_ending(name):
    """Only statement files, so a mistaken or tricked call can't send Buxfer some other file."""
    if not name.lower().endswith(UPLOAD_ENDINGS):
        raise Problem(f"Only statement files can be uploaded: the name must end in {', '.join(UPLOAD_ENDINGS)}")

def read_statement(file_path, content, file_name):
    """(name, bytes) of the statement, from a path on this computer or from the text given."""
    if file_path and content:
        raise Problem("Give file_path or content, not both")
    if file_path:
        path = os.path.expanduser(file_path)
        check_ending(path)
        check_ending(os.path.realpath(path))  # a link called .csv can point at any file
        if not os.path.isfile(path):
            raise Problem(f"No file at {quote(file_path)} on the computer running the Buxfer server")
        if os.path.getsize(path) > UPLOAD_MAX:
            raise Problem("The file is over 5 MB")
        with open(path, "rb") as fh:
            return os.path.basename(path), fh.read()
    if content:
        data = content.encode("utf-8")
        if len(data) > UPLOAD_MAX:
            raise Problem("The content is over 5 MB")
        if not file_name:
            raise Problem("Give file_name (e.g. statement.ofx) with content, so Buxfer knows the format")
        check_ending(file_name)
        return os.path.basename(file_name), data
    raise Problem("Give file_path (a file on the computer running the Buxfer server) or content")

def date_format_hint(html):
    """Buxfer's date-format control when it isn't a plain select: the HTML around it, for diagnosis, as a line for the block."""
    html = html or ""
    i = html.find("dateFormat")
    if i < 0:
        return "• no date-format control found"
    snippet = re.sub(r"\s+", " ", html[max(0, i - 300): i + 900])
    return f"• date-format control, raw: {quote(pages.upload._redact(snippet, 1200))}"

def quoted(texts):
    return ", ".join(map(quote, texts))

def pick_date_format(date_format, formats):
    """The value of the choice in Buxfer's dateFormat menu that the person named."""
    match = [v for v, l in formats if date_format.strip().lower() in (v.lower(), (l or "").lower())]
    if formats and not match:
        audit.nothing_written()
        raise Problem(f"date_format {date_format!r} isn't one of Buxfer's choices; nothing was imported",
                      [f"Choices: {quoted(l or v for v, l in formats)}"])
    return match[0] if match else date_format

def year_first(formats):
    """The choice with the date's parts in the order of an OFX file's dates (YYYYMMDD), or None unless there's just one."""
    match = [v for v, l in formats if re.fullmatch(r"y+m+d+", re.sub(r"[^a-z]", "", (l or v).lower()))]
    return match[0] if len(match) == 1 else None

def reply_lines(body):
    """Buxfer's reply, for an answer that must say what it was: its form, field names and script, without values."""
    action, fields = forms.parse_form(body.get("html"))
    path = (action or "none").split("?")[0]  # the query holds an auth token: never show it
    script = pages.upload._redact(str(body.get("script") or ""))[:300]
    return [f"Reply: form {quote(path)} with fields "
            + (quote(", ".join(sorted(k for k in fields if k and k != "__authToken"))) if fields else "none")
            + (f"; script {quote(script)}" if script else "")]

def asks_more(body):
    """Whether Buxfer answered with another upload form: a question, so nothing is imported yet. Its answer to a finished
    upload also holds a form, but one that searches the account's transactions."""
    return (forms.parse_form(body.get("html"))[0] or "").split("?")[0] == "/w/upload"

def csv_map_lines(fields):
    cols = sorted((int(k[6:]), v) for k, v in fields.items() if k.startswith("field-") and k[6:].isdigit())
    return [f"column {n + 1}: {CSV_NAMES.get(str(v)) or (word(v) if v else '(not set)')}" for n, v in cols]

async def website_upload(account_id, account_name, upload_type, file_path, content, file_name, csv_columns, date_format):
    if account_name:
        if account_id:
            raise Problem("Give account_id or account_name, not both")
        account_id = str(find_by_name(await apix.fetch_items("accounts"), account_name, "account"))
    if not account_id:
        raise Problem("Give account_id or account_name: the account the statement belongs to")
    kind = (upload_type or "auto").lower()
    if kind not in UPLOAD_TYPES:
        raise Problem(f"upload_type must be one of {', '.join(UPLOAD_TYPES)}")
    if kind == "qfx":
        kind = "ofx"
    name, data = read_statement(file_path, content, file_name)
    is_csv = kind == "csv" or (kind == "auto" and name.lower().endswith(".csv"))
    columns = [c.strip().lower() for c in csv_columns.split(",")] if csv_columns else []
    bad = [c for c in columns if c not in CSV_COLUMNS]
    if bad:
        raise Problem(f"csv_columns: unknown {', '.join(repr(b) for b in bad)}; use {', '.join(k for k in CSV_COLUMNS if k)}")
    if columns and not is_csv:
        raise Problem("csv_columns only applies to CSV files")
    is_ofx = kind == "ofx" or (kind == "auto" and name.lower().endswith((".ofx", ".qfx")))
    if date_format and is_ofx:
        raise Problem("date_format doesn't apply to OFX and QFX files: their dates are always year, month, day. "
                      "Leave it out, or give upload_type if the file is another kind. Nothing was uploaded")
    await check_policy({account_id})
    tags_limited = write_policy.allowed_tags() is not None
    if tags_limited and "tags" in columns:
        raise write_policy.PolicyError("With BUXFER_WRITE_TAGS set, tags can't be imported from a file "
                                       f"({write_policy.HOW_TO}). Nothing was uploaded. Use ignore for that column.")

    if not write_policy.all_accounts_allowed():
        others = [a.get("name") for a in await apix.fetch_items("accounts") if str(a.get("id")) != str(account_id)]
        kind = statements.kind_of(name, kind)
        statements.check(kind, data, others)

    before = await apix.fetch_total({"accountId": account_id})
    # A file might carry a status, which the server doesn't look for, so count what came out of it
    reconciled = {"accountId": account_id, "status": "reconciled"}
    watch = not write_policy.reconcile_allowed()
    reconciled_before = await apix.fetch_total(reconciled) if watch else 0
    upload_id = await pages.upload.upload_file(name, data)
    token, action, fields = await apix.get_form("/upload", {"accountId": account_id})
    if action != "/w/upload" or "uploadId" in fields and fields["uploadId"]:
        raise apix.BuxferError("Buxfer's upload dialog wasn't as expected; nothing was imported")
    if str(fields.get("accountId")) != str(account_id):
        raise apix.BuxferError("Buxfer's upload dialog is for another account; nothing was imported")
    fields = {k: v for k, v in fields.items() if k}
    fields.pop("shouldCreateReminder", None)  # never make repeating transactions from a statement
    if tags_limited:
        fields.pop("shouldImportTags", None)  # the file's tags can't be checked against the limit
    if is_csv or tags_limited or not write_policy.all_accounts_allowed():
        # limits: a CSV under another name could use a saved map that no one here has seen
        # A saved map makes Buxfer skip the column map and can import nothing; always see it
        fields.pop("shouldUsePreviousFieldMap", None)
    fields.update({"accountId": str(account_id), "uploadType": kind, "uploadId": upload_id})

    async def answer_form(answers):
        """Send Buxfer's own question about the file back, answered."""
        answers = {k: v for k, v in answers.items() if k}
        answers.pop("shouldCreateReminder", None)
        if tags_limited:
            answers.pop("shouldImportTags", None)
        answers.pop("shouldUsePreviousFieldMap", None)  # it's answered here, not from a map saved earlier
        answers.update({"accountId": str(account_id), "uploadId": upload_id})
        if kind != "auto":
            answers["uploadType"] = kind  # the format the file was checked as, whatever the reply says
        return await apix.post_form_body(action, body.get("authToken") or token, answers)

    audit.write(account=str(account_id), before={"file": name})
    try:
        body = await apix.post_form_body(action, token, fields)
    except apix.UnsureError:
        raise
    except apix.BuxferError as e:
        raise apix.BuxferError("the file was staged, but Buxfer refused the Upload dialog", e.rows) from None
    _, mapping = forms.parse_form(body.get("html"))
    if is_csv and not any(k.startswith("field-") for k in mapping):
        # Buxfer didn't ask for a column map; say what it answered so the flow can be fixed
        logger.info("CSV upload: no column map in Buxfer's reply")
        reply = reply_lines(body)
        csv_note = "ℹ️ Buxfer didn't ask for a CSV column map. The data has its reply."
    else:
        csv_note, reply = "", []
    formats = forms.parse_form_options(body.get("html")).get("dateFormat", [])
    labels = {v: (l or v) for v, l in formats}
    format_used, date_note = False, ""
    if any(k.startswith("field-") for k in mapping):
        # CSV: Buxfer asks how to read the columns
        if not columns:
            audit.nothing_written()
            chosen = labels.get(mapping.get("dateFormat")) or ("" if labels else mapping.get("dateFormat"))
            suggested = [f"• {line}" for line in csv_map_lines(mapping)]
            suggested.append(f"• date format: {quote(chosen) if chosen else '(not set)'}"
                             + (f" (choices: {quoted(labels.values())})" if labels else ""))
            if not labels:
                suggested.append(date_format_hint(body.get("html")))
            as_csv = "" if is_csv else "upload_type csv (Buxfer reads this file as a CSV), "
            return answer("ℹ️ Nothing was imported yet: Buxfer needs to know what each CSV column holds. It suggests:",
                          suggested, f"Call again with {as_csv}csv_columns (a list in column order, e.g. ['date', 'description', 'amount', 'ignore']) "
                          "and date_format (one of the choices) if it's wrong.")
        n_cols = len([k for k in mapping if k.startswith("field-")])
        if len(columns) != n_cols:
            raise Problem(f"csv_columns names {len(columns)} columns, but the file has {n_cols}; nothing was imported")
        for n, c in enumerate(columns):
            mapping[f"field-{n}"] = CSV_COLUMNS[c]
        if not date_format and formats and mapping.get("dateFormat") not in labels:
            raise Problem("Buxfer can't tell the dates' format: give date_format, one of its choices; nothing was imported",
                          [f"Choices: {quoted(labels.values())}"])
        if date_format:
            mapping["dateFormat"], format_used = pick_date_format(date_format, formats), True
        body = await answer_form(mapping)
    elif "dateFormat" in mapping and asks_more(body):
        # Every date in the file can be read two ways (5 October or 10 May), so Buxfer asks, and imports nothing until told
        chosen = pick_date_format(date_format, formats) if date_format else year_first(formats) if is_ofx else None
        if not chosen:
            audit.nothing_written()
            if is_ofx:
                raise Problem("Buxfer asked how to read the file's dates, and year, month, day isn't one of its choices; "
                              "nothing was imported. If the file isn't really OFX, give its upload_type", [f"Choices: {quoted(labels.values())}"])
            return answer("ℹ️ Nothing was imported yet: Buxfer can't tell which part of the file's dates is the day and which "
                          "is the month.", [f"Choices: {quoted(labels.values())}"] if labels else [date_format_hint(body.get("html"))],
                          "Call again with date_format, one of the choices. If the file doesn't show which one is right, ask the "
                          "person: a wrong choice swaps days and months.")
        mapping["dateFormat"], format_used = chosen, bool(date_format)
        if is_ofx:
            date_note = ("ℹ️ Buxfer asked how to read the file's dates, and the MCP server answered year, month, day, the order "
                         "OFX files use.")
        body = await answer_form(mapping)
    # After an upload mesg is empty, and the result is only in the reply's page content. Text in mesg may be a problem
    result = pages.upload.status_message(body.get("html"))
    msg = str(body.get("mesg") or "").strip() or result
    doubt = "" if result and not asks_more(body) else ("Buxfer answered with another question instead of a result" if asks_more(body)
                                                       else "Buxfer's reply had no result that the MCP server could read")
    not_confirmed = f"⚠️ The import of {quote(name)} to account {account_id} isn't confirmed: {doubt}."
    look = "Tell the person, and look with list_transactions before trying again."
    said = [f"Buxfer says: {quote(msg)}"] if msg else []
    if doubt:
        reply = reply_lines(body)
    unused = ("⚠️ date_format wasn't used, as Buxfer didn't ask for one. Check the new transactions' dates."
              if date_format and not format_used else "")
    try:
        after = await apix.fetch_total({"accountId": account_id})
        more = await apix.fetch_total(reconciled) - reconciled_before if watch else 0
    except Exception as e:
        if not doubt:
            return writes.unchecked(e, "See what was imported with list_transactions first.", (), unused, date_note)
        audit.done(matches=False)
        logger.warning(f"Read-back failed: {type(e).__name__}")
        why, own = explain_sent(e)
        return answer(f"{not_confirmed} The account's transactions couldn't be counted either: {why}\n\n{look}",
                      [*said, *reply, *own], unused, date_note)
    added = after - before
    audit.done(added=added, matches=not doubt and more <= 0)
    warning = (f"⚠️ The account has {more} more Reconciled transaction{'s' if more != 1 else ''} than before the upload, although "
               f"{write_policy.ALLOW_RECONCILE} is no. The file, or a rule in Buxfer, may have set that. Tell the person, "
               "so they can check." if more > 0 else "")
    # Live 2026-12-27, twice: money out came in as money in, and the reply said nothing
    type_note = ("⚠️ The file has the word 'transfer'. If that's a row's type, Buxfer may have saved the transfer in the wrong "
                 "direction (money out as money in), and without its other account. Check those rows with list_transactions, "
                 "and tell the person about any that are wrong."
                 if "type" in columns and b"transfer" in data.replace(b"\0", b"").lower() else "")
    # fetch_total has no keywords, so Buxfer leaves future rows out of every count here
    future_note = ("ℹ️ The MCP server's own count" + (", and the check for new Reconciled ones," if watch else "") + " can't see transactions dated "
                   "after today. If the file has future dates, look for those rows with list_transactions and `keywords`.")
    count = f"{added} new transaction{'s' if added != 1 else ''} in the account ({before:,} → {after:,})."
    text = (f"{not_confirmed} The MCP server counts {count} {look}" if doubt else
            f"{'⚠️' if warning else '✅'} Uploaded {quote(name)} to account {account_id} (website): {count}")
    matched = ("" if doubt else "Rows already in the account are matched, not added again" + (", though Buxfer's own number can count them as new" if msg else "")
               + ". Buxfer's rules may have tagged the new ones; review them with list_transactions.")
    return answer(text, said + reply, warning, unused, date_note, type_note, csv_note, future_note, "ℹ️ The MCP server asked Buxfer not to import tags from the file, because BUXFER_WRITE_TAGS is set." if tags_limited else "", matched)

@tool(name="upload_statement", title="Upload a statement", annotations=WRITE)
async def upload_statement(
        account_id: inputs.about(str, "From list_accounts. Or give account_name") = "",
        account_name: inputs.about(str, "Instead of account_id") = "",
        file_path: inputs.about(str, "A file on the computer running this server") = "",
        content: inputs.about(str, "The file's text, instead of file_path") = "",
        file_name: inputs.about(str, "With content, e.g. 'statement.ofx'") = "",
        upload_type: inputs.about(inputs.UploadType, "auto: from the file") = "auto",
        csv_columns: inputs.about(inputs.Columns, "The role of each column of a CSV, in order") = [],
        date_format: inputs.about(str, "How the file writes dates, if Buxfer asks, e.g. 'MM/DD/YYYY'. Not for OFX or QFX") = "",
) -> str:
    """Upload a bank statement (OFX/QFX, CSV, QIF, IIF or JSON) into one Buxfer account, like Buxfer's Upload button. Give the account, and the file as file_path, or as content with file_name. Rows already in the account are matched, not duplicated. A CSV takes two calls: the first returns Buxfer's suggested column map and imports nothing; call again with csv_columns. If Buxfer can't tell days from months in the dates, nothing is imported until you call again with date_format: when the file doesn't show which is right, ask the person. The answer gives how many transactions were added, not counting any dated after today."""
    logger.info("Uploading a statement")
    return await writes.save(lambda: website_upload(account_id, account_name, upload_type, file_path, content, file_name,
                                                    joined(csv_columns), date_format), "uploading a statement")
