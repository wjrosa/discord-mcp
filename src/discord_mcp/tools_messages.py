"""Messages: read, search, send, reply, edit, delete, react, pin, polls, attachments, export."""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .core import (DiscordHTTPError, bot_for, channel_id, drop_none, guild_id, message_ref, tool, user_id)
from .util import (emoji_path, message_brief, parse_link, snowflake_time, to_snowflake_bound, user_brief)


def _components_from_buttons(buttons: list[dict] | None) -> list[dict] | None:
    """[{label, url}|{label, custom_id, style}] -> action rows of up to 5 buttons."""
    if not buttons:
        return None
    styles = {"primary": 1, "secondary": 2, "success": 3, "danger": 4, "link": 5}
    out = []
    for b in buttons:
        btn = {"type": 2, "label": b.get("label", "")[:80]}
        if b.get("url"):
            btn |= {"style": 5, "url": b["url"]}
        else:
            st = b.get("style", "secondary")
            btn |= {"style": styles.get(str(st).lower(), st if isinstance(st, int) else 2),
                    "custom_id": b.get("custom_id") or f"mcp:{b.get('label', '')}"[:100]}
        if b.get("emoji"):
            btn["emoji"] = {"name": b["emoji"]}
        if b.get("disabled"):
            btn["disabled"] = True
        out.append(btn)
    return [{"type": 1, "components": out[i:i + 5]} for i in range(0, len(out), 5)]


def build_payload(content: str | None = None, embeds: list[dict] | None = None, reply_to: str | None = None,
                  buttons: list[dict] | None = None, components: list[dict] | None = None,
                  mentions: str = "users", silent: bool = False, suppress_embeds: bool = False,
                  sticker_ids: list[str] | None = None, poll: dict | None = None, tts: bool = False,
                  flags: int | None = None, channel_for_reply: str | None = None) -> dict:
    payload: dict[str, Any] = {}
    if content is not None:
        if len(content) > 2000:
            raise ValueError(f"content is {len(content)} chars; Discord's limit is 2000 (split it, or use an embed "
                             f"description up to 4096, or attach a file)")
        payload["content"] = content
    if embeds:
        payload["embeds"] = embeds
    comps = components or _components_from_buttons(buttons)
    if comps:
        payload["components"] = comps
    if reply_to:
        payload["message_reference"] = {"message_id": reply_to, "fail_if_not_exists": False}
        if channel_for_reply:
            payload["message_reference"]["channel_id"] = channel_for_reply
    am = {"none": {"parse": []}, "users": {"parse": ["users"], "replied_user": True},
          "users_roles": {"parse": ["users", "roles"], "replied_user": True},
          "all": {"parse": ["users", "roles", "everyone"], "replied_user": True}}
    if mentions not in am:
        raise ValueError(f"mentions must be one of {list(am)}")
    payload["allowed_mentions"] = am[mentions]
    f = flags or 0
    if silent:
        f |= 1 << 12
    if suppress_embeds:
        f |= 1 << 2
    if f:
        payload["flags"] = f
    if sticker_ids:
        payload["sticker_ids"] = sticker_ids
    if poll:
        payload["poll"] = poll
    if tts:
        payload["tts"] = True
    return payload


async def _gid_of(b, cid: str) -> str | None:
    try:
        return (await b.channel(cid)).get("guild_id")
    except DiscordHTTPError:
        return None


# ---------------------------------------------------------------- reading
async def fetch_messages(b, cid: str, limit: int = 50, before: str | None = None, after: str | None = None,
                         around: str | None = None) -> list[dict]:
    """Newest-first pages from Discord, returned oldest-first."""
    limit = max(1, min(int(limit), 5000))
    if around:
        page = await b.rest.get(f"/channels/{cid}/messages", params={"around": around, "limit": min(limit, 100)})
        return sorted(page, key=lambda m: int(m["id"]))
    out: list[dict] = []
    if after and not before:
        cursor = after
        while len(out) < limit:
            page = await b.rest.get(f"/channels/{cid}/messages", params={"after": cursor, "limit": 100})
            if not page:
                break
            page.sort(key=lambda m: int(m["id"]))
            out += page
            cursor = page[-1]["id"]
            if len(page) < 100:
                break
        return out[:limit]
    cursor = before
    while len(out) < limit:
        page = await b.rest.get(f"/channels/{cid}/messages",
                                params={"before": cursor, "limit": min(100, limit - len(out))})
        if not page:
            break
        out += page
        cursor = page[-1]["id"]
        if after:
            stop = int(after)
            out = [m for m in out if int(m["id"]) > stop]
            if int(cursor) <= stop:
                break
        if len(page) < 100:
            break
    out.sort(key=lambda m: int(m["id"]))
    return out[-limit:]


