"""Members, roles and moderation: list/search/inspect members, nicknames, roles, timeouts, kicks, bans,
prune, audit log."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .core import DiscordHTTPError, bot_for, drop_none, guild_id, role_id, tool, user_id
from .rest import data_uri
from .util import color_int, member_brief, parse_when, perms_to_int, role_brief, user_brief

AUDIT_ACTIONS = {
    "guild_update": 1, "channel_create": 10, "channel_update": 11, "channel_delete": 12,
    "channel_overwrite_create": 13, "channel_overwrite_update": 14, "channel_overwrite_delete": 15,
    "member_kick": 20, "member_prune": 21, "member_ban_add": 22, "member_ban_remove": 23, "member_update": 24,
    "member_role_update": 25, "member_move": 26, "member_disconnect": 27, "bot_add": 28, "role_create": 30,
    "role_update": 31, "role_delete": 32, "invite_create": 40, "invite_update": 41, "invite_delete": 42,
    "webhook_create": 50, "webhook_update": 51, "webhook_delete": 52, "emoji_create": 60, "emoji_update": 61,
    "emoji_delete": 62, "message_delete": 72, "message_bulk_delete": 73, "message_pin": 74, "message_unpin": 75,
    "integration_create": 80, "integration_update": 81, "integration_delete": 82, "stage_instance_create": 83,
    "stage_instance_update": 84, "stage_instance_delete": 85, "sticker_create": 90, "sticker_update": 91,
    "sticker_delete": 92, "guild_scheduled_event_create": 100, "guild_scheduled_event_update": 101,
    "guild_scheduled_event_delete": 102, "thread_create": 110, "thread_update": 111, "thread_delete": 112,
    "application_command_permission_update": 121, "soundboard_sound_create": 130,
    "soundboard_sound_update": 131, "soundboard_sound_delete": 132, "auto_moderation_rule_create": 140,
    "auto_moderation_rule_update": 141, "auto_moderation_rule_delete": 142,
    "auto_moderation_block_message": 143, "auto_moderation_flag_to_channel": 144,
    "auto_moderation_user_communication_disabled": 145, "creator_monetization_request_created": 150,
    "creator_monetization_terms_accepted": 151, "onboarding_prompt_create": 163,
    "onboarding_prompt_update": 164, "onboarding_prompt_delete": 165, "onboarding_create": 166,
    "onboarding_update": 167, "home_settings_create": 190, "home_settings_update": 191,
}
AUDIT_NAMES = {v: k for k, v in AUDIT_ACTIONS.items()}


def _until(duration: str | None) -> str | None:
    """'10m', '2h', '7d' (max 28d) or ISO time -> ISO timestamp; '0'/'none' clears."""
    if duration is None:
        return None
    if str(duration).lower() in ("0", "none", "off", ""):
        return ""
    dt = parse_when(duration if duration.startswith(("+", "-")) or "T" in duration else "+" + duration)
    if dt - datetime.now(timezone.utc) > timedelta(days=28):
        raise ValueError("Discord timeouts are at most 28 days")
    return dt.isoformat()


# ---------------------------------------------------------------- members
@tool("members")
async def members_list(limit: int = 1000, role: str | None = None, joined_after: str | None = None,
                       include_bots: bool = True, guild: str | None = None, bot: str | None = None) -> dict:
    """List server members (needs the Server Members privileged intent), up to `limit` (paged by 1000).
    Filter by role (name/id), joined_after ("7d", ISO) and include_bots."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    rid = await role_id(b, gid, role) if role else None
    since = parse_when(joined_after)
    out, after = [], "0"
    while True:
        page = await b.rest.get(f"/guilds/{gid}/members", params={"limit": 1000, "after": after})
        for m in page:
            if rid and rid not in m.get("roles", []):
                continue
            if not include_bots and m["user"].get("bot"):
                continue
            if since and parse_when(m["joined_at"]) < since:
                continue
            out.append(member_brief(m))
        if len(page) < 1000 or len(out) >= limit:
            break
        after = page[-1]["user"]["id"]
    return {"count": len(out[:limit]), "members": out[:limit]}


