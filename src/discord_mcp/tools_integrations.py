"""Webhooks, scheduled events, AutoMod, invites, slash commands, stage, monetization, raw API access."""
from __future__ import annotations

import re
from typing import Any

from .core import (READ_ONLY, bot_for, channel_id, config, drop_none, guild_id, message_ref, role_id, tool,
                   user_id)
from .rest import Rest, data_uri
from .tools_messages import build_payload
from .util import message_brief, parse_when, user_brief

WEBHOOK_URL = re.compile(r"discord(?:app)?\.com/api(?:/v\d+)?/webhooks/(\d+)/([\w-]+)")


# ---------------------------------------------------------------- webhooks
@tool("webhooks")
async def webhooks_list(channel: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Webhooks of a channel, or of the whole server. URLs (which are secrets) are not shown; use the id."""
    b = bot_for(bot)
    if channel:
        hooks = await b.rest.get(f"/channels/{await channel_id(b, channel, guild)}/webhooks")
    else:
        hooks = await b.rest.get(f"/guilds/{await guild_id(b, guild)}/webhooks")
    return {"count": len(hooks), "webhooks": [{"id": h["id"], "name": h.get("name"), "channel_id": h.get("channel_id"),
                                               "type": {1: "incoming", 2: "channel_follower", 3: "application"}.get(h["type"]),
                                               "created_by": (h.get("user") or {}).get("username"),
                                               "source": (h.get("source_channel") or {}).get("name")} for h in hooks]}


@tool("webhooks", write=True)
async def webhook_create(channel: str, name: str, avatar_path: str | None = None, reveal_url: bool = False,
                         reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Create an incoming webhook in a channel. The URL is a secret: it is returned only with reveal_url=True
    (store it in a secrets file, not in chat logs)."""
    b = bot_for(bot, write=True)
    cid = await channel_id(b, channel, guild)
    h = await b.rest.post(f"/channels/{cid}/webhooks",
                          drop_none({"name": name, "avatar": data_uri(avatar_path) if avatar_path else None}),
                          reason=reason)
    out = {"id": h["id"], "name": h["name"], "channel_id": h["channel_id"]}
    if reveal_url:
        out["url"] = f"https://discord.com/api/webhooks/{h['id']}/{h['token']}"
    return out


@tool("webhooks", write=True)
async def webhook_modify(webhook_id: str, name: str | None = None, channel: str | None = None,
                         avatar_path: str | None = None, delete: bool = False, reason: str | None = None,
                         guild: str | None = None, bot: str | None = None) -> dict:
    """Rename a webhook, move it to another channel (its URL keeps working), change its avatar, or delete it."""
    b = bot_for(bot, write=True)
    if delete:
        await b.rest.delete(f"/webhooks/{webhook_id}", reason=reason)
        return {"deleted": webhook_id}
    body = drop_none({"name": name, "avatar": data_uri(avatar_path) if avatar_path else None})
    if channel:
        body["channel_id"] = await channel_id(b, channel, guild)
    h = await b.rest.patch(f"/webhooks/{webhook_id}", body, reason=reason)
    return {"id": h["id"], "name": h["name"], "channel_id": h["channel_id"]}


@tool("webhooks", write=True)
async def webhook_send(webhook_url: str, content: str | None = None, embeds: list[dict] | None = None,
                       username: str | None = None, avatar_url: str | None = None, files: list[str] | None = None,
                       thread_id: str | None = None, thread_name: str | None = None,
                       applied_tags: list[str] | None = None, mentions: str = "none", silent: bool = False,
                       edit_message_id: str | None = None) -> dict:
    """Post through a webhook URL (no bot needed): content/embeds/files, custom username/avatar, into a thread
    (thread_id) or as a new forum post (thread_name + applied_tags ids). edit_message_id edits a message this
    webhook sent instead. Pings are off unless mentions says otherwise."""
    if READ_ONLY:
        raise PermissionError("server is read-only")
    m = WEBHOOK_URL.search(webhook_url)
    if not m:
        raise ValueError("not a Discord webhook URL")
    wid, tok = m.groups()
    rest = Rest("", )
    payload = build_payload(content, embeds, mentions=mentions, silent=silent)
    payload |= drop_none({"username": username, "avatar_url": avatar_url, "thread_name": thread_name,
                          "applied_tags": applied_tags})
    params = drop_none({"wait": True, "thread_id": thread_id})
    try:
        if edit_message_id:
            payload.pop("username", None)
            payload.pop("avatar_url", None)
            r = await rest.request("PATCH", f"/webhooks/{wid}/{tok}/messages/{edit_message_id}", json_body=payload,
                                   params=drop_none({"thread_id": thread_id}), files=files, auth=False)
        else:
            r = await rest.request("POST", f"/webhooks/{wid}/{tok}", json_body=payload, params=params, files=files,
                                   auth=False)
    finally:
        await rest.close()
    return message_brief(r) if isinstance(r, dict) and r.get("id") else r


@tool("webhooks")
async def webhook_info(webhook_url: str) -> dict:
    """Which server/channel a webhook URL posts to, and its name (no bot needed)."""
    m = WEBHOOK_URL.search(webhook_url)
    if not m:
        raise ValueError("not a Discord webhook URL")
    rest = Rest("")
    try:
        h = await rest.get(f"/webhooks/{m.group(1)}/{m.group(2)}", auth=False)
    finally:
        await rest.close()
    return {"id": h["id"], "name": h.get("name"), "channel_id": h.get("channel_id"), "guild_id": h.get("guild_id")}


# ---------------------------------------------------------------- scheduled events
@tool("events")
async def events_list(guild: str | None = None, bot: str | None = None) -> dict:
    """Scheduled events of the server with interested-user counts."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    evs = await b.rest.get(f"/guilds/{gid}/scheduled-events", params={"with_user_count": True})
    st = {1: "scheduled", 2: "active", 3: "completed", 4: "canceled"}
    return {"count": len(evs), "events": [{"id": e["id"], "name": e["name"], "start": e["scheduled_start_time"],
                                           "end": e.get("scheduled_end_time"), "status": st.get(e["status"]),
                                           "location": (e.get("entity_metadata") or {}).get("location") or e.get("channel_id"),
                                           "interested": e.get("user_count"), "description": e.get("description"),
                                           "link": f"https://discord.com/events/{gid}/{e['id']}"} for e in evs]}


@tool("events", write=True)
async def event_create(name: str, start: str, end: str | None = None, location: str | None = None,
                       voice_channel: str | None = None, description: str | None = None,
                       image_path: str | None = None, recurrence: dict | None = None, reason: str | None = None,
                       guild: str | None = None, bot: str | None = None) -> dict:
    """Create a scheduled event: external (location text/URL, needs `end`) or in a voice/stage channel.
    start/end = ISO time or relative ("+2d"). recurrence = Discord recurrence_rule object."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    body: dict[str, Any] = {"name": name, "privacy_level": 2,
                            "scheduled_start_time": parse_when(start).isoformat()}
    if end:
        body["scheduled_end_time"] = parse_when(end).isoformat()
    if voice_channel:
        cid = await channel_id(b, voice_channel, gid)
        ch = await b.channel(cid)
        body |= {"channel_id": cid, "entity_type": 1 if ch["type"] == 13 else 2}
    else:
        if not end:
            raise ValueError("an external event needs `end`")
        body |= {"entity_type": 3, "entity_metadata": {"location": location or "Online"}}
    body |= drop_none({"description": description, "image": data_uri(image_path) if image_path else None,
                       "recurrence_rule": recurrence})
    e = await b.rest.post(f"/guilds/{gid}/scheduled-events", body, reason=reason)
    return {"id": e["id"], "name": e["name"], "link": f"https://discord.com/events/{gid}/{e['id']}"}


