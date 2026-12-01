"""Live tools: gateway events, presence, waiting for replies/reactions, button prompts."""
from __future__ import annotations

import asyncio
import re
import secrets
import time
from typing import Any

from .core import bot_for, channel_id, guild_id, message_ref, role_id, tool, user_id
from .tools_messages import build_payload
from .util import message_brief, user_brief

ACTIVITY = {"playing": 0, "streaming": 1, "listening": 2, "watching": 3, "custom": 4, "competing": 5}


def _event_view(ev: dict) -> dict:
    d = ev["data"]
    t = ev["type"]
    out: dict[str, Any] = {"seq": ev["seq"], "type": t, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ev["at"]))}
    if t.startswith("MESSAGE_CREATE") or t == "MESSAGE_UPDATE":
        out["message"] = message_brief(d, d.get("guild_id"))
    elif t.startswith("MESSAGE_REACTION"):
        out |= {"channel_id": d.get("channel_id"), "message_id": d.get("message_id"), "user_id": d.get("user_id"),
                "emoji": (d.get("emoji") or {}).get("name")}
    elif t == "INTERACTION_CREATE":
        out |= {"interaction_id": d["id"], "custom_id": (d.get("data") or {}).get("custom_id"),
                "values": (d.get("data") or {}).get("values"), "command": (d.get("data") or {}).get("name"),
                "user": user_brief((d.get("member") or {}).get("user") or d.get("user")),
                "channel_id": d.get("channel_id"), "message_id": (d.get("message") or {}).get("id"),
                "acknowledged": d.get("_acked", False)}
    elif t.startswith("GUILD_MEMBER"):
        out |= {"user": user_brief(d.get("user")), "guild_id": d.get("guild_id")}
    else:
        keep = {k: v for k, v in d.items() if isinstance(v, (str, int, bool)) and k not in ("token",)}
        out["data"] = keep
    return out


def _pred(types, channel, user, contains, custom_id):
    rx = re.compile(contains, re.I) if contains else None
    T = {t.upper() for t in types or []}

    def p(ev: dict) -> bool:
        d = ev["data"]
        if T and ev["type"] not in T:
            return False
        if channel and channel not in (d.get("channel_id"), d.get("id") if ev["type"].startswith("THREAD") else None,
                                       (d.get("thread") or {}).get("id")):
            return False
        if user:
            uid = d.get("user_id") or (d.get("author") or {}).get("id") or (d.get("user") or {}).get("id") or \
                  ((d.get("member") or {}).get("user") or {}).get("id")
            if uid not in user:
                return False
        if rx and not rx.search(d.get("content") or ""):
            return False
        if custom_id and not ((d.get("data") or {}).get("custom_id") or "").startswith(custom_id):
            return False
        return True

    return p


@tool("live")
async def gateway_start(bot: str | None = None) -> dict:
    """Connect this bot to the Discord gateway so live events are buffered (messages, reactions, joins, button
    clicks...). Other live tools call it on demand. Privileged intents the bot lacks are dropped and reported."""
    b = bot_for(bot)
    gw = await b.gw()
    return gw.status()


@tool("live")
async def gateway_status(stop: bool = False, bot: str | None = None) -> dict:
    """Gateway connection state and buffer size; stop=True disconnects."""
    b = bot_for(bot)
    if not b.gateway:
        return {"state": "stopped"}
    if stop:
        return await b.gateway.stop()
    return b.gateway.status()


@tool("live")
async def events_read(types: list[str] | None = None, channel: str | None = None, user: str | None = None,
                      contains: str | None = None, after_seq: int = 0, limit: int = 50, guild: str | None = None,
                      bot: str | None = None) -> dict:
    """Events received since the gateway connected (starts it if needed), filtered by type (MESSAGE_CREATE,
    MESSAGE_REACTION_ADD, GUILD_MEMBER_ADD, THREAD_CREATE, INTERACTION_CREATE, ...), channel, user, text regex.
    Pass the returned last_seq as after_seq next time to get only newer events."""
    b = bot_for(bot)
    gw = await b.gw()
    cid = await channel_id(b, channel, guild) if channel else None
    uids = {await user_id(b, user, await guild_id(b, guild))} if user else None
    evs = gw.query(_pred(types, cid, uids, contains, None), after_seq, limit)
    return {"last_seq": gw.seq, "count": len(evs), "events": [_event_view(e) for e in evs], "gateway": gw.state}


