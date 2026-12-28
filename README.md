<img src="assets/icon.svg" alt="Buxfer MCP icon" width="96" align="right">

# Buxfer MCP Server

A Model Context Protocol (MCP) server for bookkeeping in [Buxfer](https://www.buxfer.com/). It lets Claude read your accounts, transactions, tags, rules, budgets and repeating transactions, and change them within limits you set, using natural language.

## Features

- **Add Transactions**: Record expenses, income, refunds and transfers. Buxfer doesn't join the two sides of a transfer into one, so if an account may already have its own copy, nothing is saved and you see the likely copy first.
- **Edit Transactions**: Update the description, amount, account, date, tags, type, status (including reconciled), memo or URL of an existing transaction. Each write reads the transaction back and reports any field that didn't save.
- **Edit Several at Once**: Change the description, amount, date, status, memo or URL of up to 50 transactions in one go, and add or remove tags without touching the others. Nothing changes if any of them can't be.
- **Split Transactions**: Split a transaction into pieces with their own amounts, descriptions, tags and types, change the pieces, or remove the split.
- **Upload Statements**: Upload an OFX/QFX, CSV, QIF, IIF or JSON statement into one account, from a file on your computer or from its text. Rows already in the account are matched, not duplicated; a CSV first shows Buxfer's suggested column map. When a file's dates could be read two ways, such as 10/07/2026, Claude asks for the date format (OFX and QFX files don't need one).
- **Delete Transactions**: Delete one or more transactions by id (up to 50 at a time). Nothing is deleted if any of them can't be; deleting several asks you to confirm in Claude's own dialog where the app supports it. Buxfer can restore deleted transactions for 45 days.
- **Write Policy**: Writes are off until you turn them on, and then only reach the accounts you allow.
- **List Accounts**: View all your Buxfer accounts with current balances and sync status.
- **Sync Accounts**: Start a sync of all your linked accounts with your banks, see how far it is, and see which accounts need you, with the reason. A sync takes minutes, so Claude starts it and checks later. Bank sign-ins stay with you, in Buxfer.
- **List Transactions**: Query your transaction history with powerful filters (date, tag, account, status), with each one's memo, currency, split and attachment flags. Long lists come in parts, each saying where the next one starts.
- **Count Transactions**: Count by status, and by account, for example to see what still needs reconciling.
- **Tags**: List them, create one, rename or move one, or delete them. Deleting a tag deletes its budget and takes it off its transactions, which get the tag it was under instead, if there is one.
- **Budgets**: List this month's budgets, see all of one tag's budget, past and future periods included, create a budget for a tag that has none, change its amount, account or rollover, and delete it. A change or delete is for one period, or for a period and all later ones; a delete can also be for the whole budget. A tag has only one budget, and Claude can't replace it by creating another. A budget is for one account or for all of them; for all, every account must be allowed.
- **Repeating Transactions**: List them, create one, change it, skip one of its dates, or delete it. A change is for one date, or for a date and all later ones; if you don't say which, it's for every date still to come. Transactions it has already added stay as they are. A new one adds its transactions by itself on each date unless you ask for a reminder only. A date you changed by itself can't be changed a second time here, only in Buxfer.
- **Rules**: List Buxfer's auto-categorisation rules, optionally searching by supplier or tag. Create, replace or delete them, and run one on past transactions if you ask. In tests, Buxfer ran a rule on the transactions of an uploaded statement, but not on expenses Claude added or changed with `save_transaction`, so ask for the tags you want on those.
- **Download Transactions**: Save a period's transactions as a CSV, OFX or QIF file, for a spreadsheet, other software or a backup. Claude gets the file's place and the number of rows, not its contents.
- **Buxfer Membership**: See your own Buxfer plan, renewal date and payments, and save an invoice as a PDF. Read only: nothing about the membership can be changed.
- **Website Sign-in**: Claude can open a Buxfer sign-in window for you; you sign in yourself and the session is kept in your OS keychain.
- **Raw Output**: Get Buxfer's own JSON for transactions, with every field and complete values.
- **Marked Data**: Text from Buxfer, such as bank descriptions, is quoted and marked as data, so Claude is less likely to take it for instructions.
- **Secure Authentication**: The API token and website session are kept in the OS keychain (macOS Keychain, Windows Credential Manager, Linux Secret Service), with environment variables as a fallback. The server never handles your password.

## Prerequisites

- **Python 3.11+**: [Get Python](https://www.python.org/downloads/)
- **Buxfer Account**
- **Claude Desktop**: the [Claude Desktop app](https://claude.ai/download)
- **An OS keychain** (recommended): macOS Keychain, Windows Credential Manager, or a Linux Secret Service such as GNOME Keyring or KWallet. Without one, credentials go in the Claude config as plain text.

## Installation

### 1. Install the server

```bash
git clone https://github.com/spurkis/buxfer-mcp.git
cd buxfer-mcp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
```

The last line installs the browser used for sign-in. It is recommended even if you have Chrome or Brave: Playwright's Chromium never tries to update itself, which macOS may block with a "python3 was prevented from modifying apps" notice.

`requirements.txt` lists the exact version and hash of every package, so `pip` stops if a download isn't the one we tested with.

**On Windows,** the commands in this guide start with `.venv\Scripts\` instead of `.venv/bin/`. Steps 2 and 4 say what else is different.

**Intel Macs** aren't supported out of the box: installing `requirements.txt` there needs a compiler. [requirements.in](requirements.in) says how to install with an older version of one package, and without the locked versions of the rest.

### 2. Configure Claude Desktop

Add the server to your Claude Desktop config file, using the absolute paths to the clone from step 1:

-   **macOS**: `~/Library/Application Support/Claude/claude_desktop_config.json`
-   **Windows**: `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "buxfer": {
      "command": "/absolute/path/to/buxfer-mcp/.venv/bin/python",
      "args": ["/absolute/path/to/buxfer-mcp/buxfer_server.py"]
    }
  }
}
```

On Windows, write the paths with `/`, as a single `\` isn't valid here: `C:/path/to/buxfer-mcp/.venv/Scripts/python.exe`.

Then completely quit and restart Claude Desktop. No credentials go in this file.

### 3. Sign in to Buxfer

In Claude, ask to **"sign in to Buxfer"** (tool `sign_in`):

1. A browser window opens on Buxfer's login page, with a fresh, empty profile.
2. Sign in there yourself, including any captcha or verification step.
3. The window closes and the website session is saved in your OS keychain. Claude's reply says which browser was used, and whether your API token (step 4) works.

Your password is never read or stored by the server, and the session never passes through Claude. Every tool uses the website session. When it expires, the reads listed in step 4 fall back to the API token if you saved one, and everything else asks you to sign in again. Ask to "sign out of Buxfer's website" to remove it from the keychain; the reply says if the config still holds one.

The window uses Playwright's Chromium if installed, otherwise your default browser if it is Chromium-based (Brave, Chrome, Edge, Vivaldi, Arc, Opera), then Chrome or Edge.

### 4. Save your API token (optional, once)

You don't need this while you're signed in. The token is a backup for when the website session has expired or is missing. This server only reads with it: it lists accounts, transactions, tags and this month's budgets through Buxfer's public API, which has fewer fields. Anything that changes your data needs the website session. Buxfer only issues one in exchange for your email and password, so the sign-in window can't get it for you. Run this once; it asks for your password without showing it, and saves only the token in your keychain. Keep the token as safe as your password: Buxfer itself also accepts changes made with it. (`-I` makes Python ignore any files in the current folder that are named like its own modules.)

**Warning:** this command sends your Buxfer email and password to Buxfer. Run it only in your own terminal, never through Claude or another agent, and don't paste your password into a chat.

```bash
.venv/bin/python -I -c '
import getpass, httpx, keyring
email = input("Buxfer email: ")
r = httpx.post("https://www.buxfer.com/api/login",
               data={"email": email, "password": getpass.getpass("Buxfer password: ")})
token = r.json().get("response", {}).get("token")
if token:
    keyring.set_password("buxfer-mcp", "api-token", token)
    print("Token saved to the keychain.")
else:
    print("Login failed:", r.json().get("error", r.text))
'
```

On Windows, save the lines between the two `'` in a file, such as `save_token.py`, and run `.venv\Scripts\python -I save_token.py`. The quotes above are for macOS and Linux shells.

If you already have a token, save it directly instead:

```bash
.venv/bin/python -I -c "import getpass, keyring; keyring.set_password('buxfer-mcp', 'api-token', getpass.getpass('Buxfer API token: '))"
```

No restart needed: the server reads the keychain on every call, so a saved, changed or deleted token takes effect at once. Ask Claude to "sign in to Buxfer" again to check it: the reply should say "API token OK (from the OS keyring)".

### Fallback: credentials in the config

Use this only on a machine without a keychain (for example a Linux server without GNOME Keyring or KWallet). Add an `env` block to the server's entry in the Claude config:

```json
"env": {
  "BUXFER_TOKEN": "your API token",
  "BUXFER_SESSION_COOKIE": "the Cookie header from a signed-in buxfer.com session"
}
```

Both are stored in plain text, and the server logs a warning when it uses them. If a keychain becomes available later, the server copies `BUXFER_TOKEN` into it on start, and you can delete the line. The keychain always wins over the config. Changes to the config take effect only after restarting Claude Desktop.

See [docs/website-api.md](docs/website-api.md) for how Buxfer's website API works, and [docs/design.md](docs/design.md) for the design.

### 5. Allow writes (optional)

Writes are **off** by default: Claude can read your Buxfer data but not change it. To let it make changes, add an `env` block to the server's entry in the Claude Desktop config (step 2):

```json
"buxfer": {
  "command": "...",
  "args": ["..."],
  "env": {
    "BUXFER_WRITES": "on",
    "BUXFER_WRITE_ACCOUNTS": "Everyday Chequing, Loan *, 1234567"
  }
}
```

| Variable | Values | Default |
| --- | --- | --- |
| `BUXFER_WRITES` | which kinds of write are on: `on` (or `yes`, `true`, `all`) for every kind, or a list of `transactions`, `tags`, `rules`, `repeats`, `budgets`, `sync` (e.g. `transactions, tags`). `off` (or `no`, `false`) or unset: none | off |
| `BUXFER_WRITE_ACCOUNTS` | the accounts any write may touch, comma-separated: account names, name patterns where `*` matches anything (`Loan *`), or account ids. Names ignore case. `all` or `*` means every account. A rule must then have an `account =` filter for one of them and be limited to a type with one account, and any transfer source or destination it sets must be one of them too | every account |
| `BUXFER_WRITE_TAGS` | the tags that writes may create, change or delete, add with a rule, or put on or take off a transaction, and the tags whose budgets they may create, change or delete, comma-separated: full tag names or `*` patterns, matched like account names: the whole name, ignoring case, with `*` for any characters (`Test` is only that tag; `Test, Test / *` adds the tags under it). `all` or `*` means every tag | every tag |
| `BUXFER_WRITE_REPEATS` | the repeating transactions that writes may create, change or delete (a new name must match too), comma-separated: names, `*` patterns or ids, matched like accounts. An entry of digits only is an id. `all` or `*` means every one | every repeating transaction |
| `BUXFER_ALLOW_RECONCILE` | `no` (or `false`, `off`): Claude can't set a transaction's status to Reconciled, nor save a rule that does. Uploads are only checked afterwards (below). `yes`, `true` and `on` allow it | yes |
| `BUXFER_ALLOW_DELETE` | `no` (or `false`, `off`): nothing can be deleted: transactions, tags, rules, repeating transactions (one date included), budgets (one period included) or the pieces of a split. `yes`, `true` and `on` allow it | yes |
| `BUXFER_BULK_MAX_WITHOUT_DIALOG` | how many items one bulk edit or delete may take when the app can't show the server's confirmation dialog (the Claude desktop app, today). Larger jobs are split, so you approve each part | 5 |
| `BUXFER_AUDIT_LOG` | the folder for the log of writes (a full path), or `off` | your system's log folder |
| `BUXFER_AUDIT_LOG_VALUES` | `on` also logs the values before and after: amounts, descriptions, memos, tags | off |
| `BUXFER_REQUEST_DELAY` | the fewest seconds (up to 5) to leave after each request to Buxfer, to slow the server down. A save takes seven or more requests, so 3 makes it take about half a minute | 0.1 after a read, 0.5 after a write |

`BUXFER_WRITES` says *what kind* of change is allowed; each `BUXFER_WRITE_<THING>` says *which* records any change may touch. The two `BUXFER_ALLOW_…` settings take something away from the kinds that are on, and do nothing while writes are off. For example, to try the server on test data only: `"BUXFER_WRITES": "on"`, `"BUXFER_WRITE_ACCOUNTS": "Test Account"` (your test account's full name), `"BUXFER_WRITE_TAGS": "Test, Test / *"`.

**What the tag limit does on transactions.** A tag outside the limit can't be added to a transaction or removed from one. It can stay where it is, so you can still change the other fields. When a save replaces a transaction's tags, list such a tag again to keep it. When splitting a transaction, or changing its pieces, put such a tag on at least one piece. Removing the splits is refused if such a tag is only on the pieces. Deleting a transaction needs only the account limit. With the limit set, `upload_statement` refuses a CSV's tags column and asks Buxfer not to import tags from any file (tested with QIF only, so check the tags after uploading another kind). Buxfer's own rules can still tag transactions from an uploaded statement.

**What the limits do on a transaction without an account.** With `BUXFER_WRITE_ACCOUNTS` listing only some accounts, a transaction can be changed, split or deleted only if Buxfer says which account it's in, both accounts for a transfer between two. One where that can't be read is refused: change it on Buxfer's website.

**What the account limit does on rules.** A transfer has two accounts, so with `BUXFER_WRITE_ACCOUNTS` listing only some, a rule also needs a `transaction_type =` filter for expense, income or refund. For two of these types, save two rules. A rule already in Buxfer that lacks these filters can't be replaced or deleted from here: do that on Buxfer's Rules page.

**What the account limit does on uploads.** With `BUXFER_WRITE_ACCOUNTS` listing only some accounts, `upload_statement` refuses a file that names another account, or that it can't check:

- **OFX, QFX:** one account's statement per file, without the account number of a transfer's other side.
- **QIF:** a bank, cash or credit card list, without square brackets, and whose categories (`L` lines) may not name an account. Leave out split lines (`S`, `E`, `$`).
- **CSV:** no limit, as its columns can't hold an account.
- **IIF, JSON:** refused.

You can still upload such a file on Buxfer's website.

**What the limits do on repeating transactions.** Turn on `repeats` in `BUXFER_WRITES`. A repeating transaction must then pass every limit: its name or id, every account on it and every tag on it. For a change, that goes for what it has now and what it would have. Buxfer adds its transactions from then on, even if `transactions` is off. Names aren't unique, so a name in `BUXFER_WRITE_REPEATS` allows every repeating transaction that has it; `BUXFER_WRITE_ACCOUNTS` is the stronger limit. A new one has no id yet, so with only ids listed none can be created. A name with a comma needs a `*` pattern or the id.

**What the limits do on budgets.** Turn on `budgets` in `BUXFER_WRITES`, and set `BUXFER_WRITE_TAGS` to the tags whose budgets Claude may touch: without it, that is every budget. A budget must pass the account limit as well, for every entry that a change or delete touches, with its old account and its new one. A budget that names no account is for all accounts, so it's refused while `BUXFER_WRITE_ACCOUNTS` lists only some. An archived account's budget can be changed or deleted too, but list that account by its id, as Buxfer no longer gives its name. Deleting a tag also deletes its budget. That needs `tags`, not `budgets`, but while `BUXFER_WRITE_ACCOUNTS` lists only some accounts, every entry of the tag's budget must name one of them.

**What the limits do when a tag is deleted.** Buxfer takes the tag off everything that has it, and deletes its budget. If the tag is under another one, its transactions get that one instead, so `BUXFER_WRITE_TAGS` must allow both: `Test, Test / *`, not only `Test / *`. Also, with `BUXFER_WRITE_ACCOUNTS` set, a tag can be deleted only if its budget, transactions and repeating transactions are all in those accounts. A tag on more than 500 transactions is refused too, as checking them all would take too many requests. Four things aren't checked: transactions with a future date, and split transactions that had the tag before they were split, as Buxfer leaves both out of its lists; the later part of a repeating transaction that was split by skipping or changing a date; and rules that add the tag.

**What the limits do when a tag is renamed or moved.** The tags under it get a new full name too, so `BUXFER_WRITE_TAGS` must allow each of them, both as it is and as it would be: to rename `Test / Old` to `Test / New` when it has tags under it, use `Test / *`. Everything that has one of these tags changes with it, so with `BUXFER_WRITE_ACCOUNTS` set, the same checks as for a delete apply, to every one of them: their budgets, transactions and repeating transactions must all be in those accounts, each can be on at most 500 transactions, and the same four things aren't checked.

**What the limits do on a sync.** Turn on `sync` in `BUXFER_WRITES`. Buxfer syncs every linked account at once and can't leave any out, so with `BUXFER_WRITE_ACCOUNTS` set, a sync starts only if every account that can sync is in it. The other limits have no effect on a sync: Buxfer's own rules may still tag what comes in (not tested). `check_sync` only reads, so it always works. The sign-in window blocks Buxfer's own requests to start a sync.

**What `BUXFER_ALLOW_RECONCILE=no` leaves alone.** A transaction that is already Reconciled can still be edited, and stays Reconciled unless you change its status. Rules already in Buxfer that set Reconciled still run. A statement file might carry a status of its own. In live tests, QIF and IIF files never brought in Reconciled transactions; JSON and OFX files haven't been tested. The server doesn't look for a status in the file: it counts the account's Reconciled transactions before and after an upload, and warns if there are more. That count can't see transactions dated after today.

**What `BUXFER_ALLOW_DELETE=no` covers.** Besides the delete tools, it refuses `unsplit_transaction`, and `split_transaction` with fewer pieces than before, because a split's pieces are transactions too. Changing a record isn't a delete, so a rule can still be replaced, a tag renamed, or a tag taken off a transaction.

**Mistakes in these settings.** If the config has a setting that starts with `BUXFER_WRITE` or `BUXFER_ALLOW` but isn't in the table (such as `BUXFER_WRITE_TAG`), another name that starts with `BUXFER` and is one or two letters away from a setting (`BUXFER_WRTE_TAGS`), a `BUXFER_WRITE_ACCOUNTS`, `BUXFER_WRITE_TAGS` or `BUXFER_WRITE_REPEATS` that is empty or has `all` or `*` beside other entries, or a `BUXFER_ALLOW_…` value that isn't one of those above, every tool refuses to run and says what to fix. An unset limit allows everything. The server can't notice a name that is further off, such as `BUXFER_TAGS`, or a wrong account or tag name in a value, so check those yourself.

Restart Claude Desktop after a change. Claude can't change these settings through the server, and Claude's app still asks before each write, because the write tools are marked as destructive. A name follows the account: if you rename an account in Buxfer, check it still matches.

### The log of writes

Every write sent to Buxfer, and every file saved, is logged on your computer, one line each: the time, the tool, the ids, the names of the fields changed and the result. It holds no amounts, descriptions, memos or tags unless you set `BUXFER_AUDIT_LOG_VALUES`, and never a password, session or token. There is one file per month, such as `writes-2026-12.jsonl`, in:

- macOS: `~/Library/Logs/buxfer-mcp/`
- Windows: `%LOCALAPPDATA%\buxfer-mcp\Logs\`
- Linux: `~/.local/state/buxfer-mcp/log/`

`sign_in` also says where it is. The server never deletes these files. To turn the log off, set `"BUXFER_AUDIT_LOG": "off"`.

### Updating

```bash
git pull
.venv/bin/pip install -r requirements.txt
```

On an Intel Mac, use the install command in [requirements.in](requirements.in) instead of the second line. Then restart Claude Desktop.

**Renamed tools (December 2026).** The tools now have snake_case verb-noun names. If a skill, prompt or `allowed-tools` list names the old ones, update it:

| Old | New |
| --- | --- |
| `txAccounts` | `list_accounts` |
| `txTransactions` | `list_transactions` |
| `txTags` | `list_tags` |
| `txRules` | `list_rules` |
| `txRepeats` | `list_repeats` |
| `txBudgets` | `list_budgets` |
| `txSetTransaction` | `save_transaction` |
| `txSetTransactions` | `edit_transactions` |
| `txSetSplit` | `split_transaction` |
| `txDeleteSplits` | `unsplit_transaction` |
| `txDeleteTransactions` | `delete_transactions` |
| `txUpload` | `upload_statement` |
| `txSetSession` | `sign_in` |

**Changed `list_transactions` (December 2026).** Update any skill or prompt that uses these arguments. They are refused now, with a message that says what to use:

| Old | New |
| --- | --- |
| `summary=true` | the tool `count_transactions` |
| `summary=true, by_account=true` | `count_transactions` with `by_account=true` |
| `page=2` | `start=51`: the first record wanted. Each answer gives the next one |
| `details=true` | nothing: the memo and flags are always there when you're signed in |

Each transaction is now on one line, and every tool refuses arguments it doesn't know.

**Typed arguments (December 2026).** Numbers, lists and fixed choices are now typed in each tool's schema, and a value that doesn't fit is refused, as is an unknown key in a split piece, rule filter or rule action. Comma-separated strings are still taken where a list is expected. Two things are stricter: `save_transaction` takes only `expense`, `income`, `refund` or `transfer` as `transaction_type`, and `list_transactions` refuses a type that Buxfer's API help doesn't list.

**Transfers (December 2026).** When changing a transfer on the website, `save_transaction` now keeps the side that you don't pass; before, changing only `to_account_id` emptied the source. It refuses `account_id` there: use `from_account_id` or `to_account_id`. It also stops before a likely duplicate: see Add Transactions above.

**Saving needs the website (December 2026).** `save_transaction` no longer saves with only an API token. Without a website session it saves nothing and asks you to sign in. The token still works for the reads in Installation step 4.

## Usage

Once installed, you can interact with your Buxfer data using natural language in Claude.

### Managing Accounts

-   "Show me all my Buxfer accounts"
-   "What is the balance of my Checking account?"
-   "List my accounts and their last sync times"
-   "Sync my accounts"
-   "Is the sync done, and which accounts need me to sign in to the bank?"

### Adding Transactions

-   "Add a $50 grocery expense to my Cash account"
-   "Record a $2000 paycheck as income to my Checking account"
-   "Log a $30 lunch expense with tag 'dining'"
-   "Add a pending transfer of $500 from Savings to Checking"

### Editing Transactions

-   "Change the description of transaction 12345 to 'Team lunch'"
-   "Update transaction 12345 to type income"
-   "Add the tag 'travel' to transaction 12345"
-   "Mark transaction 12345 as cleared"
-   "Set the memo of transaction 12345 to the receipt link"
-   "Add the tag 'travel' to transactions 12345, 12346 and 12347"
-   "Split transaction 12345 into $60 for repairs and $40 for supplies"
-   "Remove the split on transaction 12345"
-   "Upload ~/Downloads/statement.ofx to my Checking account"
-   "Delete transactions 12345 and 12346"

### Tags

-   "Which tags do I have under Home?"
-   "Create a tag 'Garden' under Home"
-   "Rename the tag 'Home / Garden' to 'Home / Yard'"
-   "Delete the tag 'Home / Yard'"

### Repeating Transactions

-   "Which repeating transactions do I have?"
-   "Add my $30 phone bill to Checking every month, starting on the 15th of next month"
-   "Remind me about the insurance once a year, but don't add a transaction"
-   "Next month's phone bill is $42, just that once"
-   "From June on, the phone bill is $35"
-   "Skip next month's phone bill only"
-   "Stop the phone bill from March on"

### Budgets

-   "Set a budget of $400 a month for Groceries, from my chequing account"
-   "Show me the whole Groceries budget, past and future"
-   "Make the Groceries budget $450 from March on"
-   "Next month only, allow $600 for Groceries"
-   "End the Groceries budget from next month on"

### Rules

-   "Which Buxfer rules tag my electricity bills?"
-   "Add a rule that tags anything from Example Hardware in my Checking account as 'Home / Repairs'"
-   "Run that rule on past transactions too"
-   "Delete the rule for Example Hardware"

### Downloading Transactions

- "Download last month's transactions from my Checking account."
- "Save all of 2024 as an OFX file in ~/Documents/Books."

Give a period; without an account, it takes every account. The file goes in your Downloads folder unless you name another, and never replaces a file. Some things to know:

- **Transactions dated after today are left out,** as Buxfer doesn't export them.
- **A transfer can show another account.** When you ask for some accounts only, CSV and OFX files also have the other side of their transfers.
- **CSV has the most fields:** memo, tags and status. OFX has no tags or status, and QIF no status.
- **QIF takes one account at a time,** as the file doesn't name accounts.
- **A CSV is in UTF-8,** and Excel may show accents wrongly if you just open it. Import it with Data > From Text/CSV instead.

### Buxfer Membership

- "When does my Buxfer membership renew?"
- "Save my latest Buxfer invoice in my Documents folder."

An invoice goes in your Downloads folder unless you name another. It never replaces a file. The PDF is printed with the browser used for sign-in; without one, Buxfer's web page is saved instead. It looks as it does on Buxfer's website; if its logo or styles can't be loaded, Claude says so.

### Viewing Transactions

-   "Show me my recent transactions"
-   "List all expenses from last month"
-   "Find all transactions tagged 'travel' from January 2024"
-   "Show me pending transactions in my Credit Card account"
-   "Show last month's utility transactions with their memos"
-   "Show last week's transactions as raw JSON"
-   "How many transactions need reconciling in each account?"

## Troubleshooting

| Problem | Solution |
| :--- | :--- |
| **Server not showing up** | Restart Claude Desktop. Check `claude_desktop_config.json` syntax. Verify the `command` and `args` paths are absolute and correct. |
| **"No Buxfer API token"** | Save the token in the keychain (Installation step 4), or set `BUXFER_TOKEN` in the config. |
| **"API token was refused"** | The token has expired or was revoked: repeat Installation step 4. |
| **"Not signed in to Buxfer's website"** | Ask Claude to sign in to Buxfer (`sign_in`). Every change needs it, and most reads. A few reads can use the API token instead, if saved (Installation step 4). |
| **"Buxfer writes are off"** / **"Writes to account … aren't allowed"** | Set `BUXFER_WRITES` and `BUXFER_WRITE_ACCOUNTS` (Installation step 5), then restart Claude Desktop. |
| **"Adding or removing these tags on a transaction isn't allowed"** | The tag isn't in `BUXFER_WRITE_TAGS`. Add it there and restart Claude Desktop, or use another tag. |
| **"Deleting anything in Buxfer is turned off"** / **"Setting a status to Reconciled is turned off"** | `BUXFER_ALLOW_DELETE` or `BUXFER_ALLOW_RECONCILE` is `no`. Do it in Buxfer, or change the setting and restart Claude Desktop. |
| **"The Buxfer server's settings have a mistake"** | Correct the setting it names in the server's `env` block (Installation step 5), then restart Claude Desktop. |
| **"Couldn't open a browser"** | The message lists why each browser failed. Run `.venv/bin/playwright install chromium`. |
| **"Buxfer is busy or wants fewer requests"** | Wait as long as the message says, then try again. If it was a save, check in Buxfer first whether it went through. |
| **"No OS keyring is available"** | Install a keychain service (Linux: GNOME Keyring or KWallet), or set `BUXFER_SESSION_COOKIE` / `BUXFER_TOKEN` in the config. |
| **macOS: "python3 was prevented from modifying apps"** | An installed browser tried to update itself during sign-in; nothing was changed. Install Playwright's Chromium to avoid it. |
| **Connection Refused** | Check your internet connection. |
| **Module not found** | Ensure dependencies are installed (`pip install -r requirements.txt`) into the Python interpreter referenced by `command`. |

## Security

-   **Token Safety**: Your Buxfer token and website session are sensitive. Never share them or commit them to version control.
-   **Local Storage**: Both are kept in your OS keychain when available; otherwise only in your local Claude configuration, as plain text.
-   **Keychain limits**: Other programs running as you may be able to read your token and session. [Details](docs/design.md#credentials).
-   **No Passwords**: The server never reads or stores your Buxfer password. You type it into Buxfer's own page.
-   **Text written by others**: Anyone who pays or bills you can put words in a transaction, and Claude reads them. The server marks that text as data, but a clever message could still mislead Claude. When working with Buxfer, turn off other tools you don't need, and don't choose "Always allow" for tools that write, send or save files. That goes for `sync_accounts` too: nothing limits how many syncs it starts, one after another, and repeated failed sign-ins could lock a bank login. [Details](docs/threat-model.md).
-   **Saved files**: A transactions file holds your financial records, and a membership invoice your name and email address. Neither is encrypted, and each stays until you delete it, so think before saving one in a shared or synced folder. A bank description that starts with `=` can run as a formula in a spreadsheet; Claude's answer warns when a CSV has such cells.
-   **Log of writes**: Ids and field names only, unless you turn values on. See [The log of writes](#the-log-of-writes).
-   **HTTPS**: All communication with Buxfer is encrypted via HTTPS.
-   **Code and dependency checks**: CodeQL, Bandit, zizmor (GitHub Actions) and Cisco Skill Scanner (this repo's agent skills) scan every pull request, and Dependabot proposes dependency updates. Every package the server installs, those it brings in included, is pinned to an exact version and hash.

## Running Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests/ -v
```

The code is in `src/buxfer_mcp/`, with one module per kind of tool in `src/buxfer_mcp/tools/`. `buxfer_server.py` at the root only starts the server; `CLAUDE.md` describes the layout.

## Technical Details

-   **Language**: Python 3.11+
-   **Framework**: MCP Python SDK 2.x (`MCPServer`)
-   **Transport**: stdio
-   **APIs**: Buxfer's website API (website session) for every read and write. Its public API (token) is the fallback for a few reads (Installation step 4)
-   **Credentials**: `keyring`
-   **Sign-in window**: Playwright

## License

The code and docs written for this project are under the [MIT License](LICENSE).

This project started from [brianliston/buxfer](https://github.com/brianliston/buxfer), which started from [vic7ord1st/Buxfer-MCP-Server](https://github.com/vic7ord1st/Buxfer-MCP-Server). Thanks to both authors. Neither repo has an open-source licence (their READMEs say only that the project is for personal use), so **the MIT License here doesn't cover what still comes from them**:

-   `src/buxfer_mcp/public_api.py`: the whole file
-   `tests/test_server.py`: the whole file, and `_client_returning` in `tests/test_session.py`
-   Short pieces elsewhere in `src/buxfer_mcp/`: the logging setup in `app.py`, a few lines of `server.py`, `fmt_amount` in `formatting.py`, `format_tag` in `tools/tags.py`, and a few messages and log lines in `listing.py` and `tools/`
-   `README.md`: parts of the text, such as some example prompts and headings

The Lato font in `src/buxfer_mcp/fonts/` has its own licence, the [SIL Open Font License](src/buxfer_mcp/fonts/OFL.txt).

The server icon includes the Model Context Protocol logo (MIT License); see `assets/NOTICE.md`. `assets/social-preview.png` is the repo's GitHub social preview image.