def _filter(msgs: list[dict], author: str | None, contains: str | None, include_bots: bool,
            has_attachments: bool | None) -> list[dict]:
    rx = re.compile(contains, re.I) if contains else None
    res = []
    for m in msgs:
        a = m.get("author") or {}
        if not include_bots and a.get("bot"):
            continue
        if author and author not in (a.get("id"), a.get("username"), a.get("global_name")):
            continue
        if rx and not rx.search((m.get("content") or "") + "\n" + json.dumps(m.get("embeds") or [], ensure_ascii=False)):
            continue
        if has_attachments is not None and bool(m.get("attachments")) != has_attachments:
            continue
        res.append(m)
    return res


@tool("messages")
async def messages_read(channel: str, limit: int = 50, before: str | None = None, after: str | None = None,
                        around: str | None = None, author: str | None = None, contains: str | None = None,
                        include_bots: bool = True, has_attachments: bool | None = None, raw: bool = False,
                        guild: str | None = None, bot: str | None = None) -> dict:
    """Read messages from a channel, thread or DM, oldest first. `limit` up to 5000 (paged automatically).
    before/after/around take a message id/link or a time ("2026-11-30T12:00Z", "6h", "3d").
    Filters (applied after fetching): author id/username, contains (regex), include_bots, has_attachments.
    raw=True returns Discord's full message objects instead of the compact view."""
    b = bot_for(bot)
    cid = await channel_id(b, channel, guild)
    msgs = await fetch_messages(b, cid, limit, to_snowflake_bound(before), to_snowflake_bound(after),
                                to_snowflake_bound(around))
    msgs = _filter(msgs, author, contains, include_bots, has_attachments)
    gid = await _gid_of(b, cid)
    return {"channel_id": cid, "count": len(msgs),
            "messages": msgs if raw else [message_brief(m, gid) for m in msgs]}


@tool("messages")
async def message_get(message: str, channel: str | None = None, raw: bool = False, guild: str | None = None,
                      bot: str | None = None) -> dict:
    """One message by link (or id + channel)."""
    b = bot_for(bot)
    cid, mid = await message_ref(b, message, channel, guild)
    m = await b.rest.get(f"/channels/{cid}/messages/{mid}")
    return m if raw else message_brief(m, await _gid_of(b, cid))


@tool("messages")
async def link_open(link: str, context: int = 10, bot: str | None = None) -> dict:
    """Open any discord.com/channels/... link the way a person would: a message link returns the message with
    `context` messages before and after; a channel link returns the channel and its last `context` messages; a
    thread/forum-post link returns the thread (tags resolved to names), its starter post and its messages
    (up to max(context, 100))."""
    b = bot_for(bot)
    p = parse_link(link)
    if not p:
        raise ValueError("not a discord.com/channels link")
    from .util import channel_brief

    ch = await b.rest.get(f"/channels/{p['channel_id']}")
    out: dict[str, Any] = {"channel": channel_brief(ch)}
    gid = p["guild_id"]
    if ch.get("type") in (10, 11, 12):
        parent = await b.channel(ch["parent_id"]) if ch.get("parent_id") else {}
        out["parent"] = {"id": parent.get("id"), "name": parent.get("name")}
        tagnames = {t["id"]: t["name"] for t in parent.get("available_tags") or []}
        if ch.get("applied_tags"):
            out["channel"]["applied_tags"] = [tagnames.get(t, t) for t in ch["applied_tags"]]
        msgs = await fetch_messages(b, ch["id"], max(context, 100))
        if msgs and msgs[0]["id"] != ch["id"]:
            try:
                starter = await b.rest.get(f"/channels/{ch['id']}/messages/{ch['id']}")
                msgs.insert(0, starter)
            except DiscordHTTPError:
                pass
        out["messages"] = [message_brief(m, gid) for m in msgs]
        out["truncated"] = len(msgs) >= max(context, 100) and ch.get("message_count", 0) > len(msgs)
    if p["message_id"]:
        target = await b.rest.get(f"/channels/{p['channel_id']}/messages/{p['message_id']}")
        out["message"] = message_brief(target, gid)
        if context and "messages" not in out:
            near = await fetch_messages(b, p["channel_id"], context * 2 + 1, around=p["message_id"])
            out["context"] = [message_brief(m, gid) for m in near]
    elif "messages" not in out and context:
        out["messages"] = [message_brief(m, gid) for m in await fetch_messages(b, p["channel_id"], context)]
    return out


