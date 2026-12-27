# BUXFER MCP SERVER - CLAUDE INTEGRATION GUIDE

## Overview
This MCP server provides Claude with the ability to manage Buxfer financial transactions and accounts through twenty-seven tools: save_transaction, save_tag, delete_tags, save_rule, delete_rules, edit_transactions, split_transaction, upload_statement, delete_transactions, unsplit_transaction, list_accounts, list_transactions, count_transactions, list_budgets, list_tags, list_rules, list_repeats, save_repeat, delete_repeat, save_budget, delete_budget, sync_accounts, check_sync, list_membership_payments, download_membership_invoice, download_transactions and sign_in. Tool names are snake_case verb + noun, as most MCP servers do: a read is `list_` + a plural noun, a create-or-change is `save_` + a noun (the id decides), a delete is `delete_` + a noun, and other actions name their verb (`upload_statement`, `split_transaction`, `count_transactions`, `sign_in`). MCP itself only asks for unique names. They replaced the `tx…` names inherited from upstream. Reads use Buxfer's website API (`/apix`) with the website session, and fall back to the public API with a token when there is no valid session (`website_or_public` in `website.py`). `save_transaction` writes on the website (`website_set_transaction`: edit/add form, then read-back). Every write needs the website session: the public API only reads, and without a session a write saves nothing and asks for `sign_in`. Every write first passes `write_policy.check` (env vars `BUXFER_WRITES`, off by default, and `BUXFER_WRITE_ACCOUNTS`: names, `*` patterns or ids, all when unset). `delete_transactions` deletes on the website one transaction at a time (delete form, then the edit form must say it's deleted), after checking every id and the write policy, and asks for confirmation by MCP elicitation when deleting more than one. `edit_transactions` bulk-edits with Buxfer's own bulk action (dialog from `POST /w/transaction/bulk/action`, then that form), after the same checks, and reads each one back. `split_transaction` fills the split form (`/transaction/split?tid=`; the pieces must add up to the total) and reads it back; `unsplit_transaction` uses Remove Splits (`/split/remove`). Both take the split transaction's id or any piece's id (a piece's split form is its split transaction's). A split's top can't be read on `/apix/transaction`, so its account comes from its pieces. `upload_statement` uploads a statement into one account (stage the file with `/w/upload/file`, then post the Upload dialog; a CSV answers with a column map to post back) and reports the account's transaction count before and after. `save_repeat` creates a repeating transaction with Buxfer's repeat form (always setting all three account fields) and finds it by comparing `/apix/reminders` before and after. With `repeat_id` it changes one date or a date and all later ones (`apply_to`, never a default): a repeat may be in parts under one id (a skipped or changed date splits it), a save reaches only one part, so it saves each; it never sends Buxfer's `schedule_event` form, and tags are shared by all parts. `delete_repeat` skips one date or deletes from a date on (`apply_to`, never a default), after checking the date against the repeat's next date or Buxfer's calendar page. See docs/ADR/0004. `sync_accounts` starts Buxfer's Sync All (start, then continue, each sent once) and returns at once; it says ✅ only when the progress shows a new sync, the start was accepted and the continue was too or only got no reply in time (Buxfer holds that reply back), and remembers in memory a start that hasn't shown, so that the next call can't start a second one. A sync touches every linked account, so with `BUXFER_WRITE_ACCOUNTS` set all of them must be allowed. `check_sync` only reads the progress and lists the accounts that need the person. Never open `/sync?accountId=`, which may start a sync, and never start one in a test without the maintainer's yes for that run. See docs/ADR/0006. A tag has one budget, a row of entries: `list_budgets` with `tag` lists them; `save_budget` creates only after three signs that the tag has none, as Buxfer replaces a budget without a word, and with `apply_to` changes one period or a period and later ones; it always sends rollover from the list, as the form hides it; `delete_budget` deletes one period, a period and later ones or all (`apply_to`, never a default). Several entries go last first, one post each. A budget without an account is for all accounts, so both refuse it unless every account is allowed (`check_account`). See docs/ADR/0005. `list_membership_payments` reads the person's Buxfer plan and payments; `download_membership_invoice` saves an invoice as a PDF and answers only with its path, as it holds billing details. `download_transactions` runs Buxfer's own export for a period that must be given, checks the file's format, dates and accounts, saves it as it came and answers only with its path and counts (docs/ADR/0007). Update this file as each implementation PR lands. Both credentials live in the OS keyring (`credentials.py`), with environment variables as a fallback. See docs/website-api.md and docs/design.md. Rules for changes here: never read, store or log the Buxfer password, session cookie or token; website-API calls stay in `apix.py`; public-API calls stay in `public_api.py`; a missing or expired website session must never break the reads that fall back to the public API.

