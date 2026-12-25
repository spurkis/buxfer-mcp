"""Lists that can be long: a list starts at any record, is cut to a size every app can take, and says where to go
on. See docs/ADR/0002-safer-shorter-reads.md, decision 3.

Positions count Buxfer's own list from 1, including the records we leave out, so following the start that each
answer gives reaches every record once.
"""
from .formatting import ROW_FIELDS, answer, as_json, filters_line, quote, raw_json, transaction_row

MAX_ANSWER = 40_000  # characters: well inside the limits of claude.ai (150,000) and Claude Code (25,000 tokens)
RESERVED = 1_500     # of those, for the block's marks, our heading and notes, and the source

BAD_START = "❌ Error: start must be 1 or more"

class Rows:
    """The records of one answer, added until it is full."""

    def __init__(self, room):
        self.items, self.texts, self.room = [], [], room
        self.checked = 0      # records looked at, whether shown or not
        self.next = None      # the position to go on from, when there is more
        self.full = False     # whether it stopped because the answer reached its size

    def add(self, position, item, text):
        """Whether it fitted. The first always does, or no call could get past it."""
        size = len(text) + 6  # and what goes between two
        if self.items and size > self.room:
            self.next, self.full = position, True
            return False
        self.items.append(item)
        self.texts.append(text)
        self.room -= size
        return True

async def collect(fetch, start, limit, keep, render, room):
    """Look through up to limit records from start on, fetching no page past the one that fills the answer.

    fetch(position) gives the page that holds a position: (position of its first item, items, position of the next
    page or None)."""
    rows, position, last = Rows(room), start, start + limit - 1
    while True:
        first, items, following = await fetch(position)
        for at, item in enumerate(items, first):
            if at < position:
                continue
            if at > last:
                rows.next = at
                return rows
            if keep(item) and not rows.add(at, item, render(item)):
                return rows
            rows.checked += 1
        if following is None or following > last:
            rows.next = following
            return rows
        position = following

async def transactions(fetch, start, limit, keep, shape, filters, raw, notes=()):
    """The answer of list_transactions. shape(item) gives what transaction_row takes; filters: the ones used."""
    def render(item):
        return as_json(item).replace("\n", "\n    ") if raw else transaction_row(*shape(item))

    used = "\n\n" + filters_line(filters) if filters else ""
    rows = await collect(fetch, start, limit, keep, render, MAX_ANSWER - RESERVED - (0 if raw else len(used)))
    notes = [n for n in notes if n]
    if raw:
        return raw_json({"start": start, "returned": len(rows.items), "checked": rows.checked, "more": bool(rows.next),
                         "cut_for_size": rows.full, "next_start": rows.next, "notes": notes, "transactions": rows.items})
    last = rows.next - 1 if rows.next else start + rows.checked - 1
    go_on = f"ask again with start={rows.next}"
    if rows.items:
        head = f"📋 **Buxfer Transactions** {start} to {last}"
        left_out = rows.checked - len(rows.items)
        if left_out:
            head += f" ({len(rows.items)} shown; {left_out} left out: another type, tagged or forecast)"
        if rows.full:
            head += f"; stopped at the size limit, so there are more: {go_on}"
        elif rows.next:
            head += f"; there may be more: {go_on}"
        return answer(head + used, [ROW_FIELDS, *rows.texts], *notes)
    if rows.next:
        return answer(f"ℹ️ None of the {rows.checked} transactions checked ({start} to {last}) fit, but there may be more: "
                      f"{go_on} (limit can be up to 500)", (), *notes)
    return answer("ℹ️ No transactions found matching your criteria" if start == 1 else
                  f"ℹ️ No more transactions match from start={start} on", (), *notes)

def whole(title, kind, items, render, matches, search="", start=1):
    """The answer for a list that Buxfer sends whole. matches(item, needle): whether a search (lower case) finds it."""
    needle = search.lower()
    found = [(at, i) for at, i in enumerate(items, 1) if not needle or matches(i, needle)]
    asked = f" matching {quote(search)}" if search else ""
    rows = Rows(MAX_ANSWER - RESERVED - len(asked))
    for at, item in found:
        if at >= start and not rows.add(at, item, render(item)):
            break
    if not rows.items:
        more = f" from start={start} on" if start > 1 and found else ""
        return f"ℹ️ No {kind} found{asked}{more} ({len(items)} in total)"
    head = f"{title} ({len(found)} of {len(items)}{asked})" if search else f"{title} ({len(items)} total)"
    if len(rows.items) < len(found):
        head += f", {len(rows.items)} shown"
    if rows.next:
        head += f"; stopped at the size limit: for more, ask again with start={rows.next}"
    return answer(head, ["\n\n".join(rows.texts)])

def tags(items, render, search="", start=1):
    """The answer of list_tags, from either API."""
    return whole("🏷️ **Buxfer Tags**", "tags", items, render,
                 lambda t, needle: needle in str(t.get("name") or "").lower(), search, start)