@tool("messages")
async def messages_search(content: str | None = None, author: str | None = None, channel: str | None = None,
                          mentions: str | None = None, has: list[str] | None = None, pinned: bool | None = None,
                          min_id: str | None = None, max_id: str | None = None, limit: int = 25, offset: int = 0,
                          sort_order: str = "desc", guild: str | None = None, bot: str | None = None) -> dict:
    """Server-wide message search (Discord's search index). has: link, embed, file, image, video, sound,
    sticker, poll, snapshot. min_id/max_id also take times ("7d"). Returns total hits + compact messages.
    If the index is still building Discord answers 202; the tool waits and retries once."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    params: dict[str, Any] = drop_none({"content": content, "limit": max(1, min(limit, 25)), "offset": offset,
                                        "sort_order": sort_order, "pinned": pinned,
                                        "min_id": to_snowflake_bound(min_id), "max_id": to_snowflake_bound(max_id)})
    if author:
        params["author_id"] = await user_id(b, author, gid)
    if channel:
        params["channel_id"] = await channel_id(b, channel, gid)
    if mentions:
        params["mentions"] = await user_id(b, mentions, gid)
    if has:
        params["has"] = has
    for attempt in range(2):
        r = await b.rest.request("GET", f"/guilds/{gid}/messages/search", params=params, raw=True)
        if r.status_code == 202 and attempt == 0:
            await asyncio.sleep(float((r.json() or {}).get("retry_after", 2)))
            continue
        body = r.json()
        break
    hits = [grp[0] if isinstance(grp, list) else grp for grp in body.get("messages", [])]
    return {"total": body.get("total_results"), "messages": [message_brief(m, gid) for m in hits]}


@tool("messages")
async def attachments_download(message: str, dest_dir: str, channel: str | None = None, guild: str | None = None,
                               bot: str | None = None) -> dict:
    """Save a message's attachments (screenshots, logs, videos) to `dest_dir` so they can be opened locally."""
    b = bot_for(bot)
    cid, mid = await message_ref(b, message, channel, guild)
    m = await b.rest.get(f"/channels/{cid}/messages/{mid}")
    d = Path(dest_dir).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    saved = []
    for a in m.get("attachments", []):
        name = re.sub(r"[^\w.\-]+", "_", a["filename"])
        p = d / f"{mid}_{name}"
        p.write_bytes(await b.rest.download(a["url"]))
        saved.append({"path": str(p), "size": a.get("size"), "content_type": a.get("content_type")})
    return {"saved": saved, "count": len(saved)}