@tool("live")
async def events_wait(types: list[str] | None = None, channel: str | None = None, user: str | None = None,
                      contains: str | None = None, timeout_seconds: float = 300, after_seq: int | None = None,
                      guild: str | None = None, bot: str | None = None) -> dict:
    """Block until the next matching gateway event (or timeout, max 3600 s). Same filters as events_read.
    after_seq defaults to 'now', so only events from here on count."""
    b = bot_for(bot)
    gw = await b.gw()
    cid = await channel_id(b, channel, guild) if channel else None
    uids = {await user_id(b, user, await guild_id(b, guild))} if user else None
    ev = await gw.wait(_pred(types, cid, uids, contains, None), gw.seq if after_seq is None else after_seq,
                       min(timeout_seconds, 3600))
    return {"event": _event_view(ev) if ev else None, "timed_out": ev is None, "last_seq": gw.seq}


@tool("live", write=True)
async def presence_set(status: str = "online", activity: str | None = None, activity_type: str = "custom",
                       url: str | None = None, bot: str | None = None) -> dict:
    """Set the bot's status (online | idle | dnd | invisible) and activity ("Playing X" -> activity_type=playing,
    activity="X"; custom shows the text as is; streaming needs a twitch/youtube url). Lasts while this MCP
    server keeps the gateway open."""
    b = bot_for(bot, write=True)
    gw = await b.gw()
    acts = []
    if activity:
        a: dict[str, Any] = {"type": ACTIVITY[activity_type], "name": activity}
        if activity_type == "custom":
            a = {"type": 4, "name": "Custom Status", "state": activity}
        if url:
            a["url"] = url
        acts.append(a)
    await gw.send_presence({"since": None, "activities": acts, "status": status, "afk": False})
    return {"status": status, "activity": activity}


