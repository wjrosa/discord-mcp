"""Channels and categories: list, inspect, create, modify, delete, permission overwrites, order, follow,
effective-permission explainer."""
from __future__ import annotations

import re
from typing import Any

from .core import DiscordHTTPError, bot_for, channel_id, drop_none, guild_id, role_id, tool, user_id
from .util import (CHANNEL_TYPE_IDS, CHANNEL_TYPES, PERMISSIONS, channel_brief, int_to_perms, perms_to_int)


@tool("channels")
async def channels_list(type: str | None = None, category: str | None = None, include_threads: bool = False,
                        guild: str | None = None, bot: str | None = None) -> dict:
    """Channels of a server as a tree: categories with their channels (in Discord's order), plus channels with
    no category. type filters (text, voice, forum, announcement, stage, category, media). include_threads
    adds the active threads under their parent."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    chans = await b.channels(gid, fresh=True)
    threads = await b.active_threads(gid, fresh=True) if include_threads else []
    want = CHANNEL_TYPE_IDS.get(type) if type else None
    cat_id = await channel_id(b, category, gid) if category else None
    cats = sorted([c for c in chans if c["type"] == 4], key=lambda c: c.get("position", 0))
    def kids(pid):
        rows = sorted([c for c in chans if c.get("parent_id") == pid and c["type"] != 4],
                      key=lambda c: (c["type"] in (2, 13), c.get("position", 0)))
        out = []
        for c in rows:
            if want is not None and c["type"] != want:
                continue
            r = channel_brief(c)
            r.pop("overwrites", None)
            r.pop("available_tags", None)
            ths = [t for t in threads if t.get("parent_id") == c["id"]]
            if ths:
                r["threads"] = [{"id": t["id"], "name": t["name"]} for t in ths]
            out.append(r)
        return out
    tree = []
    if not cat_id:
        top = kids(None)
        if top:
            tree.append({"category": None, "channels": top})
    for c in cats:
        if cat_id and c["id"] != cat_id:
            continue
        tree.append({"category": {"id": c["id"], "name": c["name"]}, "channels": kids(c["id"])})
    return {"guild_id": gid, "total": len(chans), "tree": tree}


@tool("channels")
async def channel_info(channel: str, guild: str | None = None, bot: str | None = None) -> dict:
    """Everything about one channel/thread/forum: type, topic, parent, slowmode, forum tags and default
    reaction, permission overwrites (with role/member names)."""
    b = bot_for(bot)
    cid = await channel_id(b, channel, guild)
    c = await b.rest.get(f"/channels/{cid}")
    out = channel_brief(c)
    if c.get("guild_id"):
        roles = {r["id"]: r["name"] for r in await b.roles(c["guild_id"])}
        for o in out.get("overwrites", []):
            if o["type"] == "role":
                o["name"] = roles.get(o["id"], "?")
    for k in ("default_reaction_emoji", "default_auto_archive_duration", "default_thread_rate_limit_per_user",
              "default_sort_order", "default_forum_layout", "flags", "rtc_region", "video_quality_mode"):
        if c.get(k) is not None:
            out[k] = c[k]
    return out


def _overwrites(spec: list[dict] | None, resolved: dict[str, tuple[str, int]]) -> list[dict] | None:
    if spec is None:
        return None
    out = []
    for o in spec:
        tid, typ = resolved[o["target"]]
        out.append({"id": tid, "type": typ, "allow": perms_to_int(o.get("allow") or []) or "0",
                    "deny": perms_to_int(o.get("deny") or []) or "0"})
    return out


async def _resolve_targets(b, gid: str, spec: list[dict] | None) -> dict[str, tuple[str, int]]:
    out = {}
    role_ids = {r["id"] for r in await b.roles(gid)}
    for o in spec or []:
        t = o["target"]
        kind = o.get("type")
        raw = re.sub(r"[<@&!>]", "", str(t)).strip()
        if kind == "member" or str(t).lower() in ("me", "@me", "bot"):
            out[t] = (await user_id(b, t, gid), 1)
        elif raw.isdigit() and kind != "role":
            # a bare id: a role if the server has a role with that id, otherwise a member
            out[t] = (raw, 0) if raw in role_ids else (raw, 1)
        else:
            try:
                out[t] = (await role_id(b, gid, t), 0)
            except ValueError:
                if kind == "role":
                    raise
                out[t] = (await user_id(b, t, gid), 1)
    return out


@tool("channels", write=True)
async def channel_create(name: str, type: str = "text", category: str | None = None, topic: str | None = None,
                         position: int | None = None, slowmode: int | None = None, nsfw: bool | None = None,
                         overwrites: list[dict] | None = None, private_to: list[str] | None = None,
                         sync_with_category: bool = True, forum_tags: list[str] | None = None,
                         default_reaction: str | None = None, user_limit: int | None = None,
                         bitrate: int | None = None, extra: dict | None = None, reason: str | None = None,
                         guild: str | None = None, bot: str | None = None) -> dict:
    """Create a channel: type text | voice | category | announcement | stage | forum | media.
    category = parent category (id/name). overwrites = [{target: role/member name or id, type?: role|member,
    allow: [perm names], deny: [perm names]}]. private_to = shortcut: hide from @everyone and allow these roles/
    members to view. With neither, a channel in a category copies the category's permissions
    (sync_with_category). forum_tags = tag names for a forum. extra = any other Discord channel field."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    if type not in CHANNEL_TYPE_IDS:
        raise ValueError(f"type must be one of {sorted(CHANNEL_TYPE_IDS)}")
    body: dict[str, Any] = drop_none({"name": name, "type": CHANNEL_TYPE_IDS[type], "topic": topic,
                                      "position": position, "rate_limit_per_user": slowmode, "nsfw": nsfw,
                                      "user_limit": user_limit, "bitrate": bitrate})
    parent = None
    if category:
        body["parent_id"] = await channel_id(b, category, gid)
        parent = await b.channel(body["parent_id"])
    if private_to:
        overwrites = [{"target": "@everyone", "type": "role", "deny": ["view_channel"]}] + \
                     [{"target": t, "allow": ["view_channel", "send_messages", "read_message_history"]}
                      for t in private_to] + (overwrites or [])
    if overwrites is not None:
        res = await _resolve_targets(b, gid, overwrites)
        body["permission_overwrites"] = _overwrites(overwrites, res)
        # Never lock the bot out of a channel it creates: hiding it from @everyone without an allow for the
        # bot leaves a channel the bot can neither use nor delete.
        me = (await b.me())["id"]
        if not any(o["id"] == me for o in body["permission_overwrites"]):
            body["permission_overwrites"].append(
                {"id": me, "type": 1, "allow": perms_to_int(["view_channel", "send_messages",
                                                             "read_message_history"]), "deny": "0"})
    elif parent and sync_with_category:
        body["permission_overwrites"] = parent.get("permission_overwrites", [])
    if forum_tags:
        body["available_tags"] = [{"name": t[:20]} for t in forum_tags]
    if default_reaction:
        body["default_reaction_emoji"] = ({"emoji_id": default_reaction.split(":")[-1].rstrip(">")}
                                          if ":" in default_reaction else {"emoji_name": default_reaction})
    body |= extra or {}
    try:
        c = await b.rest.post(f"/guilds/{gid}/channels", body, reason=reason)
    except DiscordHTTPError as e:
        # A bot that cannot see a private category gets 50013 creating inside it: create top-level with the
        # overwrites, then move it in.
        if not (e.status == 403 and body.get("parent_id")):
            raise
        pid = body.pop("parent_id")
        c = await b.rest.post(f"/guilds/{gid}/channels", body, reason=reason)
        c = await b.rest.patch(f"/channels/{c['id']}", {"parent_id": pid}, reason=reason)
    b.forget(f"ch:{gid}")
    return channel_brief(c)