@tool("messages")
async def channel_export(channel: str, path: str, format: str = "markdown", limit: int = 1000,
                         after: str | None = None, before: str | None = None, guild: str | None = None,
                         bot: str | None = None) -> dict:
    """Write a channel/thread history to a local file: format "markdown" (readable transcript) or "jsonl"
    (one raw message per line). limit up to 5000; after/before take ids, links or times."""
    b = bot_for(bot)
    cid = await channel_id(b, channel, guild)
    msgs = await fetch_messages(b, cid, limit, to_snowflake_bound(before), to_snowflake_bound(after))
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        if format == "jsonl":
            for m in msgs:
                f.write(json.dumps(m, ensure_ascii=False) + "\n")
        else:
            ch = await b.channel(cid)
            f.write(f"# #{ch.get('name', cid)} ({len(msgs)} messages)\n\n")
            for m in msgs:
                a = m.get("author") or {}
                f.write(f"**{a.get('global_name') or a.get('username')}** ({m['timestamp'][:16].replace('T', ' ')})"
                        f"{' [bot]' if a.get('bot') else ''}\n{m.get('content', '')}\n")
                for at in m.get("attachments", []):
                    f.write(f"[attachment: {at['filename']}]({at['url']})\n")
                for e in m.get("embeds", []):
                    f.write(f"> [embed] {e.get('title', '')} {e.get('description', '')[:500]}\n")
                f.write("\n")
    return {"path": str(p), "messages": len(msgs),
            "from": msgs[0]["timestamp"] if msgs else None, "to": msgs[-1]["timestamp"] if msgs else None}


# ---------------------------------------------------------------- writing
@tool("messages", write=True)
async def message_send(channel: str, content: str | None = None, embeds: list[dict] | None = None,
                       reply_to: str | None = None, files: list[str] | None = None,
                       buttons: list[dict] | None = None, components: list[dict] | None = None,
                       mentions: str = "users", silent: bool = False, suppress_embeds: bool = False,
                       sticker_ids: list[str] | None = None, tts: bool = False, flags: int | None = None,
                       guild: str | None = None, bot: str | None = None) -> dict:
    """Send a message to a channel, thread or forum post. reply_to = message id/link to reply to.
    files = local paths to attach (25 MB each by default). embeds = Discord embed objects
    ({title, description, url, color, fields:[{name,value,inline}], image:{url}, footer:{text}}).
    buttons = [{label, url}] link buttons or [{label, custom_id, style}] (custom_id starting "mcp:" is
    auto-acknowledged by the gateway; see ask_buttons). components = raw components (overrides buttons;
    for Components V2 also pass flags=32768). mentions: none | users | users_roles | all (what may ping).
    silent = no push notification. Content limit 2000 characters."""
    b = bot_for(bot, write=True)
    cid = await channel_id(b, channel, guild)
    ref_cid = None
    if reply_to:
        link = parse_link(reply_to)
        if link and link["message_id"]:
            ref_cid, reply_to = link["channel_id"], link["message_id"]
    payload = build_payload(content, embeds, reply_to, buttons, components, mentions, silent, suppress_embeds,
                            sticker_ids, None, tts, flags, ref_cid)
    m = await b.rest.request("POST", f"/channels/{cid}/messages", json_body=payload, files=files)
    return message_brief(m, await _gid_of(b, cid))


@tool("messages", write=True)
async def dm_send(user: str, content: str | None = None, embeds: list[dict] | None = None,
                  files: list[str] | None = None, buttons: list[dict] | None = None, guild: str | None = None,
                  bot: str | None = None) -> dict:
    """Direct-message a user (id, mention, or name searched in `guild`). Fails with 403 code 50007 when the user
    blocks DMs from server members or shares no server with the bot."""
    b = bot_for(bot, write=True)
    gid = None
    if not re.fullmatch(r"<?@?!?\d{15,22}>?", user.strip()):
        gid = await guild_id(b, guild)
    uid = await user_id(b, user, gid)
    dm = await b.rest.post("/users/@me/channels", {"recipient_id": uid})
    payload = build_payload(content, embeds, buttons=buttons)
    m = await b.rest.request("POST", f"/channels/{dm['id']}/messages", json_body=payload, files=files)
    return {"dm_channel_id": dm["id"], **message_brief(m)}


@tool("messages")
async def dm_channel(user: str, guild: str | None = None, bot: str | None = None) -> dict:
    """Open (or get) the DM channel with a user, to read it with messages_read."""
    b = bot_for(bot)
    gid = None if re.fullmatch(r"<?@?!?\d{15,22}>?", user.strip()) else await guild_id(b, guild)
    uid = await user_id(b, user, gid)
    dm = await b.rest.post("/users/@me/channels", {"recipient_id": uid})
    return {"channel_id": dm["id"], "user": user_brief((dm.get("recipients") or [{}])[0])}


