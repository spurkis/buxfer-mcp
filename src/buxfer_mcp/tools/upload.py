"""Statements: upload_statement."""
import os
import re

from .. import apix, audit, forms, inputs, pages, statements, write_policy, writes
from ..app import WRITE, logger, tool
from ..formatting import Problem, answer, quote, word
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
    await check_policy({account_id})
    tags_limited = write_policy.allowed_tags() is not None
    if tags_limited and "tags" in columns:
        raise write_policy.PolicyError("With BUXFER_WRITE_TAGS set, tags can't be imported from a file "
                                       f"({write_policy.HOW_TO}). Nothing was uploaded. Use ignore for that column.")

    if not write_policy.all_accounts_allowed():
        if "type" in columns:
            raise write_policy.PolicyError("With BUXFER_WRITE_ACCOUNTS set, a CSV's type column can't be imported, as the "
                                           f"server can't check what it does ({write_policy.HOW_TO}). Nothing was uploaded. Use ignore for that "
                                           "column, and debit and credit or a signed amount for the direction.")
        others = [a for a in await apix.fetch_items("accounts") if str(a.get("id")) != str(account_id)]
        kind = statements.kind_of(name, kind)
        statements.check(kind, data, [a.get(k) for a in others for k in ("id", "name")])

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
    if is_csv or tags_limited:  # tags_limited: a CSV under another name could use a saved map with a tags column
        # A saved map makes Buxfer skip the column map and can import nothing; always see it
        fields.pop("shouldUsePreviousFieldMap", None)
    fields.update({"accountId": str(account_id), "uploadType": kind, "uploadId": upload_id})
    audit.write(account=str(account_id), before={"file": name})
    try:
        body = await apix.post_form_body(action, token, fields)
    except apix.UnsureError:
        raise
    except apix.BuxferError as e:
        raise apix.BuxferError("the file was staged, but Buxfer refused the Upload dialog", e.rows) from None
    map_action, mapping = forms.parse_form(body.get("html"))
    if is_csv and not any(k.startswith("field-") for k in mapping):
        # Buxfer didn't ask for a column map; say what it answered so the flow can be fixed
        script = pages.upload._redact(str(body.get("script") or ""))[:300]
        logger.info("CSV upload: no column map in Buxfer's reply")
        form_path = (map_action or "none").split("?")[0]  # the query holds an auth token: never show it
        reply = [f"Reply: form {quote(form_path)} with fields "
                 + (quote(", ".join(sorted(k for k in mapping if k and k != "__authToken"))) if mapping else "none")
                 + (f"; script {quote(script)}" if script else "")]
        csv_note = "ℹ️ Buxfer didn't ask for a CSV column map. The data has its reply."
    else:
        csv_note, reply = "", []
    if any(k.startswith("field-") for k in mapping):
        # CSV: Buxfer asks how to read the columns
        formats = forms.parse_form_options(body.get("html")).get("dateFormat", [])
        labels = {v: (l or v) for v, l in formats}
        if not columns:
            audit.nothing_written()
            chosen = labels.get(mapping.get("dateFormat")) or ("" if labels else mapping.get("dateFormat"))
            suggested = [f"• {line}" for line in csv_map_lines(mapping)]
            type_note = ("" if write_policy.all_accounts_allowed() else
                         " Use ignore for a type column: BUXFER_WRITE_ACCOUNTS is set, so it can't be imported.")
            suggested.append(f"• date format: {quote(chosen) if chosen else '(not set)'}"
                             + (f" (choices: {quoted(labels.values())})" if labels else ""))
            if not labels:
                suggested.append(date_format_hint(body.get("html")))
            as_csv = "" if is_csv else "upload_type csv (Buxfer reads this file as a CSV), "
            return answer("ℹ️ Nothing was imported yet: Buxfer needs to know what each CSV column holds. It suggests:",
                          suggested, f"Call again with {as_csv}csv_columns (a list in column order, e.g. ['date', 'description', 'amount', 'ignore']) "
                          f"and date_format (one of the choices) if it's wrong.{type_note}")
        n_cols = len([k for k in mapping if k.startswith("field-")])
        if len(columns) != n_cols:
            raise Problem(f"csv_columns names {len(columns)} columns, but the file has {n_cols}; nothing was imported")
        for n, c in enumerate(columns):
            mapping[f"field-{n}"] = CSV_COLUMNS[c]
        if not date_format and formats and mapping.get("dateFormat") not in labels:
            raise Problem("Buxfer can't tell the dates' format: give date_format, one of its choices; nothing was imported",
                          [f"Choices: {quoted(labels.values())}"])
        if date_format:
            match = [v for v, l in formats if date_format.strip().lower() in (v.lower(), (l or "").lower())]
            if formats and not match:
                raise Problem(f"date_format {date_format!r} isn't one of Buxfer's choices; nothing was imported",
                              [f"Choices: {quoted(labels.values())}"])
            mapping["dateFormat"] = match[0] if match else date_format
        mapping = {k: v for k, v in mapping.items() if k}
        mapping.pop("shouldCreateReminder", None)
        if tags_limited:
            mapping.pop("shouldImportTags", None)
        mapping.update({"accountId": str(account_id), "uploadId": upload_id})
        body = await apix.post_form_body(action, body.get("authToken") or token, mapping)
    try:
        after = await apix.fetch_total({"accountId": account_id})
        more = await apix.fetch_total(reconciled) - reconciled_before if watch else 0
    except Exception as e:
        return writes.unchecked(e, "See what was imported with list_transactions first.")
    added = after - before
    audit.done(added=added, matches=more <= 0)
    warning = (f"⚠️ The account has {more} more Reconciled transaction{'s' if more != 1 else ''} than before the upload, although "
               f"{write_policy.ALLOW_RECONCILE} is no. The file, or a rule in Buxfer, may have set that. Tell the person, "
               "so they can check." if more > 0 else "")
    # fetch_total has no keywords, so Buxfer leaves future rows out of every count here
    future_note = ("ℹ️ The MCP server's own count" + (", and the check for new Reconciled ones," if watch else "") + " can't see transactions dated "
                   "after today. If the file has future dates, look for those rows with list_transactions and `keywords`.")
    # After an OFX upload mesg is empty, and the result is only in the reply's page content
    msg = str(body.get("mesg") or "").strip() or pages.upload.status_message(body.get("html"))
    text = f"{'⚠️' if warning else '✅'} Uploaded {quote(name)} to account {account_id} (website): {added} new transaction{'s' if added != 1 else ''} in the account ({before:,} → {after:,})."
    return answer(text, ([f"Buxfer says: {quote(msg)}"] if msg else []) + reply, warning, csv_note, future_note, "ℹ️ The MCP server asked Buxfer not to import tags from the file, because BUXFER_WRITE_TAGS is set." if tags_limited else "", "Rows already in the account are matched, not added again" + (", though Buxfer's own number can count them as new" if msg else "") + ". Buxfer's rules may have tagged the new ones; review them with list_transactions.")

