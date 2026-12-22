"""Tags: list_tags, save_tag and delete_tags."""
import asyncio

from mcp.server.mcpserver import Context

from .. import apix, audit, credentials, public_api, write_policy, writes
from ..app import READ_ONLY, WRITE, logger, tool
from ..website import website_or_public, with_note, with_source
from ..writes import DELETE_MAX, confirm_items, split_refs

def format_tag(tag):
    text = f"• {tag.get('name', 'Unknown')}\n  ID: {tag.get('id', 'N/A')}"
    parent_id = tag.get("parentId")
    if parent_id and parent_id != -1:
        text += f" | Parent ID: {parent_id}"
    return text

async def web_tags():
    tags = await apix.fetch_items("tags")
    if not tags:
        return "ℹ️ No tags found"
    return f"🏷️ **Buxfer Tags** ({len(tags)} total)\n\n" + "\n\n".join(format_tag(t) for t in tags)

@tool(name="list_tags", title="List tags", annotations=READ_ONLY)
async def list_tags() -> str:
    """Get all Buxfer transaction tags with their IDs and parent tag relationships."""
    logger.info("Fetching tags list")
    return await website_or_public(web_tags, public_api.public_tx_tags)

# === TAGS: create, rename/move, delete (website) ===

TAG_PART_MAX = 100

def tag_path(name):
    """A full tag name, tidied ('A/ B' -> 'A / B'), after checking what Buxfer accepts."""
    parts = [p.strip() for p in str(name).split("/")]
    if not name or not all(parts):
        raise ValueError(f"{name!r} isn't a tag name (give the full name, e.g. 'Parent / Child')")
    for p in parts:
        if "," in p or '"' in p:
            raise ValueError(f"Tag names can't hold a comma or a double quote: {p!r}")
        if len(p) > TAG_PART_MAX:
            raise ValueError(f"Each part of a tag name is at most {TAG_PART_MAX} characters: {p[:20]!r}...")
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
        raise ValueError(f"No tag with id {ref} (see list_tags)")
    t = by_name.get(tag_path(ref).lower())
    if not t:
        raise ValueError(f"No tag named {ref!r} (see list_tags; give the full name)")
    return t

async def website_save_tag(name, tag_id, new_name):
    by_name, tags = await tags_by_name()
    if tag_id or new_name:
        tag = find_tag(by_name, tags, tag_id or name)
        old = tag.get("name")
        new = tag_path(new_name or name if tag_id else new_name)
        write_policy.check_tags([old, new])
        if new.lower() == str(old).lower():
            return f"ℹ️ Tag '{old}' already has that name; nothing changed."
        if new.lower() in by_name:
            raise ValueError(f"There's already a tag named '{by_name[new.lower()].get('name')}'")
        parent, last = split_tag(new)
        if parent and parent.lower() not in by_name:
            raise ValueError(f"No parent tag named '{parent}': create it first")
        token, action, fields = await apix.get_form("/tag/edit", {"id": tag.get("id")})
        if str(fields.get("id")) != str(tag.get("id")):
            raise apix.BuxferError("Buxfer's edit form is for a different tag; nothing was changed")
        fields.update({"newName": last, "parentTagName": by_name[parent.lower()].get("name") if parent else ""})
        audit.write([tag.get("id")], ["name"], before={str(tag.get("id")): old}, action="edit")
        await apix.post_form(action, token, fields)
        await asyncio.sleep(writes.WRITE_DELAY)
        try:
            got = (await tags_by_name())[0].get(new.lower())
            if not got or str(got.get("id")) != str(tag.get("id")):
                raise apix.BuxferError(f"no tag '{new}' with id {tag.get('id')} reads back.")
        except Exception as e:
            return writes.unchecked(e, f"Look for tag {tag.get('id')} with list_tags first.")
        audit.done(after={str(got.get("id")): got.get("name")})
        return f"✅ Renamed tag '{old}' to '{got.get('name')}' (ID {got.get('id')}). Its transactions, rules and budgets follow it."
    path = tag_path(name)
    write_policy.check_tags([path])
    if path.lower() in by_name:
        t = by_name[path.lower()]
        return f"ℹ️ Tag '{t.get('name')}' already exists (ID {t.get('id')}); nothing changed."
    parent, last = split_tag(path)
    if parent and parent.lower() not in by_name:
        raise ValueError(f"No parent tag named '{parent}': create it first")
    token, action, fields = await apix.get_form("/tag/add")
    fields.update({"name": last, "parentTagName": by_name[parent.lower()].get("name") if parent else ""})
    audit.write(fields=["name"], action="create")
    await apix.post_form(action, token, fields)
    await asyncio.sleep(writes.WRITE_DELAY)
    try:
        got = (await tags_by_name())[0].get(path.lower())
        if not got:
            raise apix.BuxferError(f"'{path}' doesn't read back.")
    except Exception as e:
        return writes.unchecked(e, f"Look for '{path}' with list_tags first.")
    audit.done([got.get("id")], after={str(got.get("id")): got.get("name")})
    return f"✅ Created tag '{got.get('name')}' (ID {got.get('id')})."