@tool("messages", write=True)
async def message_edit(message: str, content: str | None = None, embeds: list[dict] | None = None,
                       buttons: list[dict] | None = None, components: list[dict] | None = None,
                       keep_attachments: bool = True, files: list[str] | None = None,
                       suppress_embeds: bool | None = None, channel: str | None = None, guild: str | None = None,
                       bot: str | None = None) -> dict:
    """Edit a message the bot sent (content/embeds/buttons/components/files), or suppress embeds on anyone's
    message. Pass content="" to clear text, embeds=[] to remove embeds, components=[] to remove buttons."""
    b = bot_for(bot, write=True)
    cid, mid = await message_ref(b, message, channel, guild)
    body: dict[str, Any] = {}
    if content is not None:
        body["content"] = content
    if embeds is not None:
        body["embeds"] = embeds
    if components is not None:
        body["components"] = components
    elif buttons is not None:
        body["components"] = _components_from_buttons(buttons) or []
    if suppress_embeds is not None:
        body["flags"] = (1 << 2) if suppress_embeds else 0
    if files or not keep_attachments:
        cur = await b.rest.get(f"/channels/{cid}/messages/{mid}")
        body["attachments"] = ([{"id": a["id"]} for a in cur.get("attachments", [])] if keep_attachments else [])
        # new uploads get ids after the kept ones are listed by snowflake; rest._multipart appends index ids
    m = await b.rest.request("PATCH", f"/channels/{cid}/messages/{mid}", json_body=body, files=files)
    return message_brief(m)


@tool("messages", write=True, destructive=True)
async def message_delete(message: str, channel: str | None = None, reason: str | None = None,
                         guild: str | None = None, bot: str | None = None) -> dict:
    """Delete one message (the bot's own, or anyone's with Manage Messages)."""
    b = bot_for(bot, write=True)
    cid, mid = await message_ref(b, message, channel, guild)
    await b.rest.delete(f"/channels/{cid}/messages/{mid}", reason=reason)
    return {"deleted": mid}


@tool("moderation", write=True, destructive=True)
async def messages_purge(channel: str, limit: int = 100, author: str | None = None, contains: str | None = None,
                         after: str | None = None, before: str | None = None, include_bots: bool = True,
                         include_pinned: bool = False, dry_run: bool = True, reason: str | None = None,
                         guild: str | None = None, bot: str | None = None) -> dict:
    """Bulk-delete messages matching filters (author, contains regex, time window). Scans up to `limit` messages.
    dry_run=True (default) only lists what would go. Messages younger than 14 days are bulk-deleted in batches
    of 100; older ones are deleted one by one (slow, rate limited)."""
    b = bot_for(bot, write=not dry_run)
    cid = await channel_id(b, channel, guild)
    msgs = await fetch_messages(b, cid, limit, to_snowflake_bound(before), to_snowflake_bound(after))
    msgs = _filter(msgs, author, contains, include_bots, None)
    if not include_pinned:
        msgs = [m for m in msgs if not m.get("pinned")]
    if dry_run:
        return {"would_delete": len(msgs), "sample": [message_brief(m) for m in msgs[:20]]}
    cutoff = datetime.now(timezone.utc).timestamp() - 14 * 86400 + 600
    young = [m["id"] for m in msgs if snowflake_time(m["id"]).timestamp() > cutoff]
    old = [m["id"] for m in msgs if m["id"] not in set(young)]
    for i in range(0, len(young), 100):
        chunk = young[i:i + 100]
        if len(chunk) == 1:
            await b.rest.delete(f"/channels/{cid}/messages/{chunk[0]}", reason=reason)
        else:
            await b.rest.post(f"/channels/{cid}/messages/bulk-delete", {"messages": chunk}, reason=reason)
    for mid in old:
        await b.rest.delete(f"/channels/{cid}/messages/{mid}", reason=reason)
    return {"deleted": len(young) + len(old), "bulk": len(young), "single": len(old)}


