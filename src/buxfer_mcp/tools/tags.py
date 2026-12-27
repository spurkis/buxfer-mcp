"""Tags: list_tags, save_tag and delete_tags."""
from mcp.server.mcpserver import Context

from .. import apix, audit, credentials, inputs, listing, public_api, write_policy, writes
from ..app import READ_ONLY, WRITE, logger, tool
from ..formatting import Problem, answer, failure, ident, name_of, quote
from ..inputs import joined
from ..website import website_or_public, with_note, with_source
from ..writes import DELETE_MAX, SIDES, confirm_items, side_ids, split_refs

def format_tag(tag):
    text = f"• {name_of(tag)}\n  ID: {ident(tag.get('id'))}"
    parent_id = tag.get("parentId")
    if parent_id and parent_id != -1:
        text += f" | Parent ID: {ident(parent_id)}"
    return text

def tag_line(tag):
    return f"• {name_of(tag)} (ID {ident(tag.get('id'))})"

@tool(name="list_tags", title="List tags", annotations=READ_ONLY)
async def list_tags(search: str = "", start: int = 1) -> str:
    """Get Buxfer's transaction tags with their IDs and parent tags. search keeps tags whose full name contains the text, case-insensitive. A long list is cut: the answer then gives the start to ask for next."""
    logger.info("Fetching tags list")
    if start < 1:
        return listing.BAD_START

    async def website():
        return listing.tags(await apix.fetch_items("tags"), format_tag, search, start)

    async def public():
        return await public_api.public_tx_tags(search, start)

    return await website_or_public(website, public, start)

# === TAGS: create, rename/move, delete (website) ===

TAG_PART_MAX = 100

def tag_path(name):
    """A full tag name, tidied ('A/ B' -> 'A / B'), after checking what Buxfer accepts."""
    parts = [p.strip() for p in str(name).split("/")]
    if not name or not all(parts):
        raise Problem(f"{name!r} isn't a tag name (give the full name, e.g. 'Parent / Child')")
    for p in parts:
        if "," in p or '"' in p:
            raise Problem(f"Tag names can't hold a comma or a double quote: {p!r}")
        if len(p) > TAG_PART_MAX:
            raise Problem(f"Each part of a tag name is at most {TAG_PART_MAX} characters: {p[:20]!r}...")
    return " / ".join(parts)

def split_tag(path):
    """'A / B / C' -> ('A / B', 'C')."""
    head, _, last = path.rpartition(" / ")
    return head, last

async def tags_by_name():
    tags = await apix.fetch_items("tags")
    return {str(t.get("name", "")).lower(): t for t in tags}, tags

def find_tag(by_name, tags, ref):
    """A tag by id or full name."""
    ref = str(ref).strip()
    if ref.isdigit():
        for t in tags:
            if str(t.get("id")) == ref:
                return t
        raise Problem(f"No tag with id {ref} (see list_tags)")
    t = by_name.get(tag_path(ref).lower())
    if not t:
        raise Problem(f"No tag named {quote(ref)} (see list_tags; give the full name)")
    return t

def tags_under(tag, tags):
    """Every tag under this one, at any depth, by full name or by parent id."""
    start = f"{tag.get('name')} / ".lower()
    under, ids, more = [], {str(tag.get("id"))}, True
    while more:
        more = [t for t in tags if str(t.get("id")) not in ids
                and (str(t.get("name")).lower().startswith(start) or str(t.get("parentId")) in ids)]
        ids |= {str(t.get("id")) for t in more}
        under += more
    return under

def check_tags_under(old, new, under):
    """Before a rename, which gives the tags under this one a new full name too: with tags limited, each must be allowed
    as it is and as it would be."""
    if write_policy.allowed_tags() is None or not under:
        return
    start = f"{old} / "
    names = [str(t.get("name")) for t in under]
    if any(not n.lower().startswith(start.lower()) for n in names):
        raise apix.BuxferError("Buxfer's list of tags doesn't agree on which are under this one; nothing was changed")
    try:
        write_policy.check_tags([*names, *(f"{new} / {n[len(start):]}" for n in names)])
    except write_policy.PolicyError as e:
        raise write_policy.PolicyError(f"Renaming a tag renames the tags under it too, and nothing was changed. {e}",
                                       e.rows) from None

