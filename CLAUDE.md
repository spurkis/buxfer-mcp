# Buxfer MCP server: guide for agents working on the code

An MCP server that reads and changes a person's Buxfer data: accounts, transactions, tags, budgets, rules, repeating transactions, statement uploads, downloads, bank syncs and membership. This file holds the code layout and the rules for changing it. What each tool does and why is elsewhere:

| For | Read |
| --- | --- |
| Setting up, every setting, troubleshooting | [README.md](README.md) |
| The server as built: scope, safeguards, write permissions, credentials | [docs/design.md](docs/design.md) |
| Why a design was chosen | [docs/ADR/](docs/ADR/README.md): 0002 marking and lists, 0003 text only, 0004 repeats, 0005 budgets, 0006 sync, 0007 download |
| Buxfer's website routes, forms and surprises | [docs/website-api.md](docs/website-api.md) |
| Unit, live and end-to-end tests | [docs/testing.md](docs/testing.md) |
| Threats and accepted risks | [docs/threat-model.md](docs/threat-model.md) |
| Roles and pull requests | [docs/workflow.md](docs/workflow.md) |
| The project website, made from README.md and docs/ | [docs/design.md](docs/design.md#website) |

A tool's arguments are in its own description and schema. Update the docs a change makes wrong in the same PR, this file included.

## Rules

**Private data**
- Never read, store or log the Buxfer password or session cookie. The person types the password into Buxfer's own page.
- This repo is public: no real names, ids, amounts or live URLs anywhere in it.
- The code is under the Apache License 2.0 and is the project's own. Commits before the licence hold code from the upstream projects (see "License" in README.md): don't copy from those commits or those projects.
- Never log an exception's text, which may hold Buxfer's (`formatting.place` gives what may be logged).

**Requests to Buxfer**
- Website calls stay in `apix.py` and `pages/`. The server doesn't use Buxfer's public API or its token: don't bring them back.
- Every request goes through `pacing.read` or `pacing.write` (any POST). Never add a delay in a tool, and never send a write again.
- Never open `/sync?accountId=`, which may start a sync, and never start a sync in a test without the maintainer's yes for that run.
- Live tests write only to test accounts and test tags ([docs/testing.md](docs/testing.md#live-tests)).
- Never call a tool of any Buxfer server but `buxfer-mcp-test`, not even to read: another one may be the person's everyday server, open to real data. If `buxfer-mcp-test` isn't there, say so and stop. A hook refuses the others, but [it doesn't run in cloud threads](docs/testing.md#the-test-only-server), so there this rule is all there is.

**Writes**
- Run every write tool's work through `writes.save(work, doing)`. It holds the lock that makes saves run one at a time, and isn't re-entrant. Check arguments that need no request before it.
- Check the write limits first, with `write_policy.check` or `check_on`, or a check that calls one. `apix.py` refuses to send a POST when none passed in the same tool call; `site_request(reads=True)` is only for a POST that changes nothing.
  - A tool that deletes also calls `write_policy.check_delete` first, and one that sets a status calls `check_reconcile`.
  - A write to transactions that exist calls `writes.check_transactions`, which refuses one whose accounts can't be read while accounts are limited.
  - A rule goes through `check_rule_policy`, and a statement file through `statements.check`: with accounts limited, both refuse what can't be shown to stay in the allowed accounts.
  - A budget without an account is for all accounts: `check_account` in `tools/budgets.py` refuses it unless every account is allowed.
- A bulk write asks through `writes.confirmed`, which lets go of the lock during the dialog and reads again if another save ran.
- Call `audit.write(ids, fields, before=...)` just before sending, and `audit.done(...)` after reading back. Values go only in `before` and `after`, which are kept only with `BUXFER_AUDIT_LOG_VALUES=on`.
- Read back what was saved. Once Buxfer has answered `OK`, catch every read-back failure and return `writes.unchecked` (⚠️), never a failure. A POST without a clear answer raises `apix.UnsureError`.
- `apply_to` never has a default in the server: the tool's description tells the agent what to do when the person didn't say.

**Answers**
- Never put text from Buxfer in an answer as it came. Use `quote` (free text), `quote_memo`, `name_of`, `ident`, `day`, `word` or `fmt_amount`, and pass those lines as `rows` to `answer(head, rows, *notes)`, which makes the one `<buxfer-data>` block. Our own words go in `head` and `notes`.
- Any list that can grow goes through `listing.transactions` or `listing.whole`, which cut it to `MAX_ANSWER` characters and give the next `start`.
- Start every failure with ❌ or 🔒, so that `@tool` marks it with `isError`.
- Raise `Problem` (or `apix.BuxferError`), never a bare `ValueError`: our words as the text, Buxfer's message in `says=`, other Buxfer text, quoted, in `rows=`. Any other exception is treated as foreign: quoted in the answer, and logged with its type and place only.
- Answer with `failure(e)`, and use `explain(e)` to build one error into another. After a write was sent, use `explain_sent(e)`, which drops "nothing was changed".
- Say a record is "not found" only for `apix.RefusedError`, and why one can't be changed with `writes.why_locked`. A `BusyError` isn't a `ValueError`: let it through.
- A tool that saves a file answers with its path, never its contents.

**Tools and arguments**
- Name a tool in snake_case, verb first: `list_` + a plural for a read, `save_` for create or change (the id decides), `delete_` for a delete, else its own verb (`upload_statement`, `sign_in`).
- Give a number, list or fixed choice a type from `inputs.py`, never a plain `str`, and derive an object inside an argument from `Strict`. A tool turns lists and numbers back into text with `joined` and `number_text`.
- Describe an argument on the argument, with `inputs.about(type, "text")`, and only what its name and choices don't say. The tool's description says what it does, what can't be undone, and what the agent must ask or tell the person when no code can enforce it (`tests/test_inputs.py` lists those). Leave out sign-in and write limits, as the refusal explains them.
- When you remove an argument, name it in `@tool(removed={...})` with what to use instead.
- A new setting that starts with `BUXFER_WRITE` or `BUXFER_ALLOW` goes in `write_policy.SETTINGS`, and any other in `KNOWN`.
- Save a file on the computer only with `files.target`, called before any request to Buxfer, then `files.save`.

## Code layout

The code is in `src/buxfer_mcp/`. `buxfer_server.py` at the root only starts the server (Claude Desktop configs run it by path); `python -m buxfer_mcp` and the `buxfer-mcp` script do the same.

| File | What it holds |
| --- | --- |
| `server.py` | `main()`; importing `tools/` registers every tool |
| `app.py` | the `MCPServer` object, the logger, the annotations (`READ_ONLY`, `WRITE`, `SAVES_FILE`, `SIGN_IN`) and `@tool`, which registers a tool, marks failures and writes the audit log. It refuses arguments a tool doesn't take |
| `inputs.py` | the argument types |
| `tools/` | one module per kind of Buxfer data: `accounts`, `sync`, `tags`, `budgets`, `repeats`, `transactions` (list, count, save), `bulk` (delete, bulk edit), `splits`, `upload`, `download`, `rules`, `membership`, `sign_in`. `__init__.py` sets the order apps list them in |
| `website.py` | helpers for tools that use the website: `signed_in` (runs a tool's work and turns errors into answers), name lookups |
| `writes.py` | the lock, checks and confirmations that write tools share |
| `write_policy.py` | the write limits, from the `BUXFER_WRITE…` and `BUXFER_ALLOW…` settings |
| `statements.py` | with accounts limited, checks that nothing in a statement file can name another account |
| `transfers.py` | looks for a likely copy of a transfer before `save_transaction` gives it another account |
| `apix.py` | the website client: errors, the session, the requests that every page and form goes through, and the `/apix` reads. A request opens its client with `connect` and calls `check_signed_in` on the answer. Every form, and every page read with `site_request`, goes through `site_url`; the other requests use fixed paths or their own check. A new dialog's form address goes in `FORM_ACTIONS`, unless its caller checks it |
| `pages/` | what is particular to one part of Buxfer's website, its requests and how its HTML is read: `repeats` (the calendar), `budgets`, `sync`, `upload`, `membership`, `export`, and `assets`, which fetches a page's stylesheets and images without the session, only from its `HOSTS`. Call them as `pages.budgets.…`. When Buxfer changes a page, start here |
| `forms.py` | reads a form's fields, check boxes and choices from HTML. Buxfer's own dropdowns aren't `<select>`s |
| `pacing.py` | the gate for every request: gaps, and back-off on 429 and 503 |
| `formatting.py`, `listing.py` | how answers and long lists are written |
| `audit.py` | the log of writes and saved files |
| `files.py` | saving a file. `safe_html.py` reduces a web page to text and layout first, with the look that `pages/assets.py` got built in, `print_pdf.py` prints it as a PDF in its own process, and `exports.py` checks a transactions export |
| `credentials.py` | the session: OS keyring, else an environment variable |
| `login.py`, `default_browser.py` | the sign-in window, run in its own process |
| `fonts/` | Lato, the website's font, with its licence |
| `version.py` | the version |

Python 3.11 or later, MCP Python SDK 2.x (`MCPServer`), httpx, stdio.

Dependencies go in `requirements.in`. Never edit `requirements.txt` by hand: it's made from that file, with hashes ([docs/design.md](docs/design.md#dependencies)).

## Add a tool

1. Write it in the `tools/` module for its kind, or a new module added to `tools/__init__.py`:

   ```python
   @tool(name="list_things", title="List things", annotations=READ_ONLY)
   async def list_things(search: inputs.about(str, "Text in the name, in any case") = "", start: inputs.Start = 1) -> str:
       """Get Buxfer's things, with their IDs."""
       async def website():
           return listing.whole("📋 **Things**", "things", await apix.fetch_items("things"),
                                lambda t: f"• {name_of(t)} (ID {ident(t.get('id'))})",
                                lambda t, text: text in str(t.get("name") or "").lower(), search, start)
       return await signed_in(website, "listing things")
   ```

2. Add a scenario to `tests/test_marking.py`, so hostile text is tried in it, and a call of the tool to `CALLS` in `tests/support.py`, which runs it through the tests that every tool must pass.
3. Add it to the scope table in `docs/design.md` and to the README. A change to a tool's name, description, arguments or answers also needs the [end-to-end cases](docs/testing.md#end-to-end-tests).

## Tests

Run `.venv/bin/python -m pytest tests/`. They never call Buxfer. Shared helpers are in `tests/support.py`; use them rather than copy one. They patch functions where they're defined, so call across modules through the module (`apix.fetch_items`, `pages.budgets.fetch_budget_entries`, `writes.read_url`) rather than importing those names.