@tool("messages", write=True)
async def message_crosspost(message: str, channel: str | None = None, guild: str | None = None,
                            bot: str | None = None) -> dict:
    """Publish a message in an announcement channel to every server that follows it."""
    b = bot_for(bot, write=True)
    cid, mid = await message_ref(b, message, channel, guild)
    return message_brief(await b.rest.post(f"/channels/{cid}/messages/{mid}/crosspost"))


@tool("messages", write=True)
async def message_forward(message: str, to_channel: str, channel: str | None = None, guild: str | None = None,
                          bot: str | None = None) -> dict:
    """Forward a message (Discord's native forward, shown with 'Forwarded') into another channel."""
    b = bot_for(bot, write=True)
    cid, mid = await message_ref(b, message, channel, guild)
    to = await channel_id(b, to_channel, guild)
    src = await b.channel(cid)
    m = await b.rest.post(f"/channels/{to}/messages", {"message_reference": {
        "type": 1, "message_id": mid, "channel_id": cid, **({"guild_id": src["guild_id"]} if src.get("guild_id") else {})}})
    return message_brief(m)


# ---------------------------------------------------------------- reactions
@tool("messages", write=True, idempotent=True)
async def reaction_add(message: str, emojis: list[str], channel: str | None = None, guild: str | None = None,
                       bot: str | None = None) -> dict:
    """React to a message with one or more emojis, in order: unicode ("✅") or custom ("name:id", "<:name:id>")."""
    b = bot_for(bot, write=True)
    cid, mid = await message_ref(b, message, channel, guild)
    for e in emojis:
        await b.rest.put(f"/channels/{cid}/messages/{mid}/reactions/{emoji_path(e)}/@me")
    return {"reacted": emojis}