async def website_save_tag(name, tag_id, new_name):
    by_name, tags = await tags_by_name()
    if tag_id or new_name:
        tag = find_tag(by_name, tags, tag_id or name)
        old = tag.get("name")
        new = tag_path(new_name or name if tag_id else new_name)
        write_policy.check_tags([old, new])
        under = tags_under(tag, tags)
        check_tags_under(old, new, under)
        if new.lower() == str(old).lower():
            return answer("ℹ️ The tag already has that name; nothing changed.", [tag_line(tag)])
        if new.lower() in by_name:
            raise Problem("There's already a tag with that name; nothing was changed", [tag_line(by_name[new.lower()])])
        parent, last = split_tag(new)
        if parent and parent.lower() not in by_name:
            raise Problem(f"No parent tag named {quote(parent)}: create it first")
        try:
            await writes.check_tag_budgets([tag, *under], writes.RENAMES_BUDGET)
            await check_tag_uses([tag, *under])
        except Problem as e:
            raise apix.BuxferError(f"Nothing was changed: the check of where the tag is used failed. {e}", rows=e.rows) from None
        token, action, fields = await apix.get_form("/tag/edit", {"id": tag.get("id")})
        if str(fields.get("id")) != str(tag.get("id")):
            raise apix.BuxferError("Buxfer's edit form is for a different tag; nothing was changed")
        fields.update({"newName": last, "parentTagName": by_name[parent.lower()].get("name") if parent else ""})
        audit.write([tag.get("id")], ["name"], before={str(tag.get("id")): old}, action="edit")
        await apix.post_form(action, token, fields)
        try:
            got = (await tags_by_name())[0].get(new.lower())
            if not got or str(got.get("id")) != str(tag.get("id")):
                raise apix.BuxferError(f"tag {ident(tag.get('id'))} doesn't read back with the new name.")
        except Exception as e:
            return writes.unchecked(e, f"Look for tag {ident(tag.get('id'))} with list_tags first.")
        audit.done(after={str(got.get("id")): got.get("name")})
        return answer("✅ Renamed the tag. Its transactions, rules and budgets follow it.",
                      [f"Was: {quote(old)}", f"Now: {name_of(got)} (ID {ident(got.get('id'))})"], not_checked())
    path = tag_path(name)
    write_policy.check_tags([path])
    if path.lower() in by_name:
        t = by_name[path.lower()]
        return answer("ℹ️ The tag already exists; nothing changed.", [tag_line(t)])
    parent, last = split_tag(path)
    if parent and parent.lower() not in by_name:
        raise Problem(f"No parent tag named {quote(parent)}: create it first")
    token, action, fields = await apix.get_form("/tag/add")
    fields.update({"name": last, "parentTagName": by_name[parent.lower()].get("name") if parent else ""})
    audit.write(fields=["name"], action="create")
    await apix.post_form(action, token, fields)
    try:
        got = (await tags_by_name())[0].get(path.lower())
        if not got:
            raise apix.BuxferError("it doesn't read back.")
    except Exception as e:
        return writes.unchecked(e, f"Look for {quote(path)} with list_tags first.")
    audit.done([got.get("id")], after={str(got.get("id")): got.get("name")})
    return answer("✅ Created the tag.", [tag_line(got)])

@tool(name="save_tag", title="Add or rename a tag", annotations=WRITE)
async def save_tag(name: str = "", tag_id: str = "", new_name: str = "") -> str:
    """Create a Buxfer tag, or rename or move one. To create: name is the full new name, e.g. 'Home / Garden' (the parent must exist). To rename or move: give the tag (tag_id, or its full name as name) and new_name, its full new name; its transactions, rules and budgets keep it, and the tags under it move with it. A comma, a double quote or an empty part is refused, and ' / ' always means nesting. Only works when the server's config allows writes to the tag (BUXFER_WRITE_TAGS) and, for a rename, to the tags under it and to the accounts of their budgets, transactions and repeating transactions (future-dated ones, and split ones tagged before the split, can't be checked); needs the Buxfer website session (sign_in)."""
    logger.info("Saving a tag")
    try:
        if not (name or tag_id):
            return "❌ Error: Give name (to create, or the tag to rename) or tag_id"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_save_tag(name, tag_id, new_name), "website")
    except (apix.SessionError, write_policy.PolicyError) as e:
        return failure(e, "🔒")
    except (ValueError, apix.BuxferError) as e:
        return failure(e)
    except Exception as e:
        logger.error(f"Error saving a tag: {e}")
        return failure(e)