@tool("channels", write=True)
async def channel_modify(channel: str, name: str | None = None, topic: str | None = None,
                         category: str | None = None, position: int | None = None, slowmode: int | None = None,
                         nsfw: bool | None = None, sync_with_category: bool = False,
                         user_limit: int | None = None, bitrate: int | None = None, type: str | None = None,
                         default_reaction: str | None = None, extra: dict | None = None,
                         reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Change a channel: name, topic, move to category (category="none" to remove), position, slowmode
    seconds, nsfw, voice limits, convert text<->announcement (type), forum default reaction. extra = any other
    Discord channel field (e.g. {"default_auto_archive_duration": 10080, "flags": 16}).
    sync_with_category=True copies the (new) category's permissions."""
    b = bot_for(bot, write=True)
    cid = await channel_id(b, channel, guild)
    body: dict[str, Any] = drop_none({"name": name, "topic": topic, "position": position,
                                      "rate_limit_per_user": slowmode, "nsfw": nsfw, "user_limit": user_limit,
                                      "bitrate": bitrate})
    if type:
        body["type"] = CHANNEL_TYPE_IDS[type]
    if category is not None:
        body["parent_id"] = None if category.lower() in ("none", "") else await channel_id(b, category, guild)
    if sync_with_category:
        pid = body.get("parent_id") or (await b.rest.get(f"/channels/{cid}")).get("parent_id")
        if pid:
            body["permission_overwrites"] = (await b.rest.get(f"/channels/{pid}")).get("permission_overwrites", [])
    if default_reaction is not None:
        body["default_reaction_emoji"] = (None if not default_reaction else
                                          {"emoji_id": default_reaction.split(":")[-1].rstrip(">")}
                                          if ":" in default_reaction else {"emoji_name": default_reaction})
    body |= extra or {}
    if not body:
        raise ValueError("nothing to change")
    c = await b.rest.patch(f"/channels/{cid}", body, reason=reason)
    b.forget()
    return channel_brief(c)


@tool("channels", write=True, destructive=True)
async def channel_delete(channel: str, reason: str | None = None, guild: str | None = None,
                         bot: str | None = None) -> dict:
    """Delete a channel, category or thread permanently (a category's channels are kept, uncategorized)."""
    b = bot_for(bot, write=True)
    cid = await channel_id(b, channel, guild)
    c = await b.rest.delete(f"/channels/{cid}", reason=reason)
    b.forget()
    return {"deleted": cid, "name": c.get("name") if isinstance(c, dict) else None}


@tool("channels", write=True, idempotent=True)
async def channel_permissions_set(channel: str, target: str, allow: list[str] | None = None,
                                  deny: list[str] | None = None, neutral: list[str] | None = None,
                                  target_type: str | None = None, replace: bool = False,
                                  reason: str | None = None, guild: str | None = None,
                                  bot: str | None = None) -> dict:
    """Set a permission overwrite on a channel/category for a role or member (target = name/id/@everyone).
    By default MERGES with the existing overwrite: perms in allow become allowed, in deny denied, in neutral
    reset; replace=True writes exactly allow/deny. Permission names: view_channel, send_messages,
    read_message_history, manage_messages, attach_files, add_reactions, connect, speak, manage_threads,
    send_messages_in_threads, create_public_threads, ... (see permissions_list)."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    cid = await channel_id(b, channel, gid)
    tid, typ = (await _resolve_targets(b, gid, [{"target": target, "type": target_type}]))[target]
    c = await b.rest.get(f"/channels/{cid}")
    cur = next((o for o in c.get("permission_overwrites", []) if o["id"] == tid), None)
    a = 0 if replace or not cur else int(cur["allow"])
    d = 0 if replace or not cur else int(cur["deny"])
    for p in allow or []:
        bit = 1 << PERMISSIONS[p.lower()]
        a |= bit
        d &= ~bit
    for p in deny or []:
        bit = 1 << PERMISSIONS[p.lower()]
        d |= bit
        a &= ~bit
    for p in neutral or []:
        bit = 1 << PERMISSIONS[p.lower()]
        a &= ~bit
        d &= ~bit
    await b.rest.put(f"/channels/{cid}/permissions/{tid}", {"type": typ, "allow": str(a), "deny": str(d)},
                     reason=reason)
    b.forget(f"c:{cid}")
    return {"channel": cid, "target": tid, "allow": int_to_perms(a), "deny": int_to_perms(d)}


@tool("channels", write=True, idempotent=True)
async def channel_permissions_delete(channel: str, target: str, reason: str | None = None,
                                     guild: str | None = None, bot: str | None = None) -> dict:
    """Remove a role's or member's permission overwrite from a channel (it falls back to server permissions)."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    cid = await channel_id(b, channel, gid)
    tid, _ = (await _resolve_targets(b, gid, [{"target": target}]))[target]
    await b.rest.delete(f"/channels/{cid}/permissions/{tid}", reason=reason)
    return {"removed": tid}


@tool("channels", write=True)
async def channels_reorder(order: list[dict], guild: str | None = None, bot: str | None = None) -> dict:
    """Move channels: order = [{channel, position?, category?, lock_permissions?}] (category "none" = top
    level)."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    body = []
    for o in order:
        row: dict[str, Any] = {"id": await channel_id(b, o["channel"], gid)}
        if "position" in o:
            row["position"] = o["position"]
        if "category" in o:
            row["parent_id"] = None if str(o["category"]).lower() in ("none", "") else \
                await channel_id(b, o["category"], gid)
        if "lock_permissions" in o:
            row["lock_permissions"] = o["lock_permissions"]
        body.append(row)
    await b.rest.patch(f"/guilds/{gid}/channels", body)
    b.forget(f"ch:{gid}")
    return {"moved": len(body)}


@tool("channels", write=True)
async def channel_follow(announcement_channel: str, target_channel: str, guild: str | None = None,
                         bot: str | None = None) -> dict:
    """Follow an announcement channel into another channel (creates a webhook in the target)."""
    b = bot_for(bot, write=True)
    src = await channel_id(b, announcement_channel, guild)
    dst = await channel_id(b, target_channel, guild)
    return await b.rest.post(f"/channels/{src}/followers", {"webhook_channel_id": dst})


@tool("core")
async def permissions_list() -> dict:
    """All Discord permission names this server understands, with their bit."""
    return {"permissions": PERMISSIONS, "channel_types": CHANNEL_TYPES}


@tool("channels")
async def permissions_explain(channel: str, who: str, guild: str | None = None, bot: str | None = None) -> dict:
    """Effective permissions of a member (or of a role alone, or "me" for the bot) in a channel, computed like
    Discord does (base roles -> @everyone overwrite -> role overwrites -> member overwrite), with the step
    that decided view_channel/send_messages. Answers 'why can't X see/post in #Y'."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    cid = await channel_id(b, channel, gid)
    c = await b.rest.get(f"/channels/{cid}")
    roles = {r["id"]: r for r in await b.roles(gid, fresh=True)}
    g = await b.cached(f"g:{gid}", 300, lambda: b.rest.get(f"/guilds/{gid}"))
    member_roles: list[str] = []
    uid = None
    try:
        rid = await role_id(b, gid, who)
        member_roles = [rid] if rid != gid else []
        label = f"role {roles.get(rid, {}).get('name')}"
    except ValueError:
        uid = await user_id(b, who, gid)
        m = await b.rest.get(f"/guilds/{gid}/members/{uid}")
        member_roles = m.get("roles", [])
        label = f"member {m['user']['username']}"
    if uid and uid == g.get("owner_id"):
        return {"who": label, "owner": True, "permissions": ["all (server owner)"]}
    perms = int(roles[gid]["permissions"])
    for r in member_roles:
        perms |= int(roles.get(r, {}).get("permissions", 0))
    if perms & (1 << 3):
        return {"who": label, "administrator": True, "permissions": ["all (administrator)"]}
    trail = [("base roles", int_to_perms(perms))]
    ows = {o["id"]: o for o in c.get("permission_overwrites", [])}
    # threads inherit from their parent channel
    if c.get("type") in (10, 11, 12) and c.get("parent_id"):
        p = await b.rest.get(f"/channels/{c['parent_id']}")
        ows = {o["id"]: o for o in p.get("permission_overwrites", [])}
    if gid in ows:
        perms = (perms & ~int(ows[gid]["deny"])) | int(ows[gid]["allow"])
        trail.append(("@everyone overwrite", {"allow": int_to_perms(ows[gid]["allow"]),
                                              "deny": int_to_perms(ows[gid]["deny"])}))
    a = d = 0
    for r in member_roles:
        if r in ows:
            a |= int(ows[r]["allow"])
            d |= int(ows[r]["deny"])
            trail.append((f"role overwrite {roles.get(r, {}).get('name')}",
                          {"allow": int_to_perms(ows[r]["allow"]), "deny": int_to_perms(ows[r]["deny"])}))
    perms = (perms & ~d) | a
    if uid and uid in ows:
        perms = (perms & ~int(ows[uid]["deny"])) | int(ows[uid]["allow"])
        trail.append(("member overwrite", {"allow": int_to_perms(ows[uid]["allow"]),
                                           "deny": int_to_perms(ows[uid]["deny"])}))
    if not perms & (1 << 10):
        perms = 0  # no view_channel means nothing else applies
    return {"who": label, "channel": c.get("name"), "permissions": int_to_perms(perms),
            "can_view": bool(perms & (1 << 10)), "can_send": bool(perms & (1 << 11)) or bool(perms & (1 << 38)),
            "trail": trail}
