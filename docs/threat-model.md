# Threat model

What the server protects, who might attack it, what stops them, and which risks we accept. First version, 2026-12-23. Every review checks a change against it, and a full review of the server uses it before each release ([workflow.md](workflow.md)). Update it in the PR that changes a safeguard.

## What we protect

1. **The person's Buxfer records:** no unwanted change or loss, as they are the basis for bookkeeping.
2. **Their financial data:** seen only by the person, their agent and Buxfer.
3. **The credential:** the website session. It gives access to the account without this server. The password never reaches us.
4. **The person's say:** a yes must come from the person, not from text the agent read.

## How data flows

```text
Banks, payers, statement files --> Buxfer --> this server --> the app and its model --> the person
                                                 |                    |
                                       OS keychain, audit log     other tools
```

Trust changes at four places:

- **Buxfer to the server.** We trust Buxfer to hold the account, but not the text in it, much of which others wrote.
- **The server to the model.** The model can be talked into things, so what it asks for is a request and not the person's consent.
- **The model to the server.** Tool arguments may be wrong or planted.
- **The server to the computer.** We trust the person's user account and what runs in it.

## Threats

### Text that gives the agent orders

Anyone who can send the person money, or who names a merchant, can put words in a transaction. So can whoever makes a statement file. The agent reads them with write tools at hand.

