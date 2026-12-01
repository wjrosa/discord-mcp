"""Threads and forums: list (incl. 'waiting for a reply'), read, create, posts, tags, close, members."""
from __future__ import annotations

import asyncio
from typing import Any

from .core import DiscordHTTPError, bot_for, channel_id, drop_none, guild_id, role_id, tool, user_id
from .tools_messages import build_payload, fetch_messages
from .util import channel_brief, message_brief, parse_when, snowflake_time, user_brief

ARCHIVE = {60: 60, 1440: 1440, 4320: 4320, 10080: 10080}


async def _tag_ids(b, forum: dict, tags: list[str] | None) -> list[str] | None:
    if tags is None:
        return None
    avail = forum.get("available_tags") or []
    out = []
    for t in tags:
        hit = next((x for x in avail if x["id"] == t or x["name"].lower() == t.lower()
                    or (x.get("emoji_name") and x["emoji_name"] == t)), None)
        if not hit:
            raise ValueError(f"forum #{forum.get('name')} has no tag {t!r}; tags: {[x['name'] for x in avail]}")
        out.append(hit["id"])
    if len(out) > 5:
        raise ValueError("a post can carry at most 5 tags")
    return out


async def _archived(b, cid: str, kind: str, limit: int, since: str | None) -> list[dict]:
    out, before = [], None
    stop = parse_when(since)
    while len(out) < limit:
        page = await b.rest.get(f"/channels/{cid}/threads/archived/{kind}", params={"limit": 100, "before": before})
        ths = page.get("threads", [])
        out += ths
        if not page.get("has_more") or not ths:
            break
        before = ths[-1]["thread_metadata"]["archive_timestamp"]
        if stop and parse_when(before) < stop:
            break
    return out[:limit]


async def _is_staff(b, gid: str, author: dict, staff_role_ids: set[str], cache: dict) -> bool:
    if author.get("id") == (await b.me())["id"]:
        return True
    if author.get("bot"):
        return True
    if not staff_role_ids:
        return False
    uid = author["id"]
    if uid not in cache:
        try:
            mem = await b.rest.get(f"/guilds/{gid}/members/{uid}")
            cache[uid] = bool(set(mem.get("roles", [])) & staff_role_ids)
        except DiscordHTTPError:
            cache[uid] = False  # left the server
    return cache[uid]