USES_MAX = 500  # a tag's transactions are read 10 to 50 at a time

async def check_tag_uses(tags):
    """Before tags are deleted or renamed, which changes everything that has them: with accounts limited,
    the transactions and repeating transactions that have them must all be in allowed accounts. Any doubt refuses.
    Buxfer's lists leave out future-dated transactions, and split ones whose tag is on the whole and not on a piece, so
    those aren't checked."""
    if write_policy.all_accounts_allowed():
        return
    names = {str(a.get("id")): a.get("name") for a in await apix.fetch_items("accounts")}
    repeats = [(repeat_accounts(r), tag_ids(r)) for r in await apix.fetch_page_strictly("reminders", {})]

    def allowed(ids):
        return bool(ids) and all(write_policy.is_allowed(i, names.get(i)) for i in ids)

    for tag in tags:
        if not all(allowed(accounts) for accounts, ids in repeats if str(tag.get("id")) in ids):
            raise uses_refused("a repeating transaction", tag)
        for t in await tagged_transactions(tag):
            if not (writes.accounts_known(t) and allowed(writes.txn_accounts(t))):
                raise uses_refused("a transaction", tag)

def check_parent_tags(found, tags):
    """Before tags are deleted: Buxfer gives a deleted tag's transactions the tag it was under, so that one must be
    allowed as well."""
    if write_policy.allowed_tags() is None:
        return
    by_id = {str(t.get("id")): t for t in tags}
    for tag in found:
        if "parentId" not in tag and " / " in str(tag.get("name")):
            raise apix.BuxferError("Buxfer doesn't say whether this tag is under another one, which would then need to be "
                                   "allowed too. Nothing was deleted.", rows=[tag_line(tag)])
        if is_nested(tag):
            parent = by_id.get(str(tag.get("parentId")))
            if not parent or not write_policy.tag_allowed(parent.get("name")):
                raise write_policy.PolicyError(
                    "Buxfer gives the transactions of a deleted tag the tag it was under, and BUXFER_WRITE_TAGS doesn't "
                    f"allow that one ({write_policy.HOW_TO}). Nothing was changed.",
                    [f"To delete: {tag_line(tag)}", *([f"It is under: {tag_line(parent)}"] if parent else [])])

def is_nested(tag):
    return tag.get("parentId") not in (None, "", 0, "0", -1, "-1")

def what_happens(tags):
    """What a delete does to the transactions, for the confirmation and the answer."""
    nested = sum(map(is_nested, tags))
    if not nested:
        return "Their transactions lose them"
    if nested == len(tags):
        return "Their transactions get the tag above instead"
    return "Their transactions lose them, or get the tag above instead where there is one"

def not_checked():
    """What check_tag_uses can't see, for the person."""
    return "" if write_policy.all_accounts_allowed() else (
        "Not checked against BUXFER_WRITE_ACCOUNTS, as Buxfer doesn't list them: transactions with a future date, and "
        "split ones that had the tag before the split.")

def repeat_accounts(r):
    return set().union(*(side_ids(r, side) for side in SIDES))

def tag_ids(r):
    """The ids of a repeat's tags. One without tags has an empty list."""
    tags = r.get("tags")
    if not isinstance(tags, list) or not all(isinstance(t, dict) and t.get("id") for t in tags):
        raise apix.BuxferError("The tags of a repeating transaction couldn't be read.")
    return {str(t["id"]) for t in tags}

async def tagged_transactions(tag):
    """Every transaction that has the tag. As many as the total on Buxfer's own list page, or it's refused: one of the
    two may have been cut short or changed."""
    total = await apix.fetch_total({"tagId": tag.get("id")})
    found, page, start = [], None, 1
    while total <= USES_MAX and start <= USES_MAX + apix.PAGE_SIZE and (page is None or len(page) >= apix.PAGE_SIZE):
        page = await apix.fetch_page_strictly("transactions", {"tagId": tag.get("id"), "navStart": start})
        found += page
        start += len(page)  # the first page has 10, a later one up to 50
    if total > USES_MAX:
        raise Problem(f"This tag is on more than {USES_MAX} transactions, too many to check against "
                      "BUXFER_WRITE_ACCOUNTS. The person can do this in Buxfer.", [tag_line(tag)])
    if len({t.get("id") for t in found if not t.get("isForecastTransaction")}) != total:
        raise apix.BuxferError("Buxfer's pages don't agree on how many transactions have this tag.", rows=[tag_line(tag)])
    return found