@tool("events", write=True)
async def event_modify(event_id: str, name: str | None = None, start: str | None = None, end: str | None = None,
                       description: str | None = None, location: str | None = None, status: str | None = None,
                       image_path: str | None = None, delete: bool = False, reason: str | None = None,
                       guild: str | None = None, bot: str | None = None) -> dict:
    """Edit a scheduled event, start/end it (status active | completed | canceled) or delete it."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    path = f"/guilds/{gid}/scheduled-events/{event_id}"
    if delete:
        await b.rest.delete(path, reason=reason)
        return {"deleted": event_id}
    body = drop_none({"name": name, "description": description,
                      "scheduled_start_time": parse_when(start).isoformat() if start else None,
                      "scheduled_end_time": parse_when(end).isoformat() if end else None,
                      "status": {"active": 2, "completed": 3, "canceled": 4}.get(status) if status else None,
                      "image": data_uri(image_path) if image_path else None})
    if location:
        body["entity_metadata"] = {"location": location}
    e = await b.rest.patch(path, body, reason=reason)
    return {"id": e["id"], "name": e["name"], "status": e["status"]}


@tool("events")
async def event_users(event_id: str, limit: int = 100, guild: str | None = None, bot: str | None = None) -> dict:
    """Users marked interested in a scheduled event."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    us = await b.rest.get(f"/guilds/{gid}/scheduled-events/{event_id}/users",
                          params={"limit": min(limit, 100), "with_member": False})
    return {"count": len(us), "users": [user_brief(u["user"]) for u in us]}