@tool("threads")
async def threads_list(channel: str | None = None, archived: bool = False, private: bool = False,
                       since: str | None = None, limit: int = 200, guild: str | None = None,
                       bot: str | None = None) -> dict:
    """Threads of a channel or forum (or every active thread in the server when channel is omitted).
    archived=True adds archived ones (private=True: private archived threads, needs Manage Threads), newest
    first, stopping at `since` ("30d", ISO). Forum tags are shown by name."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    act = await b.active_threads(gid, fresh=True)
    parent = None
    if channel:
        cid = await channel_id(b, channel, guild)
        parent = await b.channel(cid)
        act = [t for t in act if t.get("parent_id") == cid]
    ths = list(act)
    if archived and parent:
        ths += await _archived(b, parent["id"], "private" if private else "public", limit, since)
    stop = parse_when(since)
    if stop:
        ths = [t for t in ths if snowflake_time(t["id"]) >= stop or
               (t.get("last_message_id") and snowflake_time(t["last_message_id"]) >= stop)]
    names = {}
    if parent:
        names = {x["id"]: x["name"] for x in parent.get("available_tags") or []}
    out = []
    for t in ths[:limit]:
        row = channel_brief(t)
        if t.get("applied_tags"):
            row["applied_tags"] = [names.get(x, x) for x in t["applied_tags"]]
        row["created"] = row.get("created") or snowflake_time(t["id"]).isoformat()
        if t.get("last_message_id"):
            row["last_activity"] = snowflake_time(t["last_message_id"]).isoformat()
        out.append(row)
    return {"count": len(out), "threads": out}


@tool("threads")
async def forum_threads(forum: str, waiting_only: bool = False, staff_roles: list[str] | None = None,
                        tags: list[str] | None = None, exclude_tags: list[str] | None = None,
                        include_archived: bool = False, since: str | None = None, limit: int = 100,
                        guild: str | None = None, bot: str | None = None) -> dict:
    """Posts in a forum with who spoke last. waiting_only=True keeps posts whose LAST message is not from the
    bot, another bot, or a member holding one of `staff_roles` (names or ids) - i.e. players waiting for an
    answer. tags / exclude_tags filter by tag name (e.g. exclude_tags=["Solved"]). include_archived adds
    archived posts back to `since`."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    fid = await channel_id(b, forum, guild)
    f = await b.channel(fid)
    ths = [t for t in await b.active_threads(gid, fresh=True) if t.get("parent_id") == fid]
    if include_archived:
        ths += await _archived(b, fid, "public", 500, since or "30d")
    want = set(await _tag_ids(b, f, tags) or []) if tags else set()
    skip = set(await _tag_ids(b, f, exclude_tags) or []) if exclude_tags else set()
    ths = [t for t in ths if (not want or want & set(t.get("applied_tags", [])))
           and not skip & set(t.get("applied_tags", []))]
    stop = parse_when(since)
    if stop:
        ths = [t for t in ths if t.get("last_message_id") and snowflake_time(t["last_message_id"]) >= stop]
    ths.sort(key=lambda t: int(t.get("last_message_id") or t["id"]), reverse=True)
    ths = ths[:limit]
    staff = {await role_id(b, gid, r) for r in staff_roles or []}
    names = {x["id"]: x["name"] for x in f.get("available_tags") or []}
    cache: dict = {}
    sem = asyncio.Semaphore(4)

    async def row(t: dict) -> dict | None:
        async with sem:
            last = None
            try:
                page = await b.rest.get(f"/channels/{t['id']}/messages", params={"limit": 1})
                last = page[0] if page else None
            except DiscordHTTPError:
                pass
        r: dict[str, Any] = {"id": t["id"], "name": t["name"], "link": f"https://discord.com/channels/{gid}/{t['id']}",
                             "tags": [names.get(x, x) for x in t.get("applied_tags", [])],
                             "created": snowflake_time(t["id"]).isoformat(), "messages": t.get("message_count"),
                             "archived": t.get("thread_metadata", {}).get("archived"),
                             "locked": t.get("thread_metadata", {}).get("locked"), "owner_id": t.get("owner_id")}
        if last:
            r["last"] = {"author": user_brief(last["author"]), "time": last["timestamp"],
                         "content": (last.get("content") or "")[:200]}
            r["waiting"] = not await _is_staff(b, gid, last["author"], staff, cache)
        else:
            r["waiting"] = True
        return r

    rows = [x for x in await asyncio.gather(*(row(t) for t in ths)) if x]
    if waiting_only:
        rows = [r for r in rows if r["waiting"]]
    return {"forum": f.get("name"), "count": len(rows), "threads": rows}


@tool("threads")
async def thread_read(thread: str, limit: int = 200, guild: str | None = None, bot: str | None = None) -> dict:
    """A thread or forum post in full: metadata, tag names, the starter post and up to `limit` messages."""
    b = bot_for(bot)
    tid = await channel_id(b, thread, guild)
    t = await b.rest.get(f"/channels/{tid}")
    out = {"thread": channel_brief(t)}
    gid = t.get("guild_id")
    if t.get("parent_id"):
        p = await b.channel(t["parent_id"])
        out["parent"] = {"id": p["id"], "name": p.get("name"), "type": p.get("type")}
        names = {x["id"]: x["name"] for x in p.get("available_tags") or []}
        out["thread"]["applied_tags"] = [names.get(x, x) for x in t.get("applied_tags", [])]
    msgs = await fetch_messages(b, tid, limit)
    if t.get("type") in (11, 12) and (not msgs or msgs[0]["id"] != tid):
        try:
            msgs.insert(0, await b.rest.get(f"/channels/{tid}/messages/{tid}"))
        except DiscordHTTPError:
            pass
    out["messages"] = [message_brief(m, gid) for m in msgs]
    return out


