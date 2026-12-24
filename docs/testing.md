# Testing

How the server is tested: unit tests that never touch Buxfer, and live tests of the website API on test data only. Route details are in [website-api.md](website-api.md); the safeguards the tests protect are in [design.md](design.md).

## Unit tests

Run them as the README says (`python -m pytest tests/`). They never call Buxfer: each test fakes Buxfer's replies, and `tests/conftest.py` keeps the real keyring, session, write settings and audit log away, so a signed-in machine is safe. Fakes use made-up ids and names only.

The fakes should copy what Buxfer really does, and cover at least:

- The add form (`GET /transaction/add?__mode=async`): JSON with a minimal `html` form and an `authToken`.
- Posting it (`POST /w/transaction/add?__mode=async`): `status=OK` for valid input, and `status=ERROR` with Buxfer's exact messages for a memo over 1,000 characters, a date before 1980, a negative amount, and a transfer with neither account. The request must carry `__authToken`, `x-requested-with` and `periodUnit=never`.
- Reading back (`GET /apix/transactions`): pages of 10 with a per-page `numTotalItems`, a transfer (`fromAccount` and `toAccount`), a one-sided transfer, a zero amount, and no future rows unless the query has `keywords`, even with a date range. A keyword search may miss a row for about a second after it's saved.
- The edit form (`GET /transaction/edit?id=&__mode=async`): `url`, `memo`, `status` and a future date; and the generic error page for an unknown id.
- A busy Buxfer: 429 and 503, with and without `Retry-After`, at each step of a save. Real Buxfer has not been seen to send either. A fake clock (`tests/test_pacing.py`) keeps these from waiting.
- An expired session: Buxfer's generic "Sorry, an error was encountered" page, which the server must report as a sign-in problem, not a failed write.
- Hostile text: quotes, line breaks, a forged `</buxfer-data>` line and invisible characters, wherever Buxfer has free text, its error messages included. `tests/test_marking.py` runs each tool with plain and hostile text and compares the answers; add a scenario there for any new tool or answer that shows Buxfer's text.

Server-side checks the tests should cover: `periodUnit` is pinned to `never`; an amount of 0 is refused before posting (Buxfer accepts it, which a bookkeeper almost never wants); dates outside 1980 to 2999 are refused; the new id is found by reading back.

## Live tests

Buxfer doesn't document its website API, so every route in [website-api.md](website-api.md) was checked live, on test data only. Any new live test follows the same rules:

- **Test accounts only:** accounts whose type is `TEST` (here, Test Account A and Test Account B). Never write to a real account.
- **Test tags only:** tags under `Test`. Never put a real tag on a test transaction, and give test repeating transactions, budgets and rules only test accounts and tags.
- **Check before each write:** every scripted write checks the account, the tags and `periodUnit=never` before posting.
- **Compare before and after:** before writing rules, repeats or budgets, save the whole list, and compare it after every write; the real records must not change. A test rule's account filter is a test account. Buxfer's own rules can run on imported or changed rows, so a real rule can tag a test row.
- **A human pace:** requests run several seconds apart (`BUXFER_REQUEST_DELAY`, e.g. `3`, sets this in the server).
- **Nothing live in git:** no real ids, names, URLs or account details in code, tests, docs or commit messages. Unit tests use made-up ids.
- **Test transactions stay** in the test accounts as read fixtures until the website writes are finished.

## Not yet tested live

- Investment and IOU transactions (`investmentType`, `iouType`, `paidBy`, `paidFor`, `loanedBy`, `borrowedBy`, `settlePaidBy`, `settlePaidFor`, `p-name-N`/`p-amount-N`, `s-name-N`/`s-amount-N`, `isEvenSplit`). Out of scope.
- Unicode and HTML in transaction text fields (tag names are tested), amounts with more than 2 decimal places, and dates in other formats.
- `/split/delete?tid=` (the split dialog's Delete Transaction).
- Moving a tag to a new parent, and changing a budget's account: both were sent, but not checked before the test record was deleted.
- Whether a session's lifetime, a captcha or two-factor sign-in cause trouble in practice.