## Architecture

### Code layout
The code is in `src/buxfer_mcp/`; file names in this guide are relative to it. `buxfer_server.py` at the repo root only starts the server (Claude Desktop configs run it by path); `python -m buxfer_mcp` and the `buxfer-mcp` script (after `pip install -e .`) do the same.
- `server.py`: `main()`; importing `tools/` registers every tool
- `app.py`: the `MCPServer` object, logger, tool annotations (`READ_ONLY`, `WRITE`, `SAVES_FILE`, `SIGN_IN`) and `@tool`, which registers every tool: text starting with ❌ or 🔒 goes out with `isError`, and writes go to the audit log. The server refuses arguments a tool doesn't take; when you remove one, name it in `@tool(removed={...})` with what to use instead
- `inputs.py`: the argument types. Give a number, list or fixed choice one of its types, never a plain `str`, and derive an object inside an argument from `Strict`; a tool turns lists and numbers back into text with `joined` and `number_text`. See docs/design.md, Refuse arguments that don't fit
- `listing.py`: long lists. Any list that can grow goes through `transactions` or `whole` there, which cut it to `MAX_ANSWER` characters and give the next `start`
- `transfers.py`: looks for a likely copy of a transfer before `save_transaction` gives it another account; nothing is saved until the caller names the copies in `not_duplicates`
- `files.py`: saving a file on the computer. Call `files.target` before any request to Buxfer, then `files.save`; never write a file any other way. `safe_html.py` reduces a web page to text and layout before it is saved; `print_pdf.py` prints it as a PDF in its own process. `exports.py` checks a transactions export before it is saved
- `audit.py`: the log of writes and saved files. A write tool calls `audit.write(ids, fields, before=...)` just before sending and `audit.done(...)` after reading back; values passed as `before`/`after` are kept only with `BUXFER_AUDIT_LOG_VALUES=on`, so never put them in other arguments
- `tools/`: one module per kind of Buxfer data: `accounts`, `sync`, `tags`, `budgets` (list, create, change and delete), `repeats` (list, create, change and delete), `transactions` (list, count and save), `bulk` (delete and bulk edit), `splits`, `upload`, `download` (transactions to a file), `rules`, `membership`, `sign_in`. `tools/__init__.py` sets the order apps list them in
- `website.py`: helpers for tools that read the website (the public-API fallback, name lookups); `signed_in` runs a website tool's work and turns errors into answers; `writes.py`: checks and confirmations shared by write tools. **Run every write tool's work through `writes.save(work, doing)`**, which holds the lock that makes saves run one at a time (not re-entrant), and check arguments that need no request before it. A bulk write asks through `writes.confirmed`, which lets go of the lock during the dialog and reads again if another save ran. `apix.py` refuses to send a POST unless `write_policy.check_on`, or a check that calls it, passed in the same tool call; `_site_request(reads=True)` is only for a POST that changes nothing. A write to transactions that exist calls `check_transactions`, which refuses one whose accounts can't be read while accounts are limited; `formatting.py`: how answers are written. **Never put text from Buxfer in an answer as it came:** use `quote` (free text), `quote_memo`, `name_of`, `ident`, `day`, `word` or `fmt_amount`, and pass those lines as `rows` to `answer(head, rows, *notes)`, which makes the one `<buxfer-data>` block; our own words go in `head` and `notes`. See docs/ADR/0002
- Errors: raise `Problem` (or `apix.BuxferError`), never a bare `ValueError`, with our words as the text, Buxfer's message in `says=` and other Buxfer text, quoted, in `rows=`. Answer with `failure(e)`; use `explain(e)` to build one error into another. After a write was sent, use `explain_sent(e)`: it drops "nothing was changed". Any other exception is treated as foreign: quoted in the answer, and logged by `explain` with its type and place only. Never log an exception's text (`formatting.place` gives what may be logged). Say a record is "not found" only for `apix.RefusedError`
- `public_api.py`: everything that calls the public API (`/api`), which is only reads (GET): don't add a write there without the checks a website save has. The code that still matches upstream (brianliston/buxfer, from vic7ord1st/Buxfer-MCP-Server) is here and nowhere else; keep it that way
- `pacing.py`: the gate every request to Buxfer goes through (gaps, back-off on 429 and 503). Wrap each `client.get/post/request` in `pacing.read` or `pacing.write` (any POST), never add a delay in a tool, and never resend a write; see docs/design.md, Request pacing. A `BusyError` isn't a `ValueError`: let it through
- `apix.py` (website-API client; every form, and every page read with `_site_request`, goes through `site_url`; the other requests use fixed paths or their own check; a new dialog's form address goes in `FORM_ACTIONS`, unless its caller checks it), `credentials.py` (keyring), `write_policy.py`, `login.py` (the sign-in window, run in its own process), `default_browser.py`, `version.py`
- Tests patch functions where they're defined, so call across modules through the module (`apix.fetch_items`, `public_api.make_buxfer_request`, `writes.read_url`) rather than importing those names

### Technology Stack
- **Language**: Python 3.11
- **Framework**: MCP Python SDK 2.x (`MCPServer`, formerly FastMCP)
- **HTTP Client**: httpx (async)
- **Execution**: Run directly via Python (no Docker required)
- **Transport**: stdio (standard input/output)

### Security Features
- **Keyring Credentials**: website session and API token in the OS keyring (`credentials.py`); `BUXFER_TOKEN` / `BUXFER_SESSION_COOKIE` env vars are a plain-text fallback
- **No Password Handling**: the server never reads or stores the Buxfer password; the person types it into Buxfer's own page (`login.py`)
- **HTTPS Only**: All API communications encrypted

## Implementation Details

### Authentication Flow
1. Website session (every tool): `sign_in` runs `login.py` in its own process; it opens a Playwright browser window, waits for `GET /apix/session` to succeed, and saves the cookies to the keyring (entry `web-session`). `apix.py` sends them as a `Cookie` header. `sign_in` then checks the API token (`GET /api/tags`) and reports where it comes from
2. API token (optional fallback): the person gets one with the README's snippet (step 4), which saves it in the keyring (service `buxfer-mcp`, entry `api-token`)
   - Server reads it on every request (so keyring changes apply without a restart) from the keyring, else from `BUXFER_TOKEN` (copied into the keyring once on start when possible)
   - Token appended as query parameter to all public API requests

### API Communication Pattern
```python
# Website API: session cookie; a write gets Buxfer's form first, then posts it
GET https://www.buxfer.com/apix/accounts
POST https://www.buxfer.com/w/transaction/add?__mode=async

# Public API (fallback, reads only): token passed as query parameter (not header)
GET https://www.buxfer.com/api/accounts?token=YOUR_TOKEN
```

### Tool Implementations

#### 1. save_transaction
**Purpose**: Create or change a financial transaction in Buxfer. With `transaction_id` it patches that transaction (only the fields passed); without it, it creates one

**Key Features**:
- Supports all transaction types (expense, income, transfer, loan, etc.)
- Flexible account specification (by ID or name)
- Optional date, tags, and status parameters
- Returns formatted confirmation with transaction details
- Changing one side of a transfer keeps the other. When a transfer gets an account that may already have its own copy, nothing is saved (`transfers.check_copies`; docs/design.md, Safeguards)

**Validation**:
- Requires: description, amount, account identifier (transfers: either that, or both `from_account_id` and `to_account_id`)
- Amount is a number (`inputs.OptionalNumber`); a string with a number, commas included, is taken too
- Date format: YYYY-MM-DD
- Status: cleared, pending or reconciled
- Tags must already exist; amount more than 0; date 1980 to 2999; memo up to 1,000 characters
- Write policy (`write_policy.py`, env vars `BUXFER_WRITES`, `BUXFER_WRITE_ACCOUNTS`, `BUXFER_WRITE_TAGS`) must allow the kind of write, the account(s), and any tag added or removed (`write_policy.check_transaction_tags`; a tag that stays isn't checked)

**API Endpoint**: website add/edit form posted to `/w/transaction/add` (read back from `/apix/transaction`)

#### 2. list_accounts
**Purpose**: Retrieve all user accounts with current balances

**Key Features**:
- No parameters needed
- Returns all accounts with IDs, names, banks, balances
- No currency symbol or grand total: the API does not give currencies, and accounts may differ
- Shows the last sync date for accounts that can sync

**Response Format**:
- Emoji indicators for visual clarity
- Amounts with two decimals, and the account's currency when it isn't the default

**API Endpoint**: `GET /apix/accounts` (website), `GET /api/accounts` (fallback)

#### 3. list_transactions
**Purpose**: Query transactions with extensive filtering options

**Key Features**:
- Multiple filter types (account, tag, date, status)
- Keyword search (`keywords`, `match_type`) and `amount` filters (website only)
- One line per transaction (`transaction_row`), at most 40,000 characters per answer. Looks through up to `limit` rows (default 50, max 500); an answer that isn't the end gives the next `start` (from 1, counting Buxfer's own list, rows left out included)
- Flexible date ranges (start/end or month)
- Status filtering (pending/cleared/reconciled)
- Only transfers show as `From --> To`; expenses show as negative
- Buxfer leaves future transactions out unless the query has `keywords`; a list or count says so, unless it ends today or earlier
- `raw=true` returns Buxfer's JSON, always one object, values whole, with a `notice` that it's data, `next_start`, `cut_for_size` and `notes`; invisible characters are `\u` escapes
- Memo, currency, split and attachment flags come from the website only; the public API doesn't have them

**Filter Combinations**:
- Account + Date Range
- Tag + Month
- Status + Account
- Any combination supported by API

**API Endpoint**: `GET /apix/transactions` (website, 10 to 50 per request; up to `limit` per call), `GET /api/transactions` (fallback, 100 per page)

#### 4. count_transactions
**Purpose**: Count transactions by status, and by account with `by_account=true` (up to three more requests per account)

Takes the filters of `list_transactions` in the same form; `account_id` may hold several ids. Website only, never the public API. The numbers are the totals on the website's list page (`apix.fetch_total`, `/a/transactions`).

#### The other tools

The overview above and docs/design.md describe them; each tool's own description lists its arguments.

### Error Handling

The server implements comprehensive error handling:

1. **Credentials**: Without a website session, or a token where one will do, a tool answers 🔒 and asks for `sign_in`
2. **HTTP Errors**: Catches and reports connection/timeout issues
3. **API Errors**: Parses Buxfer API error responses
4. **Parameter Validation**: Validates required parameters
5. **Graceful Degradation**: Returns user-friendly error messages, starting with ❌ or 🔒 so that `@tool` marks them with `isError`. Start every failure that way, and never a write that Buxfer accepted: once a write's POST is answered `OK`, catch every read-back failure and return `writes.unchecked` (⚠️). A POST without a clear answer raises `apix.UnsureError`

### Response Formatting

All tools return text only (`structured_output=False`, docs/ADR/0003), with:
- **Marked Data**: Buxfer's text quoted, in one `<buxfer-data>` block
- **Emoji Indicators**: ✅ Success, ❌ Error, ℹ️ Info, 📊 Data, 📋 Lists
- **Structured Data**: Hierarchical display with clear sections
- **Currency Formatting**: Proper decimal places and thousand separators
- **Status Badges**: Clear indication of transaction/account states

## Claude Desktop Configuration

### Configuration File Location
- **MacOS**: `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Windows**: `%APPDATA%\Claude\claude_desktop_config.json`

### Configuration Structure
```json
{
  "mcpServers": {
    "buxfer": {
      "command": "/absolute/path/to/buxfer-mcp/.venv/bin/python",
      "args": [
        "/absolute/path/to/buxfer-mcp/buxfer_server.py"
      ]
    }
  }
}
```

### Configuration Notes
- The server runs directly via Python; Docker is not used.
- `command` should point at the Python interpreter that has the dependencies installed (a `.venv` is recommended).
- No credentials are needed in `env` when the token is in the keyring; `"env": {"BUXFER_TOKEN": "..."}` is the plain-text fallback.
- Writes need `"BUXFER_WRITES"` in `env`: `on` for every kind, or a list of kinds (`transactions, tags, rules, repeats, budgets, sync`); `"BUXFER_WRITE_ACCOUNTS"` limits every write to account names, `*` patterns or ids, `"BUXFER_WRITE_REPEATS"` limits writes to repeating transactions to names, patterns or ids, and `"BUXFER_WRITE_TAGS"` limits tag writes, budgets, rules' tags and the tags put on or taken off transactions to tag names or patterns (defaults: all). `"BUXFER_ALLOW_DELETE"` and `"BUXFER_ALLOW_RECONCILE"` (default yes) set to `no` refuse every delete (split pieces included) and every change to Reconciled (rules included): a tool that deletes calls `write_policy.check_delete` first, and one that sets a status calls `check_reconcile`. An unknown `BUXFER_WRITE…` or `BUXFER_ALLOW…` name, another `BUXFER…` name within two letters of a setting, an empty limit, one with `all` or `*` beside other entries, or an unclear yes/no makes every tool refuse (`write_policy.settings_problem`): add a new setting of either prefix to `SETTINGS`, and any other to `KNOWN`.
- `"BUXFER_BULK_MAX_WITHOUT_DIALOG"` (default 5) caps a bulk write when the app has no confirmation dialog; `"BUXFER_AUDIT_LOG"` (a folder, or `off`) and `"BUXFER_AUDIT_LOG_VALUES"` set the log of writes.
- `"BUXFER_REQUEST_DELAY"` (seconds, up to 5) lengthens the gap after every request to Buxfer, e.g. for live tests.
- Server name "buxfer" can be customized.

## Usage Patterns

### Natural Language Examples

**Account Management**:
- "Show me all my Buxfer accounts"
- "What's my total balance across all accounts?"
- "List my checking account details"

**Transaction Creation**:
- "Add a $50 grocery expense to my Cash account"
- "Record a $2000 paycheck as income to my checking account"
- "Log a $30 restaurant expense with tag 'dining out'"

**Transaction Queries**:
- "Show my recent transactions"
- "List all expenses from last month"
- "Find all pending transactions in my credit card account"
- "Show me the next 50 transactions"
- "How many transactions still need reconciling?" (`count_transactions`)

### Parameter Combinations

**Date Filtering Options**:
1. Specific range: `start_date="2024-01-01", end_date="2024-01-31"`
2. Month shorthand: `month="jan 2024"`
3. Partial month: `month="jan"`

**Account Filtering Options**:
1. By name: `account_name="Checking"`
2. By ID: `account_id="abc123def456"`

**Transaction Types**:
- expense, income, transfer, refund, payment
- loan, investment_buy, investment_sell
- sharedBill, paidForFriend, settlement

## Best Practices for Claude

### When to Use Each Tool

**Use save_transaction when**:
- User wants to record a new expense or income
- User mentions spending, earning, or financial activity
- User describes a transaction that needs logging

**Use list_accounts when**:
- User asks about their financial accounts
- User wants to see balances
- User needs account IDs for transaction creation

**Use list_transactions when**:
- User wants to review past transactions
- User asks about spending history
- User needs to find specific transactions
- User wants spending analysis by category/time

For every other tool, its own description says when to use it.

### Conversation Flow Recommendations

1. **Account Discovery First**: 
   - When adding transactions, first list accounts if user doesn't specify
   - Confirm account names before creating transactions

2. **Progressive Filtering**:
   - Start with broad queries, then narrow down
   - Use pagination for large result sets

3. **Date Handling**:
   - Default to recent data if no date specified
   - Suggest date ranges for better results

4. **Error Recovery**:
   - If transaction fails, suggest checking account names
   - Offer to list accounts if identifier invalid

## Limitations and Constraints

### API Limitations
- 10 to 50 transactions per request on the website, 100 on the public API
- The website session and the token may expire (sign in again, or save a new token)
- Rate limiting may apply (not documented); a 429 or 503 pauses every request (`pacing.py`)

### Server Limitations
- Read-only except save_transaction (create and edit), edit_transactions (bulk edit), split_transaction, unsplit_transaction, upload_statement (upload), delete_transactions, the tag and rule tools, save_repeat (create and change), delete_repeat, save_budget (create and change), delete_budget and sync_accounts
- A sync covers every linked account; one account can't be synced by itself, and bank sign-ins are up to the person
- A budget's period, type and start can't be changed, and a deleted period can't be put back
- A transfer's side can be changed, not emptied
- A split transaction's own fields (memo, url, ...) can't be edited while it's split: remove the split, edit, split again
- A date of a repeating transaction (reminder) that was changed by itself, or is the only one left, can't be changed again here
- No loan/group/contact management

### Runtime Limitations
- Requires Python 3.11+ with dependencies installed
- Network access required for API calls

## Troubleshooting Guide

### Common Issues

**"Not signed in to Buxfer's website"**
- Ask Claude to sign in to Buxfer (`sign_in`)

**"No Buxfer API token"** (only the fallback needs one)
- Check the keyring entry (service `buxfer-mcp`, entry `api-token`) or `BUXFER_TOKEN` in the config
- Verify no extra spaces in token
- Confirm token hasn't expired

**"Connection refused"**
- Check internet connectivity
- Test Buxfer API availability

**"Unexpected response format"**
- May indicate API changes
- Check Buxfer API status
- Sign in again with `sign_in`

**"Module not found" / import errors**
- Ensure dependencies are installed (`pip install -r requirements.txt`)
- Confirm `command` points at the interpreter where they were installed

### Debugging Steps

1. **Check Dependencies**:
   ```bash
   .venv/bin/python -c "import mcp, httpx; print('ok')"
   ```

2. **Test the Credentials**: ask Claude to sign in to Buxfer. `sign_in` checks the website session, and the API token if one is saved

3. **View Server Logs**:
   - Check Claude Desktop developer console
   - Look for the server's stderr output

## Extension Possibilities

### Potential Future Features
1. **Budget Management**: Change a budget's period, type or start (docs/ADR/0005)
2. **Repeating transactions**: Change a date again that was already changed by itself (docs/ADR/0004)

What's out of scope is listed in docs/design.md.

### Adding New Tools

To add a new tool:

1. **Define the tool function** in the `tools/` module for its kind (or a new module, added to `tools/__init__.py`):
```python
from ..app import READ_ONLY, tool

@tool(name="list_things", title="List things", annotations=READ_ONLY)
async def list_things(param: str = "") -> str:
    """Single-line description of the tool."""
    # Implementation
    return "Formatted result"
```

2. **Add API call**:
```python
result = await apix.fetch_items("things")  # website API; public_api.make_buxfer_request for the public API
```

3. **Format response**:
```python
return answer(f"📋 **Things** ({len(result)})", [f"• {name_of(t)} (ID {ident(t.get('id'))})" for t in result])
```
Add a scenario to `tests/test_marking.py`, so hostile text is tried in it.

4. **Restart Claude Desktop** to pick up the new tool.

## Security Considerations

### Token Management
- **Storage**: OS keyring; plain-text Claude config only as a fallback
- **Transmission**: Only via HTTPS to Buxfer API
- **Exposure**: Never logged or displayed
- **Rotation**: Regenerate periodically for security

### Data Privacy
- All data stays between user, Claude, and Buxfer
- No third-party data sharing
- No local storage of financial data, unless `BUXFER_AUDIT_LOG_VALUES=on`; the audit log otherwise holds ids and field names only
- Logs contain no sensitive information

### Best Practices
1. Use strong Buxfer password
2. Regenerate token if compromised
3. Don't share Claude config file
4. Keep Python dependencies updated
5. Monitor API usage for anomalies

## Performance Considerations

### Optimization Strategies
- **Long lists**: Follow the `start` each answer gives
- **Filtering**: Apply filters to reduce data transfer
- **Caching**: Consider caching account list (rarely changes)
- **Async**: All API calls are async for better performance

### Expected Response Times
- List accounts: < 1 second
- Add transaction: < 2 seconds
- List transactions (100): < 2 seconds
- List transactions on the website: 10 to 50 per request, one request at a time

## Maintenance

### Regular Tasks
1. **Sign in again**: When the website session expires; the same for the token, if one is saved
2. **Dependency Updates**: Update Python packages
3. **API Monitoring**: Watch for Buxfer API changes

### Update Procedure
```bash
# Pull latest code
cd buxfer-mcp

# Update dependencies if needed
source .venv/bin/activate
pip install -r requirements.txt

# Restart Claude Desktop
# No config changes needed
```

## Support Resources

### Documentation
- Buxfer API: https://www.buxfer.com/help/api/
- MCP Python SDK: https://github.com/modelcontextprotocol/python-sdk
- Python: https://docs.python.org/3/

### Community
- MCP Discord: For MCP-related questions
- Buxfer Support: For API-specific issues

---

**Version**: 1.1.0 (see `version.py`)  
**Last Updated**: December 2026  
**Compatibility**: Claude Desktop with MCP support  
**Python Version**: 3.11+  
**MCP Version**: Python SDK 2.4.0 (`requirements.txt`)