@tool("members")
async def members_search(query: str, limit: int = 25, guild: str | None = None, bot: str | None = None) -> dict:
    """Members whose username or nickname starts with `query`."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    ms = await b.rest.get(f"/guilds/{gid}/members/search", params={"query": query, "limit": min(limit, 1000)})
    return {"count": len(ms), "members": [member_brief(m) for m in ms]}


@tool("members")
async def member_info(user: str, guild: str | None = None, bot: str | None = None) -> dict:
    """A member: names, join date, roles (with names), timeout, account creation date. Falls back to the plain
    user when they are not in the server, and says whether they are banned."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    uid = await user_id(b, user, gid)
    roles = {r["id"]: r["name"] for r in await b.roles(gid)}
    from .util import snowflake_time

    try:
        m = await b.rest.get(f"/guilds/{gid}/members/{uid}")
        out = member_brief(m)
        out["roles"] = [{"id": r, "name": roles.get(r, "?")} for r in m.get("roles", [])]
        out["in_server"] = True
    except DiscordHTTPError as e:
        if e.status != 404:
            raise
        out = user_brief(await b.rest.get(f"/users/{uid}")) or {}
        out["in_server"] = False
        try:
            ban = await b.rest.get(f"/guilds/{gid}/bans/{uid}")
            out["banned"] = {"reason": ban.get("reason")}
        except DiscordHTTPError:
            out["banned"] = False
    out["account_created"] = snowflake_time(uid).isoformat()
    return out