@tool("live", write=True)
async def ask_buttons(channel: str, question: str, options: list[str], allowed_users: list[str] | None = None,
                      allowed_roles: list[str] | None = None, timeout_seconds: float = 900,
                      embed_color: str | None = None, mention: str | None = None, guild: str | None = None,
                      bot: str | None = None) -> dict:
    """Ask people a question with buttons and WAIT for a click: approvals ("Ship it" / "Hold"), choices, sign-
    offs. Only allowed_users / allowed_roles count (anyone when both omitted). The click is acknowledged
    instantly, the message is updated to show who chose what, and the choice is returned. Needs the gateway,
    and the bot must not have an Interactions Endpoint URL set (then clicks go to that URL instead).
    mention = text put before the question (e.g. "<@123>") to ping someone. Timeout max 3600 s."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    cid = await channel_id(b, channel, gid)
    gw = await b.gw()
    nonce = secrets.token_hex(4)
    styles = ["success", "danger", "secondary", "primary"]
    buttons = [{"label": o[:80], "custom_id": f"mcp:{nonce}:{i}", "style": styles[i] if len(options) <= 2 else "secondary"}
               for i, o in enumerate(options[:25])]
    from .util import color_int

    embed = {"description": question[:4000], "color": color_int(embed_color) or 0x5865F2}
    msg = await b.rest.post(f"/channels/{cid}/messages", build_payload(mention, [embed], buttons=buttons))
    uids = {await user_id(b, u, gid) for u in allowed_users or []}
    rids = {await role_id(b, gid, r) for r in allowed_roles or []}
    start = gw.seq
    deadline = time.monotonic() + min(timeout_seconds, 3600)
    ignored = []
    while True:
        left = deadline - time.monotonic()
        ev = await gw.wait(_pred(["INTERACTION_CREATE"], None, None, None, f"mcp:{nonce}:"), start, max(left, 0))
        if ev is None:
            await b.rest.patch(f"/channels/{cid}/messages/{msg['id']}",
                               {"embeds": [embed | {"footer": {"text": "No answer (timed out)"}}], "components": []})
            return {"choice": None, "timed_out": True, "message_id": msg["id"], "ignored_clicks": ignored}
        start = ev["seq"]
        d = ev["data"]
        mem = d.get("member") or {}
        u = mem.get("user") or d.get("user") or {}
        ok = (not uids and not rids) or u.get("id") in uids or bool(rids & set(mem.get("roles", [])))
        if not ok:
            ignored.append(u.get("username"))
            try:
                await b.rest.post(f"/webhooks/{d['application_id']}/{d['token']}",
                                  {"content": "This choice is not yours to make.", "flags": 64}, auth=False)
            except Exception:  # noqa: BLE001
                pass
            continue
        idx = int(d["data"]["custom_id"].rsplit(":", 1)[1])
        who = u.get("global_name") or u.get("username")
        await b.rest.patch(f"/channels/{cid}/messages/{msg['id']}",
                           {"embeds": [embed | {"footer": {"text": f"{who} chose: {options[idx]}"}}],
                            "components": []})
        return {"choice": options[idx], "index": idx, "user": user_brief(u), "message_id": msg["id"],
                "timed_out": False, "ignored_clicks": ignored}


@tool("live")
async def wait_for_reply(channel: str, after: str | None = None, users: list[str] | None = None,
                         include_bots: bool = False, contains: str | None = None, timeout_seconds: float = 600,
                         poll_seconds: float = 10, guild: str | None = None, bot: str | None = None) -> dict:
    """Wait (by polling, no gateway needed) until someone posts in a channel/thread after message `after`
    (id/link; default: now). Filter by users and contains regex. Returns the new message(s) or timed_out."""
    b = bot_for(bot)
    gid = None
    cid = await channel_id(b, channel, guild)
    from .util import parse_link, time_snowflake
    from datetime import datetime, timezone

    if after:
        link = parse_link(after)
        cursor = link["message_id"] if link and link["message_id"] else after
    else:
        cursor = time_snowflake(datetime.now(timezone.utc))
    if users:
        gid = await guild_id(b, guild)
    uids = {await user_id(b, u, gid) for u in users or []}
    rx = re.compile(contains, re.I) if contains else None
    me = (await b.me())["id"]
    deadline = time.monotonic() + min(timeout_seconds, 3600)
    while True:
        page = await b.rest.get(f"/channels/{cid}/messages", params={"after": cursor, "limit": 100})
        page.sort(key=lambda m: int(m["id"]))
        if page:
            cursor = page[-1]["id"]
        hits = [m for m in page if m["author"]["id"] != me and (include_bots or not m["author"].get("bot"))
                and (not uids or m["author"]["id"] in uids) and (not rx or rx.search(m.get("content") or ""))]
        if hits:
            return {"timed_out": False, "messages": [message_brief(m) for m in hits]}
        if time.monotonic() >= deadline:
            return {"timed_out": True, "messages": []}
        await asyncio.sleep(max(2.0, poll_seconds))


@tool("live")
async def wait_for_reaction(message: str, emojis: list[str] | None = None, users: list[str] | None = None,
                            timeout_seconds: float = 600, poll_seconds: float = 10, channel: str | None = None,
                            guild: str | None = None, bot: str | None = None) -> dict:
    """Wait (polling) until someone other than the bot reacts to a message, optionally only with `emojis` and
    only by `users`. Good for '✅ to approve' flows."""
    from .util import emoji_path

    b = bot_for(bot)
    cid, mid = await message_ref(b, message, channel, guild)
    gid = await guild_id(b, guild) if users else None
    uids = {await user_id(b, u, gid) for u in users or []}
    me = (await b.me())["id"]
    deadline = time.monotonic() + min(timeout_seconds, 3600)
    while True:
        m = await b.rest.get(f"/channels/{cid}/messages/{mid}")
        for r in m.get("reactions", []):
            e = r["emoji"]
            key = e["name"] if not e.get("id") else f"{e['name']}:{e['id']}"
            if emojis and e["name"] not in emojis and key not in emojis:
                continue
            if r["count"] - (1 if r.get("me") else 0) <= 0:
                continue
            us = await b.rest.get(f"/channels/{cid}/messages/{mid}/reactions/{emoji_path(key)}", params={"limit": 100})
            for u in us:
                if u["id"] != me and (not uids or u["id"] in uids):
                    return {"timed_out": False, "emoji": key, "user": user_brief(u)}
        if time.monotonic() >= deadline:
            return {"timed_out": True}
        await asyncio.sleep(max(3.0, poll_seconds))