# ---------------------------------------------------------------- automod
@tool("automod")
async def automod_rules(guild: str | None = None, bot: str | None = None) -> dict:
    """AutoMod rules (keyword, spam, mention spam, member profile) with their actions (needs Manage Server)."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    rules = await b.rest.get(f"/guilds/{gid}/auto-moderation/rules")
    trig = {1: "keyword", 3: "spam", 4: "keyword_preset", 5: "mention_spam", 6: "member_profile"}
    return {"rules": [{"id": r["id"], "name": r["name"], "enabled": r["enabled"],
                       "trigger": trig.get(r["trigger_type"], r["trigger_type"]), "metadata": r["trigger_metadata"],
                       "actions": r["actions"], "exempt_roles": r["exempt_roles"],
                       "exempt_channels": r["exempt_channels"]} for r in rules]}


@tool("automod", write=True)
async def automod_rule_set(rule: dict, rule_id: str | None = None, delete: bool = False,
                           reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Create (no rule_id), update (rule_id) or delete an AutoMod rule with Discord's rule JSON, e.g.
    {"name": "No invites", "event_type": 1, "trigger_type": 1, "trigger_metadata": {"regex_patterns":
    ["discord\\.gg/"]}, "actions": [{"type": 1}], "enabled": true}. Action types: 1 block, 2 alert to
    {"channel_id"}, 3 timeout {"duration_seconds"}, 4 block member interactions."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    base = f"/guilds/{gid}/auto-moderation/rules"
    if delete:
        await b.rest.delete(f"{base}/{rule_id}", reason=reason)
        return {"deleted": rule_id}
    if rule_id:
        return await b.rest.patch(f"{base}/{rule_id}", rule, reason=reason)
    return await b.rest.post(base, rule, reason=reason)


# ---------------------------------------------------------------- invites
@tool("invites")
async def invites_list(channel: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Active invites of the server (or one channel): code, inviter, uses, expiry."""
    b = bot_for(bot)
    path = (f"/channels/{await channel_id(b, channel, guild)}/invites" if channel
            else f"/guilds/{await guild_id(b, guild)}/invites")
    inv = await b.rest.get(path)
    return {"count": len(inv), "invites": [{"code": i["code"], "url": f"https://discord.gg/{i['code']}",
                                            "channel": (i.get("channel") or {}).get("name"),
                                            "inviter": (i.get("inviter") or {}).get("username"), "uses": i.get("uses"),
                                            "max_uses": i.get("max_uses"), "expires_at": i.get("expires_at"),
                                            "temporary": i.get("temporary")} for i in inv]}