@tool("members", write=True)
async def member_modify(user: str, nick: str | None = None, roles: list[str] | None = None,
                        add_roles: list[str] | None = None, remove_roles: list[str] | None = None,
                        timeout: str | None = None, mute: bool | None = None, deaf: bool | None = None,
                        move_to_voice: str | None = None, reason: str | None = None,
                        guild: str | None = None, bot: str | None = None) -> dict:
    """Change a member: nick ("" resets; user "me" = the bot's own nick), roles (replace all) or add_roles/
    remove_roles (names or ids), timeout ("10m", "1d", up to 28d; "0" lifts it), server mute/deafen, move to
    a voice channel (or "none" to disconnect)."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    uid = await user_id(b, user, gid)
    me = uid == (await b.me())["id"]
    body: dict[str, Any] = {}
    if nick is not None:
        body["nick"] = nick or None
    if roles is not None:
        body["roles"] = [await role_id(b, gid, r) for r in roles]
    if timeout is not None:
        u = _until(timeout)
        body["communication_disabled_until"] = u or None
    if mute is not None:
        body["mute"] = mute
    if deaf is not None:
        body["deaf"] = deaf
    if move_to_voice is not None:
        from .core import channel_id

        body["channel_id"] = None if move_to_voice.lower() == "none" else await channel_id(b, move_to_voice, gid)
    res = None
    if body:
        if me and set(body) == {"nick"}:
            res = await b.rest.patch(f"/guilds/{gid}/members/@me", body, reason=reason)
        else:
            res = await b.rest.patch(f"/guilds/{gid}/members/{uid}", body, reason=reason)
    for r in add_roles or []:
        await b.rest.put(f"/guilds/{gid}/members/{uid}/roles/{await role_id(b, gid, r)}", reason=reason)
    for r in remove_roles or []:
        await b.rest.delete(f"/guilds/{gid}/members/{uid}/roles/{await role_id(b, gid, r)}", reason=reason)
    if add_roles or remove_roles or not res:
        res = await b.rest.get(f"/guilds/{gid}/members/{uid}")
    return member_brief(res)


@tool("moderation", write=True)
async def member_timeout(user: str, duration: str = "10m", reason: str | None = None, guild: str | None = None,
                         bot: str | None = None) -> dict:
    """Time a member out (can't talk/react/join voice) for duration ("10m", "6h", "7d"; max 28d; "0" lifts)."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    uid = await user_id(b, user, gid)
    u = _until(duration)
    m = await b.rest.patch(f"/guilds/{gid}/members/{uid}", {"communication_disabled_until": u or None}, reason=reason)
    return {"user": user_brief(m["user"]), "timed_out_until": m.get("communication_disabled_until")}


@tool("moderation", write=True, destructive=True)
async def member_kick(user: str, reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Kick a member (they can rejoin with an invite)."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    uid = await user_id(b, user, gid)
    await b.rest.delete(f"/guilds/{gid}/members/{uid}", reason=reason)
    return {"kicked": uid}


@tool("moderation", write=True, destructive=True)
async def ban_add(users: list[str], delete_messages: str | None = None, reason: str | None = None,
                  guild: str | None = None, bot: str | None = None) -> dict:
    """Ban one or more users (ids, mentions or member names); works for users not in the server too.
    delete_messages = how much of their recent history to delete ("1h", "1d", up to "7d")."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    ids = [await user_id(b, u, gid) for u in users]
    secs = 0
    if delete_messages:
        secs = int((datetime.now(timezone.utc) - parse_when(delete_messages)).total_seconds())
        secs = max(0, min(secs, 604800))
    if len(ids) == 1:
        await b.rest.put(f"/guilds/{gid}/bans/{ids[0]}", {"delete_message_seconds": secs}, reason=reason)
        return {"banned": ids, "failed": []}
    res = await b.rest.post(f"/guilds/{gid}/bulk-ban", {"user_ids": ids, "delete_message_seconds": secs},
                            reason=reason)
    return {"banned": res.get("banned_users", []), "failed": res.get("failed_users", [])}


@tool("moderation", write=True)
async def ban_remove(user: str, reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Lift a ban (user id)."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    uid = await user_id(b, user, gid)
    await b.rest.delete(f"/guilds/{gid}/bans/{uid}", reason=reason)
    return {"unbanned": uid}


@tool("moderation")
async def bans_list(limit: int = 1000, search: str | None = None, guild: str | None = None,
                    bot: str | None = None) -> dict:
    """Banned users with reasons; `search` filters by username or reason (case-insensitive)."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    out, after = [], None
    while len(out) < limit:
        page = await b.rest.get(f"/guilds/{gid}/bans", params={"limit": 1000, "after": after})
        out += page
        if len(page) < 1000:
            break
        after = page[-1]["user"]["id"]
    rows = [{"user": user_brief(x["user"]), "reason": x.get("reason")} for x in out]
    if search:
        s = search.lower()
        rows = [r for r in rows if s in (r["user"]["username"] or "").lower() or s in (r["reason"] or "").lower()]
    return {"count": len(rows), "bans": rows[:limit]}


@tool("moderation", write=True, destructive=True)
async def members_prune(days: int = 30, include_roles: list[str] | None = None, dry_run: bool = True,
                        reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Kick members with no roles who have not been seen for `days` (1-30). dry_run=True only counts them.
    include_roles also prunes members holding only those roles."""
    b = bot_for(bot, write=not dry_run)
    gid = await guild_id(b, guild)
    roles = ",".join([await role_id(b, gid, r) for r in include_roles or []]) or None
    if dry_run:
        r = await b.rest.get(f"/guilds/{gid}/prune", params={"days": days, "include_roles": roles})
        return {"would_prune": r.get("pruned")}
    body = drop_none({"days": days, "compute_prune_count": True,
                      "include_roles": roles.split(",") if roles else None})
    r = await b.rest.post(f"/guilds/{gid}/prune", body, reason=reason)
    return {"pruned": r.get("pruned")}


@tool("moderation")
async def audit_log(action: str | None = None, user: str | None = None, target: str | None = None,
                    limit: int = 50, before: str | None = None, after: str | None = None,
                    guild: str | None = None, bot: str | None = None) -> dict:
    """The server audit log, newest first: who did what (bans, kicks, deletes, role/channel/permission changes,
    AutoMod blocks...). action = name (member_ban_add, message_delete, channel_update, ...) or number; user =
    who acted; target = id of the affected thing. before/after = entry ids or times."""
    from .util import to_snowflake_bound

    b = bot_for(bot)
    gid = await guild_id(b, guild)
    params: dict[str, Any] = {"limit": min(limit, 100), "before": to_snowflake_bound(before),
                              "after": to_snowflake_bound(after)}
    if action:
        params["action_type"] = int(action) if str(action).isdigit() else AUDIT_ACTIONS[action.lower()]
    if user:
        params["user_id"] = await user_id(b, user, gid)
    out, users, n = [], {}, 0
    while n < limit:
        page = await b.rest.get(f"/guilds/{gid}/audit-logs", params=params)
        users |= {u["id"]: u.get("username") for u in page.get("users", [])}
        ents = page.get("audit_log_entries", [])
        for e in ents:
            if target and e.get("target_id") != target:
                continue
            out.append({"id": e["id"], "action": AUDIT_NAMES.get(e["action_type"], e["action_type"]),
                        "by": users.get(e.get("user_id"), e.get("user_id")), "target_id": e.get("target_id"),
                        "target_user": users.get(e.get("target_id")), "reason": e.get("reason"),
                        "changes": [{"key": c.get("key"), "old": c.get("old_value"), "new": c.get("new_value")}
                                    for c in e.get("changes", [])][:10] or None,
                        "options": e.get("options")})
        n += len(ents)
        if len(ents) < 100 or after:
            break
        params["before"] = ents[-1]["id"]
        params["limit"] = min(100, limit - n)
    from .util import snowflake_time

    for o in out:
        o["time"] = snowflake_time(o["id"]).isoformat()
    return {"count": len(out), "entries": out[:limit]}


# ---------------------------------------------------------------- roles
@tool("roles")
async def roles_list(with_counts: bool = True, guild: str | None = None, bot: str | None = None) -> dict:
    """Roles, highest first, with permissions and member counts."""
    b = bot_for(bot)
    gid = await guild_id(b, guild)
    roles = sorted(await b.roles(gid, fresh=True), key=lambda r: -r.get("position", 0))
    counts = {}
    if with_counts:
        try:
            counts = await b.rest.get(f"/guilds/{gid}/roles/member-counts")
        except DiscordHTTPError:
            counts = {}
    out = []
    for r in roles:
        row = role_brief(r)
        if r["id"] in counts:
            row["members"] = counts[r["id"]]
        if (r.get("tags") or {}).get("bot_id"):
            row["bot_role"] = r["tags"]["bot_id"]
        out.append(row)
    return {"count": len(out), "roles": out}


@tool("roles", write=True)
async def role_create(name: str, color: str | None = None, permissions: list[str] | None = None,
                      hoist: bool = False, mentionable: bool = False, icon_path: str | None = None,
                      unicode_emoji: str | None = None, position: int | None = None, reason: str | None = None,
                      guild: str | None = None, bot: str | None = None) -> dict:
    """Create a role. color "#ff8800"; permissions = names (see permissions_list), default none; hoist = show
    separately; icon needs server boost level 2."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    body = drop_none({"name": name, "color": color_int(color), "permissions": perms_to_int(permissions or []),
                      "hoist": hoist, "mentionable": mentionable,
                      "icon": data_uri(icon_path) if icon_path else None, "unicode_emoji": unicode_emoji})
    r = await b.rest.post(f"/guilds/{gid}/roles", body, reason=reason)
    if position is not None:
        await b.rest.patch(f"/guilds/{gid}/roles", [{"id": r["id"], "position": position}], reason=reason)
    b.forget(f"ro:{gid}")
    return role_brief(r)


@tool("roles", write=True)
async def role_modify(role: str, name: str | None = None, color: str | None = None,
                      permissions: list[str] | None = None, add_permissions: list[str] | None = None,
                      remove_permissions: list[str] | None = None, hoist: bool | None = None,
                      mentionable: bool | None = None, position: int | None = None, icon_path: str | None = None,
                      reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Change a role: name, color, permissions (replace) or add/remove_permissions, hoist, mentionable,
    position (higher = above), icon."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    rid = await role_id(b, gid, role)
    cur = next(r for r in await b.roles(gid, fresh=True) if r["id"] == rid)
    body: dict[str, Any] = drop_none({"name": name, "color": color_int(color), "hoist": hoist,
                                      "mentionable": mentionable,
                                      "icon": data_uri(icon_path) if icon_path else None})
    if permissions is not None or add_permissions or remove_permissions:
        p = int(perms_to_int(permissions)) if permissions is not None else int(cur["permissions"])
        p |= int(perms_to_int(add_permissions or []) or 0)
        p &= ~int(perms_to_int(remove_permissions or []) or 0)
        body["permissions"] = str(p)
    r = await b.rest.patch(f"/guilds/{gid}/roles/{rid}", body, reason=reason) if body else cur
    if position is not None:
        await b.rest.patch(f"/guilds/{gid}/roles", [{"id": rid, "position": position}], reason=reason)
    b.forget(f"ro:{gid}")
    return role_brief(r)


@tool("roles", write=True, destructive=True)
async def role_delete(role: str, reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Delete a role."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    rid = await role_id(b, gid, role)
    await b.rest.delete(f"/guilds/{gid}/roles/{rid}", reason=reason)
    b.forget(f"ro:{gid}")
    return {"deleted": rid}


@tool("roles", write=True)
async def role_members_set(role: str, add: list[str] | None = None, remove: list[str] | None = None,
                           reason: str | None = None, guild: str | None = None, bot: str | None = None) -> dict:
    """Give a role to several users and/or take it from several users."""
    b = bot_for(bot, write=True)
    gid = await guild_id(b, guild)
    rid = await role_id(b, gid, role)
    done = {"added": [], "removed": [], "failed": []}
    for verb, users in (("PUT", add or []), ("DELETE", remove or [])):
        for u in users:
            try:
                uid = await user_id(b, u, gid)
                await b.rest.request(verb, f"/guilds/{gid}/members/{uid}/roles/{rid}", reason=reason)
                done["added" if verb == "PUT" else "removed"].append(uid)
            except Exception as e:  # noqa: BLE001
                done["failed"].append({"user": u, "error": str(e)[:200]})
    return done