@tool(name="save_tag", title="Add or rename a tag", annotations=WRITE)
async def save_tag(name: str = "", tag_id: str = "", new_name: str = "") -> str:
    """Create a Buxfer tag, or rename or move one. To create: name is the full new name, e.g. 'Home / Garden' (the parent must exist). To rename or move: give the tag (tag_id, or its full name as name) and new_name, its full new name; its transactions, rules and budgets keep it. A comma, a double quote or an empty part is refused, and ' / ' always means nesting. Only works when the server's config allows writes to the tag (BUXFER_WRITE_TAGS); needs the Buxfer website session (sign_in)."""
    logger.info("Saving a tag")
    try:
        if not (name or tag_id):
            return "❌ Error: Give name (to create, or the tag to rename) or tag_id"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_save_tag(name, tag_id, new_name), "website")
    except (apix.SessionError, write_policy.PolicyError) as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error saving a tag: {e}")
        return f"❌ Error: {str(e)}"

async def website_delete_tags(refs, ctx):
    by_name, tags = await tags_by_name()
    found = [find_tag(by_name, tags, r) for r in refs]
    write_policy.check_tags([t.get("name") for t in found])
    ids = {str(t.get("id")) for t in found}
    parents = [t for t in found if any(str(c.get("parentId")) == str(t.get("id")) and str(c.get("id")) not in ids for c in tags)]
    if parents:
        raise ValueError(f"Tag '{parents[0].get('name')}' has tags under it: delete or move them first")
    lines = [f"• {t.get('name')} (ID {t.get('id')})" for t in found]
    note = ""
    if len(found) > 1:
        go, note = await confirm_items(ctx, f"Delete these {len(found)} Buxfer tags? Their transactions lose them and their budgets are deleted.", lines)
        if not go:
            return "🛑 Not confirmed, so nothing was deleted."
    # children before parents
    found.sort(key=lambda t: -str(t.get("name", "")).count(" / "))
    deleted = []
    for n, t in enumerate(found):
        line = f"• {t.get('name')} (ID {t.get('id')})"
        if n:
            await asyncio.sleep(writes.WRITE_DELAY)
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
            "their transactions lost them and their budgets were deleted):\n" + "\n".join(lines))
    await asyncio.sleep(writes.WRITE_DELAY)
    try:
        _, after = await tags_by_name()
    except Exception as e:
        return note + writes.unchecked(e, "Look with list_tags first.") + "\n\n" + done
    left = [t.get("name") for t in after if str(t.get("id")) in ids]
    if left:
        raise apix.BuxferError(f"Buxfer still shows {', '.join(repr(l) for l in left)} after the delete. Asked to delete:\n"
                               + "\n".join(lines))
    return note + done

@tool(name="delete_tags", title="Delete tags", annotations=WRITE)
async def delete_tags(tags: str, ctx: Context = None) -> str:
    """Delete Buxfer tags, by id or full name (comma-separated, up to 50). Can't be undone: Buxfer removes the tag from every transaction and deletes its budgets. A tag with tags under it is refused unless they're deleted in the same call. Deleting more than one asks the person to confirm in the app's own dialog; where the app has none, one call takes at most 5 (the server's config can change that). Only works when the server's config allows writes to the tags (BUXFER_WRITE_TAGS); needs the Buxfer website session (sign_in)."""
    logger.info("Deleting tags")
    try:
        refs = split_refs(tags)
        if not refs:
            return "❌ Error: Give at least one tag"
        if len(refs) > DELETE_MAX:
            return f"❌ Error: At most {DELETE_MAX} tags per call"
        if not credentials.get_session():
            return f"🔒 {apix.SIGN_IN_MESSAGE}"
        return with_source(await website_delete_tags(refs, ctx), "website")
    except (apix.SessionError, write_policy.PolicyError) as e:
        return f"🔒 {e}"
    except (ValueError, apix.BuxferError) as e:
        return f"❌ Error: {e}"
    except Exception as e:
        logger.error(f"Error deleting tags: {e}")
        return f"❌ Error: {str(e)}"