@tool("threads", write=True)
async def thread_create(channel: str, name: str, message: str | None = None, private: bool = False,
                        invitable: bool = True, auto_archive_minutes: int = 10080, slowmode: int | None = None,
                        content: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Start a thread in a text/announcement channel: from an existing message (message = id or link) or
    standalone (private=True for a private thread). `content` is posted as its first message.
    auto_archive_minutes: 60, 1440, 4320 or 10080. For forum/media channels use forum_post."""
    b = bot_for(bot, write=True)
    cid = await channel_id(b, channel, guild)
    body = drop_none({"name": name[:100], "auto_archive_duration": auto_archive_minutes,
                      "rate_limit_per_user": slowmode})
    if message:
        mid = message.rsplit("/", 1)[-1]
        t = await b.rest.post(f"/channels/{cid}/messages/{mid}/threads", body)
    else:
        body |= {"type": 12 if private else 11}
        if private:
            body["invitable"] = invitable
        t = await b.rest.post(f"/channels/{cid}/threads", body)
    if content:
        await b.rest.post(f"/channels/{t['id']}/messages", build_payload(content))
    b.forget("th:")
    return channel_brief(t)


@tool("threads", write=True)
async def forum_post(forum: str, title: str, content: str | None = None, tags: list[str] | None = None,
                     embeds: list[dict] | None = None, files: list[str] | None = None,
                     buttons: list[dict] | None = None, mentions: str = "users",
                     auto_archive_minutes: int | None = None, guild: str | None = None,
                     bot: str | None = None) -> dict:
    """Create a post in a forum or media channel: title, first message (content/embeds/files/buttons) and
    tags by name. Returns the new thread with its link."""
    b = bot_for(bot, write=True)
    fid = await channel_id(b, forum, guild)
    f = await b.channel(fid)
    body = drop_none({"name": title[:100], "applied_tags": await _tag_ids(b, f, tags),
                      "auto_archive_duration": auto_archive_minutes,
                      "message": build_payload(content, embeds, buttons=buttons, mentions=mentions)})
    if files:  # forum posts carry their attachments inside "message"
        t = await b.rest.request("POST", f"/channels/{fid}/threads", json_body=body, files=files, files_in="message")
    else:
        t = await b.rest.post(f"/channels/{fid}/threads", body)
    b.forget("th:")
    return {**channel_brief(t), "link": f"https://discord.com/channels/{f.get('guild_id')}/{t['id']}"}


@tool("threads", write=True)
async def thread_modify(thread: str, name: str | None = None, archived: bool | None = None,
                        locked: bool | None = None, tags: list[str] | None = None,
                        add_tags: list[str] | None = None, remove_tags: list[str] | None = None,
                        pinned: bool | None = None, slowmode: int | None = None,
                        auto_archive_minutes: int | None = None, invitable: bool | None = None,
                        reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Rename, archive/unarchive, lock/unlock, set/add/remove forum tags (by name), pin a forum post, set
    slowmode or auto-archive of a thread."""
    b = bot_for(bot, write=True)
    tid = await channel_id(b, thread, guild)
    t = await b.rest.get(f"/channels/{tid}")
    body: dict[str, Any] = drop_none({"name": name, "archived": archived, "locked": locked,
                                      "rate_limit_per_user": slowmode, "auto_archive_duration": auto_archive_minutes,
                                      "invitable": invitable})
    if tags is not None or add_tags or remove_tags:
        f = await b.channel(t["parent_id"])
        cur = list(t.get("applied_tags", [])) if tags is None else await _tag_ids(b, f, tags)
        for x in await _tag_ids(b, f, add_tags) or []:
            if x not in cur:
                cur.append(x)
        rm = set(await _tag_ids(b, f, remove_tags) or [])
        body["applied_tags"] = [x for x in cur if x not in rm][:5]
    if pinned is not None:
        body["flags"] = (t.get("flags", 0) | 2) if pinned else (t.get("flags", 0) & ~2)
    if t.get("thread_metadata", {}).get("archived") and archived is not False and len(body) > 1:
        # an archived thread only accepts archived=false (plus other fields) in the same call
        body.setdefault("archived", False)
    res = await b.rest.patch(f"/channels/{tid}", body, reason=reason)
    b.forget(f"c:{tid}")
    return channel_brief(res)


@tool("threads", write=True)
async def thread_close(thread: str, reply: str | None = None, tag: str | None = None,
                       remove_tags: list[str] | None = None, react: str | None = None, lock: bool = False,
                       archive: bool = True, reason: str | None = None, guild: str | None = None,
                       bot: str | None = None) -> dict:
    """Close a help/bug thread in one call, in this order: post `reply` (replying to the starter post), add forum
    tag `tag` (e.g. "Solved"/"Fixed") and drop `remove_tags`, react `react` (e.g. "âœ…") on the starter post, then
    archive it (and lock it when lock=True; an archived but unlocked thread reopens when someone posts).
    Each step is reported; a failure stops the later steps."""
    b = bot_for(bot, write=True)
    tid = await channel_id(b, thread, guild)
    t = await b.rest.get(f"/channels/{tid}")
    done: dict[str, Any] = {}
    if t.get("thread_metadata", {}).get("archived"):
        await b.rest.patch(f"/channels/{tid}", {"archived": False}, reason=reason)
        done["unarchived_first"] = True
    if reply:
        payload = build_payload(reply)
        try:
            await b.rest.get(f"/channels/{tid}/messages/{tid}")
            payload["message_reference"] = {"message_id": tid, "fail_if_not_exists": False}
        except DiscordHTTPError:
            pass
        m = await b.rest.post(f"/channels/{tid}/messages", payload)
        done["reply"] = m["id"]
    if react:
        from .util import emoji_path

        try:
            await b.rest.put(f"/channels/{tid}/messages/{tid}/reactions/{emoji_path(react)}/@me")
            done["reacted"] = react
        except DiscordHTTPError as e:
            done["react_error"] = str(e)
    body: dict[str, Any] = {}
    if (tag or remove_tags) and t.get("parent_id"):
        f = await b.channel(t["parent_id"])
        cur = list(t.get("applied_tags", []))
        rm = set(await _tag_ids(b, f, remove_tags) or [])
        cur = [x for x in cur if x not in rm]
        if tag:
            tid_tag = (await _tag_ids(b, f, [tag]))[0]
            if tid_tag not in cur:
                cur = (cur + [tid_tag])[-5:]
        body["applied_tags"] = cur
    if body:
        await b.rest.patch(f"/channels/{tid}", body, reason=reason)
        done["tags"] = True
    final = drop_none({"locked": True if lock else None, "archived": True if archive else None})
    if final:
        res = await b.rest.patch(f"/channels/{tid}", final, reason=reason)
        done |= {"locked": res.get("thread_metadata", {}).get("locked"),
                 "archived": res.get("thread_metadata", {}).get("archived")}
    b.forget("th:")
    return done


@tool("threads")
async def thread_members(thread: str, guild: str | None = None, bot: str | None = None) -> dict:
    """Members of a thread (who joined / follows it)."""
    b = bot_for(bot)
    tid = await channel_id(b, thread, guild)
    ms = await b.rest.get(f"/channels/{tid}/thread-members", params={"with_member": True, "limit": 100})
    return {"count": len(ms), "members": [{"user_id": m["user_id"], "joined": m.get("join_timestamp"),
                                            **({"user": user_brief(m["member"]["user"])} if m.get("member") else {})}
                                           for m in ms]}


@tool("threads", write=True)
async def thread_member_set(thread: str, user: str = "me", add: bool = True, guild: str | None = None,
                            bot: str | None = None) -> dict:
    """Add (add=True) or remove a user from a thread; user="me" joins/leaves as the bot."""
    b = bot_for(bot, write=True)
    tid = await channel_id(b, thread, guild)
    t = await b.channel(tid)
    who = "@me" if user in ("me", "@me") else await user_id(b, user, t.get("guild_id"))
    await b.rest.request("PUT" if add else "DELETE", f"/channels/{tid}/thread-members/{who}")
    return {"ok": True}


@tool("threads", write=True)
async def forum_tags_set(forum: str, tags: list[dict], reason: str | None = None, guild: str | None = None,
                         bot: str | None = None) -> dict:
    """Replace a forum's tag list. tags = [{name, emoji?, moderated?}] (max 20). Existing tags matched by name
    keep their id, so posts keep them; tags left out are removed from the forum."""
    b = bot_for(bot, write=True)
    fid = await channel_id(b, forum, guild)
    f = await b.rest.get(f"/channels/{fid}")
    old = {x["name"].lower(): x for x in f.get("available_tags") or []}
    new = []
    for t in tags:
        row: dict[str, Any] = {"name": t["name"][:20], "moderated": bool(t.get("moderated", False))}
        if t["name"].lower() in old:
            row["id"] = old[t["name"].lower()]["id"]
        if t.get("emoji"):
            e = str(t["emoji"])
            row |= {"emoji_id": e.split(":")[-1].rstrip(">")} if ":" in e else {"emoji_name": e}
        new.append(row)
    res = await b.rest.patch(f"/channels/{fid}", {"available_tags": new}, reason=reason)
    b.forget(f"c:{fid}")
    return {"available_tags": [x["name"] for x in res.get("available_tags", [])]}
