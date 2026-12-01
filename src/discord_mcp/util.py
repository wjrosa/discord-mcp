"""Small helpers: Discord links, snowflakes, permissions, compact views of API objects."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

DISCORD_EPOCH = 1420070400000
LINK = re.compile(
    r"https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(@me|\d+)/(\d+)(?:/(\d+))?", re.I)
SNOWFLAKE = re.compile(r"^\d{15,22}$")

PERMISSIONS = {
    "create_instant_invite": 0, "kick_members": 1, "ban_members": 2, "administrator": 3,
    "manage_channels": 4, "manage_guild": 5, "add_reactions": 6, "view_audit_log": 7,
    "priority_speaker": 8, "stream": 9, "view_channel": 10, "send_messages": 11,
    "send_tts_messages": 12, "manage_messages": 13, "embed_links": 14, "attach_files": 15,
    "read_message_history": 16, "mention_everyone": 17, "use_external_emojis": 18,
    "view_guild_insights": 19, "connect": 20, "speak": 21, "mute_members": 22, "deafen_members": 23,
    "move_members": 24, "use_vad": 25, "change_nickname": 26, "manage_nicknames": 27, "manage_roles": 28,
    "manage_webhooks": 29, "manage_guild_expressions": 30, "use_application_commands": 31,
    "request_to_speak": 32, "manage_events": 33, "manage_threads": 34, "create_public_threads": 35,
    "create_private_threads": 36, "use_external_stickers": 37, "send_messages_in_threads": 38,
    "use_embedded_activities": 39, "moderate_members": 40, "view_creator_monetization_analytics": 41,
    "use_soundboard": 42, "create_guild_expressions": 43, "create_events": 44,
    "use_external_sounds": 45, "send_voice_messages": 46, "send_polls": 49, "use_external_apps": 50,
    "pin_messages": 51, "bypass_slowmode": 52,
}
CHANNEL_TYPES = {
    0: "text", 1: "dm", 2: "voice", 3: "group_dm", 4: "category", 5: "announcement",
    10: "announcement_thread", 11: "public_thread", 12: "private_thread", 13: "stage", 14: "directory",
    15: "forum", 16: "media",
}
CHANNEL_TYPE_IDS = {v: k for k, v in CHANNEL_TYPES.items()} | {"news": 5, "thread": 11}


def parse_link(link: str) -> dict | None:
    m = LINK.search(link or "")
    if not m:
        return None
    g, c, msg = m.groups()
    return {"guild_id": None if g == "@me" else g, "channel_id": c, "message_id": msg}


def message_link(guild_id: str | None, channel_id: str, message_id: str | None = None) -> str:
    base = f"https://discord.com/channels/{guild_id or '@me'}/{channel_id}"
    return f"{base}/{message_id}" if message_id else base


def snowflake_time(sf: str | int) -> datetime:
    return datetime.fromtimestamp(((int(sf) >> 22) + DISCORD_EPOCH) / 1000, tz=timezone.utc)


def time_snowflake(dt: datetime) -> str:
    return str(int(dt.timestamp() * 1000 - DISCORD_EPOCH) << 22)


def parse_when(value: str | None) -> datetime | None:
    """ISO 8601, or relative like '2h', '30m', '7d', '45s' meaning that long ago/from now (sign kept)."""
    if not value:
        return None
    v = value.strip()
    m = re.fullmatch(r"([+-]?)(\d+(?:\.\d+)?)\s*([smhdw])", v, re.I)
    if m:
        sign, n, unit = m.groups()
        secs = float(n) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit.lower()]
        delta = timedelta(seconds=secs)
        now = datetime.now(timezone.utc)
        return now + delta if sign == "+" else now - delta
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def to_snowflake_bound(value: str | None) -> str | None:
    """Accept a snowflake id or a time (ISO / relative) and return a snowflake for before/after paging."""
    if not value:
        return None
    if SNOWFLAKE.match(value):
        return value
    link = parse_link(value)
    if link and link["message_id"]:
        return link["message_id"]
    dt = parse_when(value)
    return time_snowflake(dt) if dt else None


def perms_to_int(perms: list[str] | str | int | None) -> str | None:
    if perms is None:
        return None
    if isinstance(perms, int):
        return str(perms)
    if isinstance(perms, str):
        if perms.isdigit():
            return perms
        perms = [p for p in re.split(r"[,\s|]+", perms) if p]
    bits = 0
    for p in perms:
        k = p.lower().replace(" ", "_")
        if k not in PERMISSIONS:
            raise ValueError(f"unknown permission {p!r}; known: {', '.join(PERMISSIONS)}")
        bits |= 1 << PERMISSIONS[k]
    return str(bits)


def int_to_perms(value: str | int | None) -> list[str]:
    v = int(value or 0)
    return [k for k, b in PERMISSIONS.items() if v & (1 << b)]


def user_brief(u: dict | None) -> dict | None:
    if not u:
        return None
    out = {"id": u.get("id"), "username": u.get("username")}
    if u.get("global_name"):
        out["display_name"] = u["global_name"]
    if u.get("bot"):
        out["bot"] = True
    return out


def message_brief(m: dict, guild_id: str | None = None) -> dict:
    out: dict[str, Any] = {
        "id": m.get("id"),
        "author": user_brief(m.get("author")),
        "time": m.get("timestamp"),
        "content": m.get("content", ""),
    }
    if guild_id is None and m.get("guild_id"):
        guild_id = m["guild_id"]
    if m.get("channel_id"):
        out["link"] = message_link(guild_id, m["channel_id"], m.get("id"))
    if m.get("member", {}).get("nick"):
        out["author"]["nick"] = m["member"]["nick"]
    if m.get("edited_timestamp"):
        out["edited"] = m["edited_timestamp"]
    if m.get("type") not in (0, 19, None):
        out["type"] = m["type"]
    if m.get("attachments"):
        out["attachments"] = [{"filename": a.get("filename"), "url": a.get("url"), "size": a.get("size"),
                               "content_type": a.get("content_type")} for a in m["attachments"]]
    if m.get("embeds"):
        out["embeds"] = [{k: e[k] for k in ("title", "description", "url") if e.get(k)}
                         | ({"fields": [(f.get("name"), f.get("value")) for f in e["fields"]]} if e.get("fields") else {})
                         for e in m["embeds"]]
    if m.get("reactions"):
        out["reactions"] = {(r["emoji"].get("name") if not r["emoji"].get("id")
                             else f"{r['emoji']['name']}:{r['emoji']['id']}"): r.get("count") for r in m["reactions"]}
    if m.get("message_reference", {}).get("message_id"):
        out["reply_to"] = m["message_reference"]["message_id"]
    if m.get("referenced_message"):
        rm = m["referenced_message"]
        out["reply_to_preview"] = {"author": (rm.get("author") or {}).get("username"),
                                   "content": (rm.get("content") or "")[:200]}
    if m.get("thread"):
        out["thread"] = {"id": m["thread"]["id"], "name": m["thread"].get("name")}
    if m.get("sticker_items"):
        out["stickers"] = [s.get("name") for s in m["sticker_items"]]
    if m.get("poll"):
        p = m["poll"]
        out["poll"] = {"question": p.get("question", {}).get("text"),
                       "answers": [a.get("poll_media", {}).get("text") for a in p.get("answers", [])],
                       "results": (p.get("results") or {}).get("answer_counts")}
    if m.get("components"):
        out["components"] = _components_brief(m["components"])
    if m.get("pinned"):
        out["pinned"] = True
    if m.get("mentions"):
        out["mentions"] = [x.get("username") for x in m["mentions"]]
    if m.get("message_snapshots"):
        out["forwarded"] = [message_brief(s.get("message", {}), guild_id) for s in m["message_snapshots"]]
    return out


def _components_brief(comps: list) -> list:
    out = []
    for c in comps:
        if c.get("components"):
            out.extend(_components_brief(c["components"]))
        elif c.get("type") in (2, 3, 5, 6, 7, 8):
            out.append({k: c[k] for k in ("type", "label", "custom_id", "url", "style") if k in c})
        elif c.get("type") == 10 and c.get("content"):
            out.append({"text": c["content"][:300]})
    return out


def channel_brief(c: dict) -> dict:
    out = {"id": c.get("id"), "name": c.get("name"), "type": CHANNEL_TYPES.get(c.get("type"), c.get("type"))}
    for k in ("parent_id", "position", "topic", "nsfw", "rate_limit_per_user", "last_message_id",
              "message_count", "owner_id", "user_limit", "bitrate"):
        if c.get(k) not in (None, "", False, 0) or k == "position" and k in c:
            out[k] = c[k]
    if c.get("available_tags"):
        out["available_tags"] = [{"id": t["id"], "name": t["name"],
                                  **({"emoji": t.get("emoji_name")} if t.get("emoji_name") else {})}
                                 for t in c["available_tags"]]
    if c.get("applied_tags"):
        out["applied_tags"] = c["applied_tags"]
    if c.get("thread_metadata"):
        tm = c["thread_metadata"]
        out["archived"] = tm.get("archived")
        out["locked"] = tm.get("locked")
        out["created"] = tm.get("create_timestamp")
        out["archive_timestamp"] = tm.get("archive_timestamp")
    if c.get("permission_overwrites"):
        out["overwrites"] = [{"id": o["id"], "type": "role" if o["type"] == 0 else "member",
                              "allow": int_to_perms(o.get("allow")), "deny": int_to_perms(o.get("deny"))}
                             for o in c["permission_overwrites"]]
    return out


def member_brief(m: dict) -> dict:
    out = user_brief(m.get("user")) or {}
    for k in ("nick", "joined_at", "communication_disabled_until", "pending", "premium_since"):
        if m.get(k):
            out[k] = m[k]
    out["roles"] = m.get("roles", [])
    return out


def role_brief(r: dict) -> dict:
    out = {"id": r["id"], "name": r["name"], "position": r.get("position"), "color": f"#{r.get('color', 0):06x}"}
    for k in ("hoist", "mentionable", "managed"):
        if r.get(k):
            out[k] = True
    out["permissions"] = int_to_perms(r.get("permissions"))
    if "administrator" in out["permissions"]:
        out["permissions"] = ["administrator"]
    return out


def color_int(color: str | int | None) -> int | None:
    if color is None:
        return None
    if isinstance(color, int):
        return color
    c = color.strip().lstrip("#")
    return int(c, 16) if re.fullmatch(r"[0-9a-fA-F]{6}", c) else int(c)


def emoji_path(emoji: str) -> str:
    """'👍', ':name:id', 'name:id' or '<:name:id>' -> the form the reactions endpoint wants."""
    from .rest import enc

    e = emoji.strip()
    m = re.fullmatch(r"<?a?:?([\w~]+):(\d+)>?", e)
    if m:
        return enc(f"{m.group(1)}:{m.group(2)}")
    return enc(e)