def uses_refused(what, tag):
    return write_policy.PolicyError(
        f"Deleting or renaming a tag changes everything that has it, and a rename the tags under it too. The tag named below is on {what} outside the accounts that "
        f"BUXFER_WRITE_ACCOUNTS allows ({write_policy.HOW_TO}). Nothing was changed.", [tag_line(tag)])

async def website_delete_tags(refs, ctx):
    write_policy.check_delete("tags")
    by_name, tags = await tags_by_name()
    found = [find_tag(by_name, tags, r) for r in refs]
    write_policy.check_tags([t.get("name") for t in found])
    check_parent_tags(found, tags)
    ids = {str(t.get("id")) for t in found}
    parents = [t for t in found if any(str(c.get("parentId")) == str(t.get("id")) and str(c.get("id")) not in ids for c in tags)]
    if parents:
        raise Problem("A tag has tags under it: delete or move them first", [tag_line(parents[0])])
    try:
        await writes.check_tag_budgets(found)
        await check_tag_uses(found)
    except Problem as e:
        raise apix.BuxferError(f"Nothing was deleted: the check of where the tags are used failed. {e}", rows=e.rows) from None
    lines = [tag_line(t) for t in found]
    note = ""
    if len(found) > 1:
        go, note = await confirm_items(ctx, f"Delete these {len(found)} Buxfer tags? {what_happens(found)}, and their budgets are deleted. {not_checked()}".rstrip(), lines)
        if not go:
            return "🛑 Not confirmed, so nothing was deleted."
    # children before parents
    found.sort(key=lambda t: -str(t.get("name", "")).count(" / "))
    deleted = []
    for n, t in enumerate(found):
        line = tag_line(t)
        try:
            token, action, fields = await apix.get_form("/tag/delete", {"id": t.get("id")})
            if str(fields.get("id")) != str(t.get("id")):
                raise apix.BuxferError("Buxfer's delete form is for a different tag; this one wasn't deleted")
            audit.write([t.get("id")], before={str(t.get("id")): t.get("name")})
            await apix.post_form(action, token, fields)
        except Exception as e:
            return with_note(note, writes.stopped(len(found), line, e, deleted))
        deleted.append(line)
    done = (f"🗑️ Deleted {len(deleted)} tag{'s' if len(deleted) != 1 else ''} (this can't be undone; "
            f"their budgets went too). {what_happens(found)}:")
    try:
        _, after = await tags_by_name()
    except Exception as e:
        return note + writes.unchecked(e, f"Look with list_tags first.\n\n{done}", lines)
    left = [tag_line(t) for t in after if str(t.get("id")) in ids]
    if left:
        raise apix.BuxferError(f"Buxfer still shows {len(left)} of these {len(lines)} tags after the delete",
                               ["Asked to delete:", *lines, "Still there:", *left])
    return note + answer(done, lines, not_checked())

@tool(name="delete_tags", title="Delete tags", annotations=WRITE)
async def delete_tags(tags: inputs.Names, ctx: Context = None) -> str:
    """Delete Buxfer tags, by id or full name (a list of up to 50). Can't be undone: Buxfer deletes the tag's budgets and takes it off every transaction; if the tag is under another one, its transactions get that one instead, which BUXFER_WRITE_TAGS must allow too. A tag with tags under it is refused unless they're deleted in the same call. Deleting more than one asks the person to confirm in the app's own dialog; where the app has none, one call takes at most 5 (the server's config can change that). Only works when the server's config allows writes to the tags (BUXFER_WRITE_TAGS) and to the accounts of their budgets, transactions and repeating transactions (future-dated ones, and split ones tagged before the split, can't be checked); needs the Buxfer website session (sign_in)."""
    logger.info("Deleting tags")
    try:
        refs = split_refs(joined(tags))
        if not refs:
            return "❌ Error: Give at least one tag"
        if len(refs) > DELETE_MAX:
            return f"❌ Error: At most {DELETE_MAX} tags per call"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_delete_tags(refs, ctx), "website")
    except (apix.SessionError, write_policy.PolicyError) as e:
        return failure(e, "🔒")
    except (ValueError, apix.BuxferError) as e:
        return failure(e)
    except Exception as e:
        logger.error(f"Error deleting tags: {e}")
        return failure(e)