@tool("invites", write=True)
async def invite_create(channel: str, max_age_hours: float = 0, max_uses: int = 0, temporary: bool = False,
                        unique: bool = False, reason: str | None = None, guild: str | None = None,
                        bot: str | None = None) -> dict:
    """Create an invite to a channel. max_age_hours 0 = never expires (max 168), max_uses 0 = unlimited,
    temporary = kicked when they go offline without a role, unique = never reuse an existing one."""
    b = bot_for(bot, write=True)
    cid = await channel_id(b, channel, guild)
    i = await b.rest.post(f"/channels/{cid}/invites", {"max_age": int(max_age_hours * 3600), "max_uses": max_uses,
                                                       "temporary": temporary, "unique": unique}, reason=reason)
    return {"code": i["code"], "url": f"https://discord.gg/{i['code']}", "expires_at": i.get("expires_at")}


@tool("invites")
async def invite_info(code: str, bot: str | None = None) -> dict:
    """What an invite (code or discord.gg link) leads to: server, channel, member counts, expiry."""
    b = bot_for(bot)
    c = code.rstrip("/").rsplit("/", 1)[-1]
    i = await b.rest.get(f"/invites/{c}", params={"with_counts": True, "with_expiration": True})
    return {"code": c, "guild": (i.get("guild") or {}).get("name"), "guild_id": (i.get("guild") or {}).get("id"),
            "channel": (i.get("channel") or {}).get("name"), "members": i.get("approximate_member_count"),
            "online": i.get("approximate_presence_count"), "expires_at": i.get("expires_at"),
            "inviter": (i.get("inviter") or {}).get("username")}


@tool("invites", write=True, destructive=True)
async def invite_delete(code: str, reason: str | None = None, bot: str | None = None) -> dict:
    """Revoke an invite."""
    b = bot_for(bot, write=True)
    c = code.rstrip("/").rsplit("/", 1)[-1]
    await b.rest.delete(f"/invites/{c}", reason=reason)
    return {"revoked": c}


# ---------------------------------------------------------------- application commands
async def _app_id(b) -> str:
    return (await b.cached("app", 3600, lambda: b.rest.get("/applications/@me")))["id"]


@tool("commands")
async def commands_list(guild: str | None = None, global_: bool = False, bot: str | None = None) -> dict:
    """The bot's slash/context-menu commands: global (global_=True) or registered in one server."""
    b = bot_for(bot)
    app = await _app_id(b)
    path = f"/applications/{app}/commands" if global_ else f"/applications/{app}/guilds/{await guild_id(b, guild)}/commands"
    cmds = await b.rest.get(path, params={"with_localizations": False})
    return {"count": len(cmds), "commands": [{"id": c["id"], "name": c["name"], "type": c.get("type"),
                                              "description": c.get("description"),
                                              "options": [o["name"] for o in c.get("options", [])]} for c in cmds]}


@tool("commands", write=True)
async def command_set(definition: dict | None = None, command_id: str | None = None, delete: bool = False,
                      overwrite_all: list[dict] | None = None, guild: str | None = None, global_: bool = False,
                      bot: str | None = None) -> Any:
    """Register (definition), edit (command_id + definition), delete (command_id + delete=True) or replace the
    whole set (overwrite_all=[...]) of slash commands, globally or per server. Note: answering a command
    needs code that runs when it is used (this server only auto-acknowledges buttons with custom_id 'mcp:')."""
    b = bot_for(bot, write=True)
    app = await _app_id(b)
    base = f"/applications/{app}/commands" if global_ else f"/applications/{app}/guilds/{await guild_id(b, guild)}/commands"
    if overwrite_all is not None:
        return await b.rest.put(base, overwrite_all)
    if delete:
        return await b.rest.delete(f"{base}/{command_id}")
    if command_id:
        return await b.rest.patch(f"{base}/{command_id}", definition)
    return await b.rest.post(base, definition)