@tool("messages", write=True)
async def reaction_remove(message: str, emoji: str | None = None, user: str | None = None, all_users: bool = False,
                          channel: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Remove reactions: the bot's own `emoji` (default), `user`'s `emoji`, every reaction of `emoji`
    (all_users=True), or ALL reactions on the message (all_users=True, no emoji)."""
    b = bot_for(bot, write=True)
    cid, mid = await message_ref(b, message, channel, guild)
    base = f"/channels/{cid}/messages/{mid}/reactions"
    if all_users and not emoji:
        await b.rest.delete(base)
    elif all_users:
        await b.rest.delete(f"{base}/{emoji_path(emoji)}")
    elif emoji:
        who = "@me" if not user else await user_id(b, user, await _gid_of(b, cid))
        await b.rest.delete(f"{base}/{emoji_path(emoji)}/{who}")
    else:
        raise ValueError("pass emoji (and optionally user), or all_users=True")
    return {"ok": True}


@tool("messages")
async def reactions_list(message: str, emoji: str | None = None, burst: bool = False, limit: int = 100,
                         channel: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Who reacted. With `emoji`: the users for that emoji (super reactions with burst=True). Without: the
    counts per emoji plus users for each."""
    b = bot_for(bot)
    cid, mid = await message_ref(b, message, channel, guild)

    async def users_for(e: str) -> list:
        out, after = [], None
        while len(out) < limit:
            page = await b.rest.get(f"/channels/{cid}/messages/{mid}/reactions/{emoji_path(e)}",
                                    params={"limit": 100, "after": after, "type": 1 if burst else 0})
            out += page
            if len(page) < 100:
                break
            after = page[-1]["id"]
        return [user_brief(u) for u in out[:limit]]

    if emoji:
        return {"emoji": emoji, "users": await users_for(emoji)}
    m = await b.rest.get(f"/channels/{cid}/messages/{mid}")
    res = {}
    for r in m.get("reactions", []):
        e = r["emoji"]
        key = e["name"] if not e.get("id") else f"{e['name']}:{e['id']}"
        res[key] = {"count": r["count"], "users": await users_for(key)}
    return {"reactions": res}


# ---------------------------------------------------------------- pins
@tool("messages")
async def pins_list(channel: str, guild: str | None = None, bot: str | None = None) -> dict:
    """Pinned messages of a channel or thread."""
    b = bot_for(bot)
    cid = await channel_id(b, channel, guild)
    try:
        out, before = [], None
        while True:
            page = await b.rest.get(f"/channels/{cid}/messages/pins", params={"limit": 50, "before": before})
            items = page.get("items", [])
            out += [i["message"] for i in items]
            if not page.get("has_more") or not items:
                break
            before = items[-1]["pinned_at"]
    except DiscordHTTPError as e:
        if e.status != 404:
            raise
        out = await b.rest.get(f"/channels/{cid}/pins")
    return {"count": len(out), "messages": [message_brief(m) for m in out]}


@tool("messages", write=True, idempotent=True)
async def message_pin(message: str, pin: bool = True, channel: str | None = None, reason: str | None = None,
                      guild: str | None = None, bot: str | None = None) -> dict:
    """Pin (pin=True) or unpin a message."""
    b = bot_for(bot, write=True)
    cid, mid = await message_ref(b, message, channel, guild)
    try:
        await b.rest.request("PUT" if pin else "DELETE", f"/channels/{cid}/messages/pins/{mid}", reason=reason)
    except DiscordHTTPError as e:
        if e.status != 404:
            raise
        await b.rest.request("PUT" if pin else "DELETE", f"/channels/{cid}/pins/{mid}", reason=reason)
    return {"pinned" if pin else "unpinned": mid}


# ---------------------------------------------------------------- polls
@tool("messages", write=True)
async def poll_create(channel: str, question: str, answers: list[str], duration_hours: int = 24,
                      multiselect: bool = False, content: str | None = None, guild: str | None = None,
                      bot: str | None = None) -> dict:
    """Post a native Discord poll (2-10 answers; an answer may start with an emoji followed by a space,
    e.g. "🔥 Fire"). duration 1-768 hours."""
    b = bot_for(bot, write=True)
    cid = await channel_id(b, channel, guild)
    ans = []
    for a in answers:
        parts = a.split(" ", 1)
        if len(parts) == 2 and not re.match(r"[\w\d]", parts[0][0]) and len(parts[0]) <= 4:
            ans.append({"poll_media": {"text": parts[1], "emoji": {"name": parts[0]}}})
        else:
            ans.append({"poll_media": {"text": a}})
    poll = {"question": {"text": question}, "answers": ans, "duration": duration_hours,
            "allow_multiselect": multiselect, "layout_type": 1}
    m = await b.rest.post(f"/channels/{cid}/messages", build_payload(content, poll=poll))
    return message_brief(m)


@tool("messages")
async def poll_results(message: str, voters: bool = True, channel: str | None = None, guild: str | None = None,
                       bot: str | None = None) -> dict:
    """Current results of a poll, with who voted for each answer when voters=True."""
    b = bot_for(bot)
    cid, mid = await message_ref(b, message, channel, guild)
    m = await b.rest.get(f"/channels/{cid}/messages/{mid}")
    p = m.get("poll") or {}
    counts = {c["id"]: c["count"] for c in (p.get("results") or {}).get("answer_counts", [])}
    res = []
    for a in p.get("answers", []):
        row = {"answer_id": a["answer_id"], "text": a["poll_media"].get("text"), "votes": counts.get(a["answer_id"], 0)}
        if voters and row["votes"]:
            us = await b.rest.get(f"/channels/{cid}/polls/{mid}/answers/{a['answer_id']}", params={"limit": 100})
            row["voters"] = [user_brief(u) for u in us.get("users", [])]
        res.append(row)
    return {"question": p.get("question", {}).get("text"), "expiry": p.get("expiry"),
            "finalized": (p.get("results") or {}).get("is_finalized"), "answers": res}


@tool("messages", write=True)
async def poll_end(message: str, channel: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """End a poll the bot created now."""
    b = bot_for(bot, write=True)
    cid, mid = await message_ref(b, message, channel, guild)
    return message_brief(await b.rest.post(f"/channels/{cid}/polls/{mid}/expire"))


@tool("messages", write=True)
async def typing_start(channel: str, guild: str | None = None, bot: str | None = None) -> dict:
    """Show 'Bot is typing…' in a channel for ~10 seconds."""
    b = bot_for(bot, write=True)
    await b.rest.post(f"/channels/{await channel_id(b, channel, guild)}/typing")
    return {"ok": True}