@tool(name="upload_statement", title="Upload a statement", annotations=WRITE)
async def upload_statement(
        account_id: inputs.about(str, "From list_accounts. Or give account_name") = "",
        account_name: inputs.about(str, "Instead of account_id") = "",
        file_path: inputs.about(str, "A file on the computer running this server") = "",
        content: inputs.about(str, "The file's text, instead of file_path") = "",
        file_name: inputs.about(str, "With content, e.g. 'statement.ofx'") = "",
        upload_type: inputs.about(inputs.UploadType, "auto: from the file") = "auto",
        csv_columns: inputs.about(inputs.Columns, "The role of each column of a CSV, in order") = [],
        date_format: inputs.about(str, "For a CSV, if needed, e.g. 'MM/DD/YYYY'") = "",
) -> str:
    """Upload a bank statement (OFX/QFX, CSV, QIF, IIF or JSON) into one Buxfer account, like Buxfer's Upload button. Give the account, and the file as file_path, or as content with file_name. Rows already in the account are matched, not duplicated. A CSV takes two calls: the first returns Buxfer's suggested column map and imports nothing; call again with csv_columns. The answer gives how many transactions were added, not counting any dated after today."""
    logger.info("Uploading a statement")
    return await writes.save(lambda: website_upload(account_id, account_name, upload_type, file_path, content, file_name,
                                                    joined(csv_columns), date_format), "uploading a statement")