# ---------------------------------------------------------------- stage / voice
@tool("voice", write=True)
async def stage_instance(channel: str, action: str = "get", topic: str | None = None, notify: bool = False,
                         reason: str | None = None, guild: str | None = None, bot: str | None = None) -> Any:
    """Stage channel: action = get | start (topic; notify=True pings @everyone-interested) | modify (topic) |
    end."""
    b = bot_for(bot, write=action != "get")
    cid = await channel_id(b, channel, guild)
    if action == "get":
        return await b.rest.get(f"/stage-instances/{cid}")
    if action == "start":
        return await b.rest.post("/stage-instances", {"channel_id": cid, "topic": topic,
                                                      "send_start_notification": notify}, reason=reason)
    if action == "modify":
        return await b.rest.patch(f"/stage-instances/{cid}", {"topic": topic}, reason=reason)
    if action == "end":
        return await b.rest.delete(f"/stage-instances/{cid}", reason=reason)
    raise ValueError("action: get | start | modify | end")


@tool("voice", write=True)
async def voice_channel_status(channel: str, status: str = "", guild: str | None = None,
                               bot: str | None = None) -> dict:
    """Set the status text shown under a voice channel ("" clears). The bot must be connected or have Manage
    Channels."""
    b = bot_for(bot, write=True)
    cid = await channel_id(b, channel, guild)
    await b.rest.put(f"/channels/{cid}/voice-status", {"status": status})
    return {"ok": True}


# ---------------------------------------------------------------- monetization
@tool("monetization")
async def monetization(what: str = "skus", user: str | None = None, sku_id: str | None = None,
                       bot: str | None = None) -> Any:
    """App monetization (Premium Apps): what = skus | entitlements (optionally for `user` / `sku_id`) |
    subscriptions (needs sku_id)."""
    b = bot_for(bot)
    app = await _app_id(b)
    if what == "skus":
        return await b.rest.get(f"/applications/{app}/skus")
    if what == "entitlements":
        params = drop_none({"user_id": await user_id(b, user) if user else None, "sku_ids": sku_id, "limit": 100})
        return await b.rest.get(f"/applications/{app}/entitlements", params=params)
    if what == "subscriptions":
        return await b.rest.get(f"/skus/{sku_id}/subscriptions",
                                params=drop_none({"user_id": await user_id(b, user) if user else None}))
    raise ValueError("what: skus | entitlements | subscriptions")


@tool("monetization", write=True)
async def entitlement_action(action: str, entitlement_id: str | None = None, sku_id: str | None = None,
                             owner: str | None = None, bot: str | None = None) -> Any:
    """action = consume (entitlement_id, for one-time consumables) | test_create (sku_id, owner user id) |
    test_delete (entitlement_id)."""
    b = bot_for(bot, write=True)
    app = await _app_id(b)
    if action == "consume":
        return await b.rest.post(f"/applications/{app}/entitlements/{entitlement_id}/consume")
    if action == "test_create":
        return await b.rest.post(f"/applications/{app}/entitlements",
                                 {"sku_id": sku_id, "owner_id": owner, "owner_type": 2})
    if action == "test_delete":
        return await b.rest.delete(f"/applications/{app}/entitlements/{entitlement_id}")
    raise ValueError("action: consume | test_create | test_delete")


# ---------------------------------------------------------------- raw
@tool("raw", write=True, destructive=True, mixed=True)
async def discord_api(method: str, path: str, body: Any = None, params: dict | None = None,
                      reason: str | None = None, files: list[str] | None = None, bot: str | None = None) -> Any:
    """Call any Discord REST v10 endpoint directly, for whatever has no dedicated tool. path like
    "/guilds/{id}/onboarding" (no base URL). body = JSON; files = local paths (multipart, payload_json = body).
    GET works on read-only profiles; other methods need write access. Docs: https://discord.com/developers/docs"""
    m = method.upper()
    b = bot_for(bot, write=m != "GET")
    return await b.rest.request(m, path, json_body=body, params=params, reason=reason, files=files)
