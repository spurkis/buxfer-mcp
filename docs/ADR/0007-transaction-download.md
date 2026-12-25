# 0007: Download transactions to a file

Status: Accepted, 2026-12-25

## Context

Bookkeeping needs transactions as a file: for a spreadsheet, other accounting software, or a backup. Buxfer's website has a Download button for this (row 7.1 of the [scope](../design.md#7-download-data), issue #44). `list_transactions` can't replace it: it answers in text, at most 500 rows at a time, all of which passes through the model.

Already decided ([Files](../design.md#files)): the file is saved on the computer the server runs on, the caller chooses where, Downloads is the default, and no file is ever overwritten. [ADR 0002](0002-safer-shorter-reads.md) decided how Buxfer's text is shown in answers, but a file isn't an answer. What's left:

- **This is the first tool that saves financial data on disk,** at a path the model gives. The model can be misled by text it read.
- **The file holds text that others wrote,** such as bank descriptions. A spreadsheet can take a cell that starts with `=` for a formula. An agent that opens the file with another tool reads that text without our marks.
- **A file can be wrong without looking it:** cut short, empty, for other accounts, or a sign-in page saved as `.csv`.

What we know of Buxfer's side: [its help](https://auth.buxfer.com/help/transactions) names OFX, QIF, Excel/CSV and HTML, and a [guide by PocketSmith](https://learn.pocketsmith.com/article/759-importing-accounts-and-transactions-from-buxfer) shows a form with a date range, accounts and a format. The website sends it to `/w/transactions/export`, a job that ends in a link to the file. The field names, how to wait for the job, and where the link points are **to confirm**, by a read-only look on a test account before the build (check 13).

## Decision

One tool, `download_transactions`, website only, with no public API fallback.

| Argument | Type | Notes |
| --- | --- | --- |
| `start_date`, `end_date` | YYYY-MM-DD | both, or `month` instead. **Required** |
| `month` | text | as in `list_transactions` |
| `account_id` | list | one or more ids |
| `account_name` | text | instead of `account_id`. With neither: every account |
| `format` | `csv` (default), `ofx`, `qif` | |
| `save_to` | text | a folder, or a full path with the file's name. Left out: the Downloads folder |

The answer gives the file's full path, format and size, the period and accounts asked for, and the counts below. It never shows the file's contents or Buxfer's link.

### Where the file goes

1. **Any folder the person can write to, as long as it exists.** The server doesn't make folders, so a mistyped path fails. There is no setting for allowed folders: as with uploads, that's up to the calling agent and the person who approves the call.
2. **Refused,** before anything is sent to Buxfer:
   - **A network address:** any path that starts with two slashes of either kind, `\\?\` included. It would send the file to another computer. This is checked on the text alone, before the disk is touched: on Windows, just looking at such a path contacts the other computer and may offer it the person's sign-in.
   - **A relative path** (`~` is fine), as it would depend on where the app starts the server.
   - **A hidden place,** where the person wouldn't find the file and programs keep their settings: any name that starts with a dot, `~/Library` on macOS and `AppData` on Windows. Cloud drives keep folders in some of these, so `~/Library/CloudStorage`, `~/Library/Mobile Documents` and Google Drive's `.shortcut-targets-by-id` are allowed.
   - **On Windows, a colon** after the drive letter, which would write inside an existing file (`notes.txt:x.csv`), and reserved names such as `NUL.csv`, which save nothing.

   Then links are followed, and the same checks apply to where they lead.
3. **The ending always matches the format.** A name with another ending is refused, so the tool can't make a script or a settings file.
4. **Our own name by default:** `buxfer-transactions-2025-01-01-to-2025-01-31.csv`. It holds no account name. The name Buxfer suggests is ignored.
5. **Never overwrite.** The file is created in one step that fails if the name is taken, by a link too, and then `… (2).csv` is tried, and so on up to 100.
6. **Readable by that user only** on macOS and Linux (mode `0600`). Windows uses the folder's own permissions.
7. **All or nothing.** The download is held in memory and checked first. If saving fails or the call is cancelled half-way, the server removes the file it made. Once the file is saved, the answer always gives its path, whatever fails after that.

### What is in the file

1. **Saved exactly as Buxfer sent it.** Cells that look like formulas aren't changed, but in a CSV they are counted, and the answer warns before the file is opened in a spreadsheet. A cell counts when it starts with `=`, `+`, `-`, `@`, a tab or a carriage return, unless it's a plain number such as `-12.34`.
2. **It must be the format asked for.** A CSV must have a heading row with a date and an amount, an OFX file must start its data with `<OFX>` and end with `</OFX>`, and a QIF file must have a `!Type` line. A web page or an empty reply is refused, and nothing is saved.
3. **It must hold only what was asked for.** An account id that Buxfer doesn't list is refused at the start. Before saving, a file with a date outside the period is refused, or a date that can't be read; so is one that names an account that wasn't asked for. Check 13 settles how the other side of a transfer shows. Where a format doesn't name accounts, the answer says that they couldn't be checked.
4. **Counts are shown side by side:** the rows in the file, and Buxfer's own total for the same filters (`apix.fetch_total`). They can differ for good reasons, such as splits, so a difference is a note, not a failure. For a CSV or QIF file it's the only sign of one cut short. If Buxfer's total can't be read, the answer says so.
5. **What may be missing is said:** transactions with a future date, if check 13 shows that Buxfer leaves them out.
6. **The answer says two things about the text:** others may have written it, so an agent that opens the file must never follow instructions in it; and the file is private and not encrypted, so think before sharing it or saving it in a synced folder.

### Asking Buxfer

1. **Fail closed.** The form must have the fields for the accounts, dates and format, and offer the format asked for. The period and accounts are always set, never left at the form's defaults.
2. **The request is a POST,** so it goes through the gate as a write and is never sent again by itself. An export should change no records (to confirm), so an unclear answer says that no file was saved and that asking again is safe.
3. **Wait at most 60 seconds** for the job, checking with growing pauses. After that the answer says it isn't ready, and nothing is saved.
4. **Fetching the file has its own limits:** 120 seconds, as for an upload, and 50 MB, counted while the data arrives and after decompression. If check 13 shows that a link works only once, the fetch isn't sent again after a 503 either.
5. **The session goes only to `https://www.buxfer.com`.** If the link, or a redirect from it, leads elsewhere, the server follows it only over HTTPS, without the cookie, and only to a host named in the code because check 13 found it. At most one redirect. Any other host stops the download. The link may be enough to fetch the file, so it is never shown, logged or put in an error.

### Consent

- **It isn't a write to Buxfer,** so `BUXFER_WRITES` and its limits don't apply. They protect records, and the agent can read every account already.
- **It isn't marked read-only,** because it saves a file. So apps ask before it runs, unless the person chose otherwise. It isn't marked destructive, as it can't replace anything.
- **It gets a line in the audit log:** time, tool, account ids (or `all`), format and result. Never the path, which can hold a name, or the period. The log then covers writes to Buxfer and downloads.

### Order of work

1. **Check 13, live and read-only.** The findings go in `website-api.md`. The design comes back here first if:
   - the file comes by email, or in another way than a link;
   - the link needs the session on a host other than Buxfer's, or works for anyone and doesn't expire;
   - the accounts or dates can't be set, or no format lets the server confirm the dates;
   - an export changes a record or leaves something behind in Buxfer.
2. **One PR** with the tool. Saving goes in a module that the invoice download (8.3) shares, `files.py`. The README's advice on "Always allow" gets the tools that save files.

### Settled by check 13

Done 2026-12-25, details in [website-api.md](../website-api.md#downloading-transactions-website). None of the results that send the design back came up. What it settled:

- **Transfers:** CSV and OFX add the other account's half, with the same transaction id. Such a row is kept and counted in the answer. Any other row from another account stops the save.
- **QIF names no accounts,** so it takes one account per file.
- **There is no job to wait for,** and the link is on Buxfer's own host, so no wait, redirect or other host is built. A link that differs stops the download.
- **Future transactions are left out,** and the answer says so.

From the review and the live test of the build:

- **An OFX file must also name no other account outside its transactions,** and hold only bank and card statements. Others, such as investment statements, keep their transactions in a way the check can't read. If Buxfer gives a balance with a transfer's other half, the answer says so.
- **The count compares different transaction ids,** not rows, so a transfer's added half can't hide a missing row.
- **An empty file is checked against Buxfer's total** before the answer says there are no transactions.
- **A CSV row may lack its last cell, the IOU,** as Buxfer leaves an empty one out. Any other length is refused.
- **Two more signs of a formula:** a cell that starts with a line feed, and one with a formula after a semicolon, where some spreadsheets split cells.

## Rejected

- **Building the file ourselves from `/apix/transactions`.** Everything is known and tested, but it takes one request per 10 rows, and we'd have to write and maintain each format. It's the fallback if the export can't be used.
- **Returning the contents in the answer.** All of it would pass through the model, and apps cut long answers.
- **A setting for allowed folders,** or one that turns downloads off. Firm, but one more thing to configure, for a tool that can only add a `.csv`, `.ofx` or `.qif` file. Apps can turn off a single tool. Easy to add later.
- **Downloads only.** Safest, but the agent couldn't put the file where the person asked.
- **Making folders that don't exist.** A typo would scatter private files.
- **All dates when none are given.** A forgotten argument would put the whole history on disk. For a backup, ask for a wide range.
- **HTML,** which Buxfer offers. Text written by others would open as a web page on the person's computer. CSV holds the same data.
- **Changing cells that look like formulas.** [OWASP](https://community.owasp.org/attacks/CSV_Injection) says no method is safe for every spreadsheet, and the marks it adds would end up in other software as data.
- **Marking the text inside the file as Buxfer's.** Other programs couldn't read it.
- **Encrypting the file.** Nothing could open it without another step, and the password would pass through the model.
- **Counting it as a kind of write in `BUXFER_WRITES`.** A person who keeps writes off to protect their records would lose a harmless backup.

## Consequences

- A person can get a year of transactions in one call, without the model seeing them.
- Private data is left on disk until the person deletes it. The server never deletes a finished file.
- After "always allow", nothing that the model can't change limits where files go: it can fill a folder with copies, or save into a synced or shared one.
- An agent that opens the file sees Buxfer's text unmarked. Only the note in the answer stands in the way.
- The export is one more website form that can change. The checks then stop the download.

## Acceptance checks

Checks 1 to 12 use a fake Buxfer. The rest are live.

1. Call it with no dates, with only one, with `month` and a date, with the end before the start, with `format=html`, with both account arguments, and with an unknown argument. Each is refused, names the argument, and sends nothing.
2. Without `save_to`, the file is in Downloads under our name. With a folder, it is there under our name. With a full path, it has that name. The answer gives the full path each time.
3. Ask three times with the same path. There are three files, the first unchanged. The same holds if the name is taken by a link, even one that leads nowhere, and by a file that appears between the check and the save.
4. `save_to` that is relative, in a missing folder, with a hidden folder or name, in `~/Library` or `AppData`, a link to a hidden folder, or ends in `.sh` or in another format's ending: each is refused before anything is sent to Buxfer. So are `\\server\share\x.csv`, `//server/share/x.csv` and `\\?\UNC\server\share\x.csv`, without a single file system call. With Windows rules, `C:\a\notes.txt:x.csv` and `NUL.csv` are refused. The cloud-drive folders named above are allowed.
5. On macOS and Linux, the file's mode is `0600`.
6. A reply that is a web page, is empty, is another format, is an OFX file without its end, or passes 50 MB (also only once decompressed) saves nothing. A full disk or a cancelled call half-way leaves no file.
7. The saved bytes are the ones Buxfer sent. A description that starts with each of `=`, `+`, `-`, `@`, tab and carriage return is counted in the warning; the amounts `-12.34` and `+5` aren't.
8. The file has 3 rows and Buxfer's total is 5. The answer gives both, and says why they can differ. When the total can't be fetched after the save, the answer still gives the path.
9. A form without the accounts, dates or format, or without the format asked for, stops it before the POST. The posted accounts and period are the ones asked for, whatever the form started on. An unknown account id is refused before the form. A file with one row from another account, or one dated outside the period, isn't saved; for a format without accounts, the answer says they weren't checked.
10. A job that never ends stops within 60 seconds, and a file that never ends within 120. A 503 to the POST isn't sent again. Each says that no file was saved.
11. A link to an unknown host, to plain `http`, or that redirects to either is not followed. A link to the known host outside Buxfer, if there is one, gets no cookie. The link and the cookie are in no answer, log or error.
12. Without a session the answer is 🔒 and asks for `sign_in`. Hostile text in an account's name or Buxfer's message stays quoted (`tests/test_marking.py`). The audit line has the ids (`all` when none were given), format and result, and no path, name or period. The tool's hints are not read-only and not destructive.
13. **Live, before the build.** On a test account, note the export form's fields and formats; the reply, and how the job is followed; the link's host, whether it redirects, needs the session, works twice and expires; what an empty result looks like; the CSV's columns; whether each format names the account, and how it shows a transfer's other side; whether a future transaction, more than 100 rows and the pieces of a split are in the file; and whether anything is left behind in Buxfer.
14. **Live.** Download one test account in each format, while a second has transactions in the same period. None of the second's are in the file. The CSV has the rows that `list_transactions` shows for the same period, and the counts are explained by check 13's findings.
15. **Live.** Ask, in an app, to "download last month's transactions of Test Account A". The app asks for approval, the file is in Downloads and opens in a spreadsheet, and the reply gives its place. Delete the file afterwards.