| Threat | What answers it | What's left |
| --- | --- | --- |
| 1. A description tells the agent to change or delete records | Writes are off by default; `BUXFER_WRITES`, `BUXFER_WRITE_ACCOUNTS`, `BUXFER_WRITE_REPEATS` and `BUXFER_WRITE_TAGS` are limits the model can't change, the last one also for tags put on or taken off a transaction; a transaction whose accounts can't be read is refused while accounts are limited; renaming a tag must pass the tag limit for the tags under it as well, and the account limit for everything that has any of them; `BUXFER_ALLOW_DELETE=no` and `BUXFER_ALLOW_RECONCILE=no` rule out deletes and setting Reconciled, except that an upload is only checked afterwards; write tools set `destructiveHint`, so apps can ask each time; bulk writes ask in a dialog or are kept small. Buxfer's text is quoted, cleaned and marked as data | Marking can be beaten. If the person has chosen "always allow", only the limits stand in the way. With deletes off, an edit can still overwrite a record's fields or replace a rule. A rename, like a delete, can't check future-dated transactions, or split ones tagged as a whole, against the account limit. If Buxfer left out one account of a transfer between two, it would look like a one-sided transfer, and only the other would be checked. With reconciling off, an uploaded file, which the agent can write itself, might still bring in or change a transaction as Reconciled. QIF and IIF didn't when tried live; JSON and OFX are untested, and the server only warns when the account's Reconciled count rises |
| 2. A description tells the agent to send data out through another tool, such as web or mail | Marking, and the server's instructions. This server itself only talks to Buxfer | We can't control other tools. See accepted risk A |
| 3. A line break or hidden character fakes a record, our own notes, or a line in the confirmation dialog | Quoting, cleaning, and a random block id, in answers and in the dialog | Look-alike letters can still mislead a person |
| 4. Planted text ends up in a rule, which goes on changing new transactions | Rules are their own kind of write; with accounts limited, a rule must be limited to an allowed account by an `account =` filter and to expenses, income or refunds by a `transaction_type =` filter, both read back after saving, and may only name allowed accounts as a transfer's source or destination; an old rule must pass the same checks before it's replaced or deleted; with `BUXFER_ALLOW_RECONCILE=no`, a rule can't set Reconciled; the answer shows the rule as saved | A rule the person approves without reading. Rules already in Buxfer run whatever the settings say, on uploaded rows for example. A transfer's account goes to Buxfer by name, so its id is only confirmed after saving: names that look alike are refused first, and a wrong pick gets a warning, but by then the rule is active, and with `apply_to_past` has already changed past transactions |
| 5. A tricked call uploads the wrong file | Statement file types only, links followed and checked, 5 MB at most, and it goes only to the person's own Buxfer account. With accounts limited, a file that names another account, or whose format can't be checked for that, is refused before anything is sent ([Safeguards](design.md#safeguards-for-destructive-actions)) | A private `.json`, `.csv` or other file with a statement's ending could reach Buxfer. What Buxfer makes transactions of can then be read by the agent, even one that can't open files itself, and passed on (accepted risk A). It needs `transactions` writes on, and an account they're allowed in. The server doesn't check where the file comes from: limiting folders is the agent's job. An OFX file's own account number isn't checked: Buxfer ignored it in a test on accounts that aren't linked to a bank; linked ones are untested |

### Mistakes that damage records

| Threat | What answers it | What's left |
| --- | --- | --- |
| 6. A write is saved twice | Writes are never sent again; an unclear answer says it may have been saved; one save at a time; a new transaction is looked for, and when it isn't found the answer says how to look: by date if Buxfer can't search for its description, else by keyword | An agent that ignores the warning |
| 7. Buxfer changes a form, and a write does something else | Expected form fields and the address the form posts to are checked first, or nothing is sent; every write is read back | A change that keeps the form but alters its meaning, caught only by the read-back |
| 8. A list looks complete but isn't, so the agent adds a duplicate or reports wrong totals | Answers say when there are more, and where to go on; a list or count without keywords says that future transactions may be missing; arguments a tool doesn't know are refused, not ignored | Limits in Buxfer that we haven't found |
| 9. A write goes to the wrong record | Forms are checked to be for the record asked for; bulk writes check every record first | The agent picks the wrong id, and the person approves it |
| 20. A mistake in the config leaves a write limit off | Every tool refuses to run when a setting that starts with `BUXFER_WRITE` or `BUXFER_ALLOW` isn't a known one, when any other name that starts with `BUXFER` is within two letters of a setting, when an account, tag or repeat limit is empty or has `all` or `*` beside other entries, or when a `BUXFER_ALLOW_…` value isn't plainly yes or no | An unset limit allows everything, by choice, and so does a name that is further off (`BUXFER_TAGS`) or doesn't start with `BUXFER`. A value that names too much can't be noticed |
| 25. A transfer counts twice, as each account has its own copy | Before a transfer gets another account, `save_transaction` looks there for a likely copy, and saves nothing until the caller removes it or names it as a different transfer | An agent can name it without asking the person. Buxfer can leave an account out of a change without an error: the accounts are read back, and the answer warns. Rules, uploads and syncs aren't checked, nor are copies with another amount or more than 5 days away |
| 10. No one can tell what was changed | The audit log, on by default | It's an ordinary file that the same user can edit, and it can be turned off |
| 21. A wrong or planted repeating transaction goes on acting on every date, or a change meant for one date hits them all | See [ADR 0004](ADR/0004-repeating-transactions.md). Repeats are their own kind of write, with a limit by name or id (`BUXFER_WRITE_REPEATS`) on top of the account and tag limits; which dates a change or delete is for must be given, and are checked against Buxfer's calendar; every answer says whether the repeat adds transactions by itself; a change must pass the limits as the repeat is and as it would be, for every part of it, and the form's other fields are posted as they were; one repeat per call (which can take up to 12 saves or deletes, one for each part of it); all repeats are compared before and after | Names aren't unique, so a name allows every repeat that has it. A new repeat adds transactions by itself unless told not to, so one approval can write for years. A person who meant one date but didn't say so gets every date still to come changed: the reply says from which date on, and it can be changed back, but not on transactions added in the meantime. A delete can't be undone |
| 22. A wrong or planted budget misleads the person, or creating one wipes out another | [ADR 0005](ADR/0005-budgets.md): budgets are their own kind of write, under the tag and account limits; Buxfer replaces a tag's budget without a warning, so a create needs three signs that there is none; which periods a change or delete is for must be given; rollover is read from the list and always sent, as the form hides it; every entry is read back | A change from a date on also overwrites later periods that were set by themselves; the answer names them. A delete can't be undone. `delete_tags` also deletes a tag's budget, with only `tags` turned on; its accounts must pass the account limit, and so must those of the transactions and repeating transactions that have the tag, except future-dated ones and split ones tagged as a whole, which Buxfer's lists leave out. A budget changes no transaction or balance |
| 23. A planted or repeated call syncs real accounts, bringing in transactions that can't be taken back in one step, or troubling the banks | See [ADR 0006](ADR/0006-sync-accounts.md). Syncs are their own kind of write; with accounts limited, every account that Buxfer would sync must be allowed; none is started while one is running; the start is never sent again, and an unresolved one blocks the next for 10 minutes; the sign-in window blocks Buxfer's own sync requests | With "always allow", one sync after another without limit, and repeated failed sign-ins could lock a bank login. Two copies of the server could each start one. Buxfer's own pages can start one by themselves |

### Stolen credentials and data

| Threat | What answers it | What's left |
| --- | --- | --- |
| 11. Another program on the computer reads the session | The OS keychain keeps it out of plain-text files | Programs running as the same user may still read it: see [What the keyring protects](design.md#credentials). Accepted risk B |
| 12. A credential shows up in an answer, a log or an error | Request details are kept out of errors; `httpx` logs warnings only; tests plant secrets and look for them | A new code path that skips these |
| 13. A credential or the password is taken during sign-in | The person types into Buxfer's own page, in a separate process and a fresh browser profile; only cookies are saved, straight to the keychain | A compromised browser or computer |
| 14. Traffic is read or redirected | HTTPS with certificate checks; website requests use fixed paths on `https://www.buxfer.com`, and an address that comes from Buxfer's pages (a form's, an export's) must be there too, or nothing is sent to it (an invoice's stylesheet and images may also come from Buxfer's CloudFront host, which never gets the session); redirects aren't followed, so credentials aren't sent on. Request addresses can hold a transaction's description, so we don't log them | None known |
| 15. Financial data is left on disk | The audit log holds ids and field names only, and files are readable by that user alone | `BUXFER_AUDIT_LOG_VALUES=on` stores amounts and text. Apps may keep what the server writes to stderr: for errors that's their type and place in the code, without their text |
| 24. A download puts private data where others can see it, or in a file that does harm (transactions, invoices) | See [ADR 0007](ADR/0007-transaction-download.md) and [Files](design.md#files). An invoice is printed without scripts, network or the Buxfer session, and its contents aren't in the answer. Its stylesheet and images are fetched first, from two fixed hosts, without the session. The app asks before a download, unless the person chose "always allow", and the answer gives the full path. No network address or hidden folder; the ending must match the format; no file is overwritten; on macOS and Linux the file is readable by that user alone; a file with dates that weren't asked for isn't saved, nor one that names other accounts, except for the other half of a transfer. The session is sent only to Buxfer, and the file's link is never shown. Cells that look like formulas are counted in a warning | After "always allow", nothing the model can't change limits where files go. On Windows the folder decides who can read the file. It isn't encrypted and stays until the person deletes it. A synced or shared folder passes it on. A QIF file names no accounts, so they can't be checked. A CSV gives only their names, which two accounts can share; the answer says so. A spreadsheet may run a formula in it, and an agent that opens it reads others' text unmarked (threat 1) |

### The code and what it depends on

| Threat | What answers it | What's left |
| --- | --- | --- |
| 16. A dependency is malicious or has a known hole | Few direct dependencies; every package is pinned to an exact version and hash, those underneath included ([Dependencies](design.md#dependencies)); Dependabot proposes updates weekly, a week after release at the earliest; GitHub actions are pinned to exact commits, and zizmor checks them for known holes | A hash proves that a file is the one we locked, not that it's harmless. On an Intel Mac, the person may choose an older `cryptography` with published holes, in parts the server doesn't use, and installs without hashes or the locked versions of the packages underneath ([Dependencies](design.md#dependencies)). What the scanners in CI bring in isn't pinned, nor are their hashes checked, but it must be a week old, and those jobs can only read this public repo. Dependabot raises no alerts for actions pinned to commits, so a red zizmor job is the only warning: update the pin by hand, without waiting for Dependabot. Alerts for known holes are a repository setting, which is on |
| 17. A harmful change gets into the repo | One maintainer merges; every PR has a separate review; CodeQL, Bandit, zizmor and Cisco Skill Scanner scan every PR; CI can't change the code (CodeQL's job can only add scan results). A tool that forgets the write limits altogether can't write: `apix.py` refuses to send its request | A mistake that the scans, the review and the maintainer all miss. CodeQL doesn't follow tool arguments or Buxfer's answers: accepted risk F. Cisco's scanner matches known patterns, so a harmful instruction in plain words gets past it |
| 18. Private details get into this public repo | Made-up test data; the rule in `workflow.md`; a check in each review | A person or agent slips up. A leak must also be removed from git history |
| 26. An agent working on this repo changes the maintainer's real records | A test-only server, and a hook that refuses any other Buxfer server ([testing.md](testing.md#the-test-only-server)) | The hook doesn't run in cloud threads, or in a subfolder until it's installed for the clone; there, only a rule in `CLAUDE.md` holds |
| 19. Too many requests get the account blocked | One request at a time, with pauses when Buxfer asks for them | Each running copy has its own gate |

## Risks we accept

- **A. An agent with other tools can leak what it reads.** Private data, text from strangers and a way out are enough for a leak, and the server supplies the first two. Only the app and the person can limit the third. The README's [Security section](../README.md#security) advises turning off tools you don't need, and not choosing "always allow" for ones that write or send.
- **B. The person's own user account is trusted.** Code running as the person may read the keychain entries, on any system ([What the keyring protects](design.md#credentials)), change the config or edit the audit log. The write limits bind this server, not code that uses the credentials directly.
- **C. The model sees the person's financial data.** That's the purpose. How the app and its provider handle it is between them and the person.
- **D. A yes in the app is taken at its word.** The server can't tell a careful approval from a hasty one.
- **E. Buxfer is trusted** to keep the account safe and to answer honestly.
- **F. CodeQL doesn't follow data from tool arguments or Buxfer's answers, or our credentials** (threats 5, 12 and 14). Those paths are checked by hand in the full review before a release, and in each PR's review. Custom models for CodeQL are [issue 96](https://github.com/spurkis/buxfer-mcp/issues/96).

## What the scanners don't cover

CodeQL's limits are accepted risk F. Bandit flags risky calls whatever their input, but doesn't follow data either.

Usual DAST tools attack a running web service, and this server isn't one: it talks to the app over stdio. Scanning Buxfer isn't ours to do. The equivalent here is hostile input from a fake Buxfer: ADR 0002's checks 2 to 6 (`tests/test_marking.py`), and random input to the text helper and the parsers (`tests/test_fuzz.py`).
